"""算法自测：不启 Web，直接跑核心链路，验证可判定的指标。

跑法：
    python -m tools.selftest
    python -m tools.selftest --top 300 --span 20
"""
from __future__ import annotations

import argparse
import time

import numpy as np

from backend.data.store import Store
from backend.domain.spec import ShapeSpec
from backend.matcher.daily import DailyMatcher
from backend.matcher.monthly import MonthlyMatcher
from backend.preprocess.query import build_query


def series_to_points(close: np.ndarray, w: float = 700.0, h: float = 300.0) -> list[list[float]]:
    """把一段行情走势画成"用户手绘"的点集，用于回测匹配效果。"""
    lo, hi = float(close.min()), float(close.max())
    span = hi - lo or 1.0
    pts = []
    for i, v in enumerate(close):
        x = (i / max(len(close) - 1, 1)) * w
        y = h - ((v - lo) / span) * h      # 画布 y 向下
        pts.append([x, y])
    return pts


def jitter(points: list[list[float]], px: float = 6.0, seed: int = 7) -> list[list[float]]:
    """模拟手抖：给每个点加随机偏移。用户画得歪是常态，不是异常。"""
    rng = np.random.default_rng(seed)
    return [[x, y + float(rng.normal(0, px))] for x, y in points]


def test_self_recall(store, matcher, spec, trials: int = 10) -> dict:
    """自匹配回收率：拿某股自己的走势当 query，它应该出现在结果里。"""
    codes = [c for c in store.series.keys() if len(store.series[c]) > spec.span + 60]
    if not codes:
        return {"error": "无足够长的序列"}

    rng = np.random.default_rng(3)
    hits, ranks = 0, []
    for code in rng.choice(codes, size=min(trials, len(codes)), replace=False):
        ks = store.series[code]
        start = len(ks) - spec.span - 5
        window = ks.close[start:start + spec.span]
        query = build_query(series_to_points(window), spec)
        results, _ = matcher.match(query, spec, {"min_amplitude": 0.02}, limit=50)

        found_rank = next((i for i, m in enumerate(results) if m.code == code), None)
        if found_rank is not None:
            hits += 1
            ranks.append(found_rank + 1)

    return {
        "trials": min(trials, len(codes)),
        "hits": hits,
        "recall": hits / min(trials, len(codes)),
        "avg_rank": float(np.mean(ranks)) if ranks else None,
    }


def test_jitter_consistency(store, matcher, spec, trials: int = 8) -> dict:
    """抖动鲁棒性：同一条线画两遍（人为抖动），Top20 结果应该高度重合。

    验收线：>= 80%。达不到说明归一化或重采样有问题，用户会觉得结果随机。
    """
    codes = [c for c in store.series.keys() if len(store.series[c]) > spec.span + 60]
    rng = np.random.default_rng(11)
    overlaps = []

    for code in rng.choice(codes, size=min(trials, len(codes)), replace=False):
        ks = store.series[code]
        start = len(ks) - spec.span - 5
        pts = series_to_points(ks.close[start:start + spec.span])

        q1 = build_query(pts, spec)
        q2 = build_query(jitter(pts, px=6.0), spec)

        r1, _ = matcher.match(q1, spec, {"min_amplitude": 0.02}, limit=20)
        r2, _ = matcher.match(q2, spec, {"min_amplitude": 0.02}, limit=20)

        s1 = {(m.code, m.start_date) for m in r1}
        s2 = {(m.code, m.start_date) for m in r2}
        if s1 and s2:
            overlaps.append(len(s1 & s2) / 20.0)

    if not overlaps:
        return {"error": "无有效样本"}
    ratio = float(np.mean(overlaps))
    return {
        "trials": len(overlaps),
        "avg_overlap": ratio,
        "pass": ratio >= 0.8,
        "threshold": 0.8,
    }


def test_speed(store, matcher, spec, rounds: int = 3) -> dict:
    codes = list(store.series.keys())
    ks = store.series[codes[0]]
    pts = series_to_points(ks.close[-spec.span:])
    query = build_query(pts, spec)

    times = []
    for _ in range(rounds):
        t0 = time.time()
        matcher.match(query, spec, {"min_amplitude": 0.02}, limit=20)
        times.append(time.time() - t0)
    return {"avg_ms": int(np.mean(times) * 1000), "stocks": len(codes)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--top", type=int, default=200)
    parser.add_argument("--span", type=int, default=20)
    parser.add_argument("--source", choices=["daily", "monthly"], default="daily")
    args = parser.parse_args()

    print(f"装载股票池 top {args.top} …", flush=True)
    store = Store(top_n=args.top)
    info = store.load(progress=lambda m: print(f"  {m}", flush=True))
    print(f"装载完成：{info}\n")

    spec = ShapeSpec(source=args.source, span=args.span)
    matcher = MonthlyMatcher(store) if args.source == "monthly" else DailyMatcher(store)

    print(f"=== 周期={args.source} 跨度={args.span} 股票数={store.size()} ===", flush=True)

    print("\n[1] 自匹配回收率（拿自己的走势当查询，应该被找回）", flush=True)
    r1 = test_self_recall(store, matcher, spec)
    print(f"    {r1}", flush=True)

    print("\n[2] 抖动鲁棒性（同一条线画两遍，Top20 重合率 >= 80% 为通过）", flush=True)
    r2 = test_jitter_consistency(store, matcher, spec)
    print(f"    {r2}", flush=True)

    print("\n[3] 单次匹配耗时", flush=True)
    r3 = test_speed(store, matcher, spec)
    print(f"    {r3}", flush=True)

    print("\n结论：", flush=True)
    ok = (r1.get("recall", 0) >= 0.7) and r2.get("pass", False)
    print("    通过" if ok else "    未达标，需检查归一化/重采样/评分尺度", flush=True)


if __name__ == "__main__":
    main()
