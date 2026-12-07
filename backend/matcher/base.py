"""匹配引擎基类：粗排（欧氏）+ 精排（DTW）+ 打分。

设计取舍：不做"全市场窗口矩阵常驻内存"。
原因——span 是用户可选的（10-250），每个 span 都要一份矩阵，precompute 全部组合
是不可能的。改成按股流式计算：每次只占一只股票的内存（约 100KB），
800 只股票循环一遍 1-3 秒，内存恒定。这比预计算矩阵更省、更灵活。
"""
from __future__ import annotations

import math
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import numpy as np

from ..domain.spec import ShapeSpec, ShapeVector
from ..preprocess.normalize import amplitude_rows, zscore_rows
from ..preprocess.resample import resample_batch, sliding_windows


@dataclass
class Candidate:
    """一个候选窗口。粗排阶段产生，精排阶段打分。"""

    code: str
    name: str
    start_idx: int
    span: int
    distance: float
    window: np.ndarray     # 原始价格窗口（未归一化），精排用


@dataclass
class Match:
    code: str
    name: str
    score: float
    distance: float
    start_date: str
    end_date: str
    curve: list[float]          # 归一化后的形状，前端叠图用
    amplitude: float
    forward_return: dict        # 该窗口之后的实际涨跌，不是预测
    start_idx: int = 0          # 窗口在序列里的起点，只用于同股窗口去重
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        out = {
            "code": self.code, "name": self.name,
            "score": round(self.score, 1), "distance": round(self.distance, 4),
            "start_date": self.start_date, "end_date": self.end_date,
            "curve": [round(float(v), 3) for v in self.curve],
            "amplitude": round(self.amplitude, 4),
            "forward": self.forward_return,
        }
        if self.extra:
            out.update(self.extra)
        return out


def euclid_batch(windows_norm: np.ndarray, query: np.ndarray) -> np.ndarray:
    """批量欧氏距离。einsum 比 ((a-b)**2).sum(1) 少一次大数组中间量。"""
    diff = windows_norm - query
    return np.sqrt(np.einsum("ij,ij->i", diff, diff))


def dtw(a: np.ndarray, b: np.ndarray) -> float:
    """标准 DTW，返回按路径长度归一化的距离。

    只用于精排（Top200），规模小，纯 Python 双循环够用。
    上 numba 是过度优化——先量测，慢了再说。
    """
    n, m = len(a), len(b)
    prev = np.full(m + 1, np.inf, dtype=np.float64)
    prev[0] = 0.0
    for i in range(1, n + 1):
        cur = np.full(m + 1, np.inf, dtype=np.float64)
        ai = a[i - 1]
        for j in range(1, m + 1):
            cost = abs(ai - b[j - 1])
            cur[j] = cost + min(prev[j], cur[j - 1], prev[j - 1])
        prev = cur
    return float(prev[m] / (n + m))


def open_end_dtw(query: np.ndarray, series: np.ndarray, progress: float) -> float:
    """当日分时专用：只允许 query 的前缀去匹配"今天已走完的部分"。

    progress = 已走分钟数 / 全天预计分钟数（如 10:30 -> 0.125）。

    两个约束缺一不可：
      1. query 只取前 ceil(n*progress*1.2) 个点 —— 后段形态还没发生，不该参与
      2. 路径限制在对角带 |j/m - i/k| < 0.15 —— 否则"半小时走势"会错配到"全天后段"
    """
    if len(series) < 5 or progress <= 0:
        return float("inf")

    k = max(int(math.ceil(len(query) * progress * 1.2)), 8)
    q = query[:min(k, len(query))]
    n, m = len(q), len(series)
    band = 0.15

    prev = np.full(m + 1, np.inf, dtype=np.float64)
    prev[0] = 0.0
    for i in range(1, n + 1):
        cur = np.full(m + 1, np.inf, dtype=np.float64)
        qi = q[i - 1]
        for j in range(1, m + 1):
            if abs(j / m - i / n) > band:
                continue
            cur[j] = abs(qi - series[j - 1]) + min(prev[j], cur[j - 1], prev[j - 1])
        prev = cur
    return float(prev[m] / (n + m))


