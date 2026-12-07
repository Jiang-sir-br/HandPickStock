"""业务编排层：HTTP 只负责解析和序列化，逻辑全在这里。

框架换成什么，这一层都不用动。端口适配（FastAPI / 标准库）都只是薄壳。
"""
from __future__ import annotations

import logging
import threading
import time
from bisect import bisect_left
from datetime import date, datetime, timedelta

from .data.store import Store
from .data.loader import to_monthly, to_weekly
from .data.providers import registry
from .data.source import data_status, last_closed_session
from .domain.spec import ShapeSpec, SpecError
from .matcher.base import BaseMatcher
from .matcher.daily import DailyMatcher
from .matcher.intraday import IntradayMatcher
from .matcher.minute import MinuteMatcher
from .matcher.monthly import MonthlyMatcher
from .preprocess.query import build_query

# 加新周期只改这张表，不动流程
MATCHERS: dict[str, type[BaseMatcher]] = {
    "daily": DailyMatcher,
    "monthly": MonthlyMatcher,
    "minute": MinuteMatcher,
    "intraday": IntradayMatcher,
}


class ServiceError(Exception):
    """带 HTTP 状态码的业务异常，避免上层到处 if/else 猜错误类型。"""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class MatchService:
    def __init__(self, store: Store):
        self.store = store
        self.boot: dict = {"state": "booting"}
        self._instances: dict[str, BaseMatcher] = {}

    # ------------------------------------------------ 生命周期

    def boot_up(self) -> dict:
        """读本地缓存、立即就绪；缺的数据交给后台线程慢慢补。

        关键顺序：先能查，再补全。反过来做（拉完才就绪）在接口限流时会变成
        "服务起不来"，而这恰恰是最需要它可用的时候。
        """
        t0 = time.time()
        info = self.store.load(progress=lambda m: print(f"[store] {m}", flush=True))
        self.boot = {
            **info,
            "state": "ready",
            "loaded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "boot_seconds": round(time.time() - t0, 1),
            "syncing": bool(self.store.missing),
        }
        print(f"[store] 就绪：{info}（{self.boot['boot_seconds']}s）", flush=True)
        return self.boot

    def start_background_sync(self) -> None:
        """后台补齐磁盘上缺的股票。补进来的每只立刻可被查询命中。"""
        if not self.store.missing:
            return
        print(f"[sync] 后台补齐 {len(self.store.missing)} 只…", flush=True)

        def run() -> None:
            result = self.store.sync_missing(
                progress=lambda m: print(f"[sync] {m}", flush=True))
            self.boot["syncing"] = False
            self.boot["offline"] = result.get("offline", False)
            print(f"[sync] 完成：{result}，可匹配 {self.store.size()} 只", flush=True)

        threading.Thread(target=run, name="sync-missing", daemon=True).start()

    def start_background_work(self) -> None:
        """后台任务**串行**编排：先把已有数据保鲜，再补缺，最后进每日定时。

        为什么必须串行而不是各开一个线程：两者都打同一批免费接口。
        并发跑时实际并发数翻倍（3+3=6），结果不是变快，而是更快撞限流——
        实测同时启动时，日更的第一批 300 只等了 70 秒都没出结果，
        因为它在和被限流的补数据任务抢同一个通道。

        顺序也有讲究：日更优先。它保证「已有 986 只的数据是对的」，
        直接决定用户点匹配看到的结果；补数据只是「扩大覆盖」，
        晚几分钟没有感知差异。
        """
        if getattr(self, "_bg_thread", None):
            return
        log = logging.getLogger("boot")

        def run() -> None:
            # 阶段一：数据过期就日更
            try:
                target = last_closed_session(
                    datetime.now(), 15, 35).strftime("%Y-%m-%d")
                ds = data_status()
                last = ds.get("last_date") or ""
                if last and last < target:
                    log.info("本地数据停在 %s，目标 %s，开始日更", last, target)
                    self.store.refresh_loaded(
                        progress=lambda m: log.info(m))
                else:
                    log.info("数据已是最新（%s），跳过启动日更", last or "无")
            except Exception:
                log.exception("启动日更失败，继续补数据")

            # 阶段二：补齐磁盘上没有的股票
            try:
                if self.store.missing:
                    log.info("开始补齐 %s 只未缓存股票", len(self.store.missing))
                    self.store.sync_missing(progress=lambda m: log.info(m))
                    self.boot["syncing"] = False
            except Exception:
                log.exception("补齐股票失败")

            # 阶段三：进入每日定时循环
            self.start_daily_refresh()

        self._bg_thread = threading.Thread(target=run, name="bg-work", daemon=True)
        self._bg_thread.start()

    def start_daily_refresh(self, hour: int = 15, minute: int = 35) -> None:
        """每个交易日收盘后更新一次行情。

        手机端尤其重要：App 装上后如果不更新，数据就永远停在打包那天，
        用户看到的形态再准也是历史。但不能靠「启动时一律拉一遍」——
        手机 App 一天开十几次，每次拉 986 只等于自己把自己限流。

        判定标准是「最近一个已经收盘的交易日」：
          - 工作日的 15:35 之后，目标就是今天
          - 其余时间（盘前、盘中、周末），目标是上一个工作日
        数据的最后日期 >= 目标日，就说明已经是最新，可以跳过。
        这样周末打开 App 不会白跑，盘中打开也不会拿半天的数据去覆盖完整的。
        """
        if getattr(self, "_refresh_thread", None):
            return
        log = logging.getLogger("daily")

        def loop() -> None:
            attempted = ""

            def nap(sec: int) -> None:
                """分片睡眠，停下来时能立刻响应，不用等整段睡完"""
                for _ in range(int(sec)):
                    if self.store._stop_sync:
                        return
                    time.sleep(1)

            while not self.store._stop_sync:
                now = datetime.now()
                target = last_closed_session(now, hour, minute)
                today_key = target.strftime("%Y-%m-%d")

                if now.weekday() < 5 and (now.hour, now.minute) >= (hour, minute) \
                        and attempted != today_key:
                    ds = data_status()
                    if ds.get("last_date") and ds["last_date"] >= today_key:
                        # 数据已经是这个交易日的了，不重复拉
                        log.info("数据已是最新（%s），跳过日更", ds["last_date"])
                        attempted = today_key
                        nap(3600)
                        continue

                    if ds.get("lag_days", 0) <= 0:
                        attempted = today_key
                        nap(3600)
                        continue

                    log.info("开始日更，已加载 %s 只，本地最新 %s",
                             self.store.size(), ds.get("last_date") or "无")
                    try:
                        r = self.store.refresh_loaded(progress=lambda m: log.info(m))
                        log.info("日更结束：%s", r)
                        if r.get("offline") or not r.get("refreshed"):
                            # 接口限流是间歇性的，半小时后再试，别放弃当天
                            log.warning("日更未成功，30 分钟后重试")
                            nap(1800)
                            continue
                        attempted = today_key
                    except Exception:
                        log.exception("日更异常，30 分钟后重试")
                        nap(1800)
                        continue
                nap(60)

        self._refresh_thread = threading.Thread(
            target=loop, name="daily-refresh", daemon=True)
        self._refresh_thread.start()

    # ------------------------------------------------ 只读接口

    def health(self) -> dict:
        data = data_status()
        return {"state": self.boot.get("state"), "stocks": self.store.size(),
                "last_refresh": self.store.last_refresh,
                "refresh_state": self.store.last_refresh_state,
                "source": self.store.last_source,
                "data": data,
                "update": self.store.update_progress(),
                **self.boot}

    def sources(self) -> dict:
        """行情源健康状况。给排查用：一眼看出现在是哪家在供货、谁在冷却。"""
        return registry.status()

    def update_status(self) -> dict:
        return {"update": self.store.update_progress(),
                "data": data_status(),
                "sources": registry.status()}

    def update_now(self) -> dict:
        """用户点「立即更新」时调用。异步跑，立刻返回，进度靠轮询。"""
        if self.boot.get("state") != "ready":
            raise ServiceError(503, "DATA_NOT_READY", "数据还在装载，稍后再试")
        result = self.store.start_update()
        if not result.get("started"):
            raise ServiceError(409, "UPDATE_RUNNING",
                               result.get("reason") or "已有更新在进行中")
        return {"started": True, "stocks": self.store.size()}

    def meta(self) -> dict:
        dates: list[str] = []
        for ks in list(self.store.series.values())[:1]:
            dates = [ks.dates[0], ks.dates[-1]]
        return {
            "universe": self.store.size(),
            "date_range": dates,
            "sources": list(MATCHERS.keys()),
            "minute_loaded": len(self.store.minute_series()),
            "intraday_loaded": len(self.store.intraday_series()),
        }

    # ------------------------------------------------ 核心：匹配

    def match(self, payload: dict) -> dict:
        if self.boot.get("state") != "ready":
            raise ServiceError(503, "DATA_NOT_READY", "数据装载中，请稍候")

        t0 = time.time()
        spec_in = payload.get("spec") or {}
        points = payload.get("points") or []

        try:
            spec = ShapeSpec(
                source=spec_in.get("source", "daily"),
                span=int(spec_in.get("span", 20)),
                interval=int(spec_in.get("interval", 5)),
                custom_range=tuple(spec_in["custom_range"]) if spec_in.get("custom_range") else None,
            )
            spec.validate()

            # 分钟/当日数据体积大，首次用到才拉，不让日常启动被它拖慢。
            # 判据用"数量不足"而不是"为空"：详情页可能按需加载过一两只，
            # 用"为空"判断会让分时匹配永远只扫那一两只。
            if spec.source == "minute" and len(self.store.minute_series()) < 20:
                self.store.load_minute(interval=spec.interval)
            if spec.source == "intraday" and len(self.store.intraday_series()) < 20:
                self.store.load_intraday()

            query = build_query(points, spec)
        except SpecError as exc:
            raise ServiceError(400, exc.code, str(exc)) from exc
        except (ValueError, TypeError, KeyError) as exc:
            raise ServiceError(400, "QUERY_INVALID", f"查询参数有问题：{exc}") from exc

        matcher = self._matcher(spec.source)
        results, summary = matcher.match(query, spec, payload.get("filters") or {},
                                         limit=min(int(payload.get("limit", 20)), 50))

        return {
            "query_id": f"q_{int(t0)}_{spec.source}",
            "query_curve": [round(float(v), 3) for v in query.vec],
            "spec_echo": {"source": spec.source, "span": spec.span, "interval": spec.interval},
            "elapsed_ms": int((time.time() - t0) * 1000),
            "summary": summary,
            "matches": [m.as_dict() for m in results],
        }

    def _matcher(self, source: str) -> BaseMatcher:
        if source not in MATCHERS:
            raise ServiceError(400, "SOURCE_INVALID", f"不支持的周期 {source}")
        if source not in self._instances:
            self._instances[source] = MATCHERS[source](self.store)
        return self._instances[source]

    # ------------------------------------------------ 个股详情

    def stock_detail(self, code: str, period: str = "daily", limit: int = 160,
                     start: str | None = None, end: str | None = None,
                     pad: int = 0) -> dict:
        """个股K线。带 start/end 时聚焦到该区间，而不是永远给最近 N 根。

        用户点进一只股票，想看的是"它在这个时间段的走势"，不是最近半年。
        但只给窗口本身又看不出前后因果，所以允许 pad 根上下文，并在
        focus 里标出真正的匹配区间，让前端高亮。
        """
        if code not in self.store.series:
            raise ServiceError(404, "STOCK_NOT_FOUND",
                               f"没有 {code} 的数据（可能尚未拉取，或代码有误）")

        daily = self.store.get_series(code)
        is_minute = period == "minute"
        if period == "weekly":
            ks = to_weekly(daily)
        elif period == "monthly":
            ks = to_monthly(daily)
        elif period == "minute":
            ks = self.store.minute_series().get(code)
            if ks is None:
                ks = self.store.load_minute_one(code)      # 只拉这一只
            if ks is None:
                raise ServiceError(404, "NO_MINUTE_DATA",
                                   "该股暂无分时数据（免费接口只保留近 5 个交易日）")
        else:
            period = "daily"
            ks = daily

        n = len(ks)
        if n == 0:
            raise ServiceError(404, "NO_DATA", "该周期暂无数据")

        # 分时按分钟比较，其它周期按天。精度不能在下面统一截成 10 位，
        # 否则 10:29–13:54 这种区间会被放大成整天。
        prec = 16 if is_minute else 10
        dates = [d[:prec] for d in ks.dates]
        lo, hi = max(0, n - limit), n - 1
        focus = None

        if start and end:
            start, end = start[:prec], end[:prec]
            f_lo = f_hi = None
            for i, (b_start, b_end) in enumerate(self._bar_spans(dates, prec)):
                # 按"覆盖段"求交集，不能只看日期点。月K 的日期是月末，
                # 用户选 9/24~10/29 时，10 月那根（日期 10-31）必须算进来。
                if b_start <= end and b_end >= start:
                    if f_lo is None:
                        f_lo = i
                    f_hi = i

            if f_lo is None:
                # 区间整个落在数据范围之外，退到最近的一根，别给最近 N 根糊弄过去
                idx = min(max(0, bisect_left(dates, start)), n - 1)
                f_lo = f_hi = idx
            focus = (f_lo, f_hi)

            if is_minute:
                # 分时永远是"一个交易日之内"的图。跨天加 pad 会把昨天的尾盘和
                # 今天的早盘连成一条线，那不是任何真实交易日内发生过的走势。
                day = dates[f_lo][:10]
                lo = f_lo
                while lo > 0 and dates[lo - 1][:10] == day:
                    lo -= 1
                hi = f_hi
                while hi < n - 1 and dates[hi + 1][:10] == day:
                    hi += 1
            else:
                pad = max(0, min(pad, 400))
                lo = max(0, f_lo - pad)
                hi = min(n - 1, f_hi + pad)

        bars = [
            [ks.dates[i][:16],
             round(float(ks.open[i]), 2),
             round(float(ks.close[i]), 2),
             round(float(ks.high[i]), 2),
             round(float(ks.low[i]), 2),
             round(float(ks.amount[i]) / 1e8, 3)]     # 成交额统一折成亿元
            for i in range(lo, hi + 1)
        ]

        focus_out = None
        if focus:
            focus_out = {
                "from": focus[0] - lo,          # 相对 bars 的下标，前端据此高亮
                "to": focus[1] - lo,
                "start": ks.dates[focus[0]][:16],
                "end": ks.dates[focus[1]][:16],
                "bars": focus[1] - focus[0] + 1,
            }

        # 聚焦视图下，快照要给"匹配区间结束时"的状态，否则用户看到的价格
        # 和图上那一段对不上，会以为数据错了。
        snap_idx = focus[1] if focus else n - 1

        out = {
            "code": code,
            "name": self.store.name_of(code),
            "period": period,
            "bars": bars,
            "focus": focus_out,
            "snapshot": self._snapshot(ks, snap_idx),
        }

        if is_minute:
            day = dates[lo][:10]
            # 分时图的均线 = 接口给的累计均价，不是用收盘价另算的；
            # 基准线 = 该交易日的昨收，涨跌和百分比都围绕它算。
            if ks.avg is not None:
                out["avg"] = [round(float(ks.avg[i]), 3) for i in range(lo, hi + 1)]
            out["pre_close"] = self._pre_close(daily, day)
            out["open"] = self._day_open(daily, day, ks.close[lo])
            out["snapshot"] = self._snapshot(ks, snap_idx, out["pre_close"] or None)

        return out

    @staticmethod
    def _pre_close(daily, day: str) -> float:
        """该交易日的昨收。取日K 里这一天之前最后一根的收盘。"""
        for i in range(len(daily.dates) - 1, -1, -1):
            if daily.dates[i][:10] < day:
                return round(float(daily.close[i]), 2)
        return 0.0

    @staticmethod
    def _day_open(daily, day: str, fallback: float) -> float:
        """当日开盘。分时数据的第一列恒为 0，只能从日K 取。"""
        for i in range(len(daily.dates)):
            if daily.dates[i][:10] == day:
                val = float(daily.open[i])
                if val > 0:
                    return round(val, 2)
                break
        return round(float(fallback), 2)

    @staticmethod
    def _bar_spans(dates: list[str], prec: int = 10) -> list[tuple[str, str]]:
        """每根 bar 覆盖的区间 [起, 止]。

        日K 是当天；周K/月K 的日期标在周期末，实际覆盖到上一根之后；
        分时精确到分钟，一根 bar 就是它自己那一分钟。
        """
        if prec > 10:
            return [(d, d) for d in dates]

        out: list[tuple[str, str]] = []
        for i, d in enumerate(dates):
            if i == 0 or dates[i - 1] == d:
                out.append((d, d))
                continue
            try:
                nxt = date.fromisoformat(dates[i - 1]) + timedelta(days=1)
                out.append((nxt.isoformat(), d))
            except ValueError:
                out.append((d, d))
        return out

    @staticmethod
    def _snapshot(ks, last: int | None = None, pre_close: float | None = None) -> dict:
        n = len(ks)
        last = n - 1 if last is None else max(0, min(last, n - 1))
        pre = last - 1 if last >= 1 else last
        close = float(ks.close[last])
        if pre_close is not None and pre_close > 0:
            # 分时的涨跌幅是相对昨收的，不是相对上一根 5 分钟 bar
            pre_close = float(pre_close)
        else:
            pre_close = float(ks.close[pre]) if pre != last else close
        change = close - pre_close
        pct = change / pre_close if pre_close else 0.0
        base20 = float(ks.close[max(0, last - 20)])
        pct20 = close / base20 - 1 if base20 else 0.0

        return {
            "date": ks.dates[last][:16],
            "open": round(float(ks.open[last]), 2),
            "high": round(float(ks.high[last]), 2),
            "low": round(float(ks.low[last]), 2),
            "close": round(close, 2),
            "pre_close": round(pre_close, 2),
            "change": round(change, 2),
            "change_pct": round(pct, 4),
            "pct20": round(pct20, 4),
            "amount": round(float(ks.amount[last]) / 1e8, 2),
            "bars": n,
        }