class BaseMatcher:
    """所有周期的公共流程。子类只改 prepare_series / source 名称。

    流程：
      每股票 -> 取序列 -> 滑窗 -> 批量重采样 -> 按行归一化 -> 欧氏算距离
      -> 每股留 topK -> 全局排序取前 refine_top -> DTW 精排 -> 打分
    """

    source: str = "daily"
    per_stock_keep: int = 6        # 每股最多留几个候选窗口，够覆盖同股的多个不同形态
    refine_top: int = 200          # 进入 DTW 精排的候选数

    # 打分锚点：距离为 0 得 100 分，达到 d_anchor 得 0 分。
    # 这个值不是拍脑袋，是实测出来的——用纯随机噪声当查询，
    # 全市场能匹配到的最小距离就是"完全不相似"的下限（日K 约 2.75，月K 约 3.34）。
    # 用线性映射而不是 exp，是因为距离分布集中在 0.5-0.9，
    # exp 会把区分度压扁，用户看到的全是 40 分上下。
    d_anchor: float = 2.75

    # 窗口之后看多远。单位是"该周期的 bar 数"，不是自然日——
    # 月K 序列里 +20 根是 20 个月，标成"20 日"就是错的口径。
    forward_points: list[tuple[str, int]] = [("5日", 5), ("10日", 10), ("20日", 20)]

    def __init__(self, store, d_anchor: float | None = None):
        self.store = store
        if d_anchor is not None:
            self.d_anchor = d_anchor

    # -------------------------------------------------- 子类扩展点

    def prepare_series(self, series, spec: ShapeSpec):
        """把原始日K 转成该周期要匹配的序列。默认原样返回。"""
        return series

    def start_bounds(self, series, spec: ShapeSpec) -> tuple[int, int]:
        """允许的窗口起始索引范围 [lo, hi)。

        自定义时间段只限制"窗口能从哪里开始"，不截断序列本身——
        截断会让我们算不出窗口之后发生了什么，而那恰恰是最该给用户看的信息。
        """
        if not spec.custom_range:
            return 0, len(series)
        start, end = spec.custom_range
        lo = next((i for i, d in enumerate(series.dates) if d >= start), len(series))
        hi = next((i for i, d in enumerate(series.dates) if d > end), len(series))
        return lo, hi

    def iter_source(self):
        """待匹配的序列集合。分钟线走自己的缓存，所以留了覆盖点。"""
        return self.store.iter_series()

    def get_source_series(self, code: str):
        return self.store.get_series(code)

    def segments(self, series, spec: ShapeSpec) -> list[tuple[int, object]]:
        """把序列切成若干"不许横跨"的段，返回 [(全局起始索引, 子序列)]。

        默认整段不分。分时模式必须覆盖——跨隔夜缺口拼出来的形态没有交易意义。
        """
        return [(0, series)]

    # -------------------------------------------------- 主流程

    def _scan_batch(self, pairs, q, spec: ShapeSpec, span: int,
                    min_amp: float, min_amount: float) -> list[Candidate]:
        """扫一批股票，返回候选窗口。线程池的工作单元。

        只读共享数据（KSeries、numpy 数组），所以多线程安全。
        """
        out: list[Candidate] = []

        for code, raw in pairs:
            series = self.prepare_series(raw, spec)
            n = len(series)
            if n < span + 1:
                continue

            # 流动性过滤：区间日均成交额太低，选出来也交易不了。
            # amount 全 0 说明数据源没给成交额，这时不能据此剔除，否则会把全市场筛空。
            if min_amount > 0:
                recent_amt = float(series.amount[-span:].mean()) if len(series.amount) else 0.0
                if recent_amt > 0 and recent_amt < min_amount:
                    continue

            # 自定义时间段只收窄窗口起点范围，序列保持完整（后续收益才算得出来）
            lo, hi = self.start_bounds(series, spec)

            for seg_off, seg in self.segments(series, spec):
                seg_lo = max(lo - seg_off, 0)
                seg_hi = min(hi - seg_off, len(seg))

                wins_all = sliding_windows(seg.close, span)
                if len(wins_all) == 0:
                    continue

                lo_w = max(0, min(seg_lo, len(wins_all)))
                hi_w = max(0, min(seg_hi, len(wins_all)))
                if hi_w - lo_w < 1:
                    continue
                wins = wins_all[lo_w:hi_w]

                amps = amplitude_rows(wins)
                keep_mask = amps >= min_amp          # 横盘股归一化后啥都像，必须挡掉
                if not keep_mask.any():
                    continue

                resampled = resample_batch(wins[keep_mask], spec.points)
                normed = zscore_rows(resampled)
                valid = np.abs(normed).max(axis=1) > 1e-6
                if not valid.any():
                    continue

                dists = euclid_batch(normed[valid], q)
                idx_local = lo_w + np.flatnonzero(keep_mask)[valid]

                k = min(self.per_stock_keep, len(dists))
                top = np.argpartition(dists, k - 1)[:k]
                for t in top:
                    wi_local = int(idx_local[t])
                    out.append(Candidate(
                        code=code, name=self.store.name_of(code),
                        start_idx=seg_off + wi_local, span=span, distance=float(dists[t]),
                        window=wins_all[wi_local],
                    ))
        return out

    def match(self, query: ShapeVector, spec: ShapeSpec,
              filters: dict, limit: int = 20) -> tuple[list[Match], dict]:
        spec.validate()
        q = query.vec
        span = spec.span
        min_amp = float(filters.get("min_amplitude", 0.02))
        min_amount = float(filters.get("min_amount", 0.0))

        pairs = list(self.iter_source())
        scanned = len(pairs)

        # 全市场 5000+ 只串行扫描要十几秒，必须分片并行。
        # 交替切分而不是连续切分：个股数据长短差很多，连续切会让某个线程拖尾。
        workers = min(8, os.cpu_count() or 4)
        if len(pairs) >= 400 and workers > 1:
            shards = [pairs[i::workers] for i in range(workers)]
            candidates: list[Candidate] = []
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(self._scan_batch, s, q, spec, span, min_amp, min_amount)
                           for s in shards]
                for f in futures:
                    candidates.extend(f.result())
        else:
            candidates = self._scan_batch(pairs, q, spec, span, min_amp, min_amount)

        if not candidates:
            return [], {"scanned": scanned, "candidates": 0, "note": "无符合条件的候选窗口"}

        candidates.sort(key=lambda c: c.distance)
        refined = candidates[: self.refine_top]

        results: list[Match] = []
        for cand in refined:
            series = self.prepare_series(self.get_source_series(cand.code), spec)
            win_norm = zscore_rows(resample_batch(cand.window[None, :], spec.points))[0]

            # 精排：粗排距离小但形状细节可能不对，DTW 更宽容局部伸缩
            d_dtw = dtw(win_norm, q)
            d = 0.5 * cand.distance + 0.5 * d_dtw * 2.0    # 两种距离量纲不同，做加权融合

            results.append(Match(
                code=cand.code, name=cand.name,
                score=100.0 * max(0.0, 1.0 - d / self.d_anchor),
                distance=d,
                start_date=series.dates[cand.start_idx],
                end_date=series.dates[min(cand.start_idx + span - 1, len(series) - 1)],
                curve=win_norm.tolist(),
                amplitude=float(amplitude_rows(cand.window[None, :])[0]),
                forward_return=self._forward_return(series, cand.start_idx + span),
                start_idx=cand.start_idx,
            ))

        results.sort(key=lambda m: m.score, reverse=True)
        summary = {
            "scanned": scanned,
            "candidates": len(candidates),
            "refined": len(refined),
            "form_stats": self._form_stats(results[:50]),
        }

        # 一只股票可能有好几段都长得像这条线。列表里一只股票只占一行（否则
        # 同股霸榜，用户看到的全是同一只），其余几段挂在 others 上，详情页展开。
        groups: dict[str, list[Match]] = {}
        for m in results:
            groups.setdefault(m.code, []).append(m)

        stocks: list[Match] = []
        for windows in groups.values():
            distinct = self._distinct_windows(windows, span)
            best = distinct[0]
            if len(distinct) > 1:
                best.extra["occurrences"] = len(distinct)
                best.extra["others"] = [
                    {
                        "start_date": m.start_date, "end_date": m.end_date,
                        "score": round(m.score, 1), "distance": round(m.distance, 4),
                        "amplitude": round(m.amplitude, 4),
                        "forward": m.forward_return,
                    }
                    for m in distinct[1:]
                ]
            stocks.append(best)

        stocks.sort(key=lambda m: m.score, reverse=True)
        summary["stocks"] = len(stocks)
        return stocks[:limit], summary

    @staticmethod
    def _distinct_windows(windows: list[Match], span: int) -> list[Match]:
        """把同一只股票里高度重叠的窗口合并成一个形态。

        窗口按 1 根滑动时，相邻两个有 19/20 的重叠，那是同一个形态而不是两处。
        不去重的话"该股有 3 个相似形态"其实全是同一段，展开反而让人困惑。
        """
        kept: list[Match] = []
        for m in windows:            # 已按分数降序，先到先得
            s, e = m.start_idx, m.start_idx + span
            if all(min(e, k.start_idx + span) - max(s, k.start_idx) <= span * 0.5
                   for k in kept):
                kept.append(m)
        return kept

    # -------------------------------------------------- 辅助

    def _forward_return(self, series, end_idx: int) -> dict:
        """窗口结束之后的实际走势。这是可验证的事实，不是预测，措辞上必须分清。"""
        base = float(series.close[min(end_idx - 1, len(series) - 1)])
        out = {}
        for label, offset in self.forward_points:
            j = end_idx - 1 + offset
            if j < len(series) and base > 0:
                out[label] = round(float(series.close[j]) / base - 1.0, 4)
        return out

    @property
    def _main_label(self) -> str:
        return self.forward_points[-1][0]

    def _form_stats(self, matches: list[Match]) -> dict:
        """形态级统计：这批相似形态之后的表现如何。

        样本少于 30 个就明确标注，不给用户虚假的确定性。
        """
        key = self._main_label
        vals = [m.forward_return.get(key) for m in matches if key in m.forward_return]
        if not vals:
            return {"n": 0, "label": key, "note": "样本不足"}
        arr = np.asarray(vals, dtype=np.float64)
        return {
            "n": int(len(arr)),
            "label": key,
            "avg_ret": round(float(arr.mean()), 4),
            "win_rate": round(float((arr > 0).mean()), 4),
            "note": "历史统计，非收益预测" if len(arr) >= 30 else "样本不足 30，仅供参考",
        }
