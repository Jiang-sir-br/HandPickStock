"""内存数据仓库：服务启动时把日K 全量读进内存。

800 只 × 1300 天 × 4 字节 ≈ 4MB，随便放。
分钟数据量大得多，单独按需加载，不常驻。
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path

from .loader import KSeries, parse_klines
from .providers import registry
from .source import (RAW, UNIVERSE_FILE, aggregate_bars, fetch_many,
                     fetch_minute_raw, fetch_universe)

# 手机端和电脑端的批次大小不同：
#   手机：内存小、后台易被杀，批次小一点，进程被杀时丢的结果少
#   电脑：批次大一点，写盘次数少
#
# 批间暂停已经不需要很大了——真正的速率控制交给 registry 里的**全局令牌桶**
# （2.5 次/秒，手机 2.0）。之前是各任务自己 pause，结果日更和补数据一起跑
# 实际叠加到 6 次/秒，照样撞限流，而且用户这时候点「立即更新」会发现
# 所有源都在冷却。现在无论几个任务同时在跑，出网总速率都是恒定的。
_IS_MOBILE = bool(os.getenv("APP_DATA_DIR"))
_BATCH = 100
_PAUSE = 2.0
_WORKERS = 2 if _IS_MOBILE else 3


def probe_source() -> tuple[bool, str]:
    """探测还有没有可用的行情源，返回 (可用, 源名)。"""
    return registry.probe()


# 拉不到数据的股票当天不再重试。每次启动都为几十只退市股等一分钟，是纯粹的浪费。
SKIP_FILE = RAW.parent / "cache" / "skip_daily.json"


def _load_skip() -> set[str]:
    """读取"拉不到"的股票名单。

    有效期 7 天而不是 1 天：名单里基本是已退市/长期停牌的票，它们不会隔夜复活。
    按天过期会变成"每天启动都重试一遍再拖慢半分钟"，纯属自找。
    """
    if not SKIP_FILE.exists():
        return set()
    try:
        payload = json.loads(SKIP_FILE.read_text(encoding="utf-8"))
        stamp = payload.get("date")
        if stamp:
            age = (datetime.now() - datetime.strptime(stamp, "%Y-%m-%d")).days
            if age <= 7:
                return set(payload.get("codes") or [])
    except Exception:
        pass
    return set()


def _save_skip(codes: set[str]) -> None:
    SKIP_FILE.parent.mkdir(parents=True, exist_ok=True)
    SKIP_FILE.write_text(
        json.dumps({"date": datetime.now().strftime("%Y-%m-%d"), "codes": sorted(codes)},
                   ensure_ascii=False),
        encoding="utf-8",
    )


class Store:
    def __init__(self, top_n: int = 0):
        self.top_n = top_n          # 0 = 全市场
        self.total_universe = 0
        self.series: dict[str, KSeries] = {}
        self.names: dict[str, str] = {}
        self.universe: list[dict] = []
        self.missing: list[dict] = []     # 磁盘上没有、等待后台补齐的股票
        self.pending = 0
        self.last_refresh = ""
        self.last_refresh_state = "never"
        self.last_source = ""
        self._stop_sync = False
        self._minute_cache: dict[str, KSeries] = {}
        self._intraday_cache: dict[str, KSeries] = {}
        # 更新进度：前端要能看到「986 只里做到第几只」，否则手机上点一下
        # 等两分钟毫无反馈，用户会以为卡死然后强杀进程
        self._update = {"state": "idle", "total": 0, "done": 0,
                        "ok": 0, "fail": 0, "reason": "",
                        "started": "", "finished": ""}
        self._update_lock = threading.Lock()
        self._update_thread: threading.Thread | None = None
        # 重量级取数的互斥闸门。日更和「补齐未缓存股票」如果同时跑，
        # 实际并发会翻倍（3+3=6），而且两者抢同一批免费接口——
        # 这不是变快，是更快触发限流。实测两线程齐跑时第一批 300 只要等 70 秒才出结果。
        self._io_lock = threading.Lock()
        # 日更想要闸门时置位，补数据线程看到就主动让路（日更优先：
        # 它保证「已有数据是对的」，补数据只是「扩大覆盖」，重要性低一档）
        self._refresh_wanted = threading.Event()

    # ------------------------------------------------ 更新进度

    def _set_update(self, state: str, total: int, done: int,
                    ok: int = 0, fail: int = 0, reason: str = "") -> None:
        with self._update_lock:
            self._update["state"] = state
            self._update["total"] = total
            self._update["done"] = done
            self._update["ok"] = ok
            self._update["fail"] = fail
            self._update["reason"] = reason
            if state == "running" and not self._update["started"]:
                self._update["started"] = time.strftime("%Y-%m-%d %H:%M:%S")
            if state in ("done", "failed"):
                self._update["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")

    def update_progress(self) -> dict:
        with self._update_lock:
            snap = dict(self._update)
        snap["percent"] = (round(snap["done"] / snap["total"] * 100)
                           if snap["total"] else 0)
        snap["series"] = len(self.series)
        return snap

    def start_update(self) -> dict:
        """手动触发一次更新（用户点「立即更新」）。

        已经在跑就不重复启动——重复点会开多个线程同时打接口，等于自己把自己限流。
        """
        if self._update.get("state") == "running":
            return {"started": False, "reason": "已有更新在进行中"}

        self._set_update("running", 0, 0)

        def run() -> None:
            try:
                # 这里刻意**不**重置各源的熔断。
                # 之前试过「用户主动点就清空冷却」，结果是 5 个源全在冷却时
                # 一点就把 5 个死源重新撞一遍，不但更慢，还把刚恢复的限流又续上。
                # 熔断本来就是 5~15 分钟自动到期，用户等一会儿再点就行——
                # 真全挂了，界面上会显示「更新没成功」，比硬撞更诚实。
                self.refresh_loaded(progress=lambda m: None,
                                    batch_size=_BATCH, batch_pause=_PAUSE)
            except Exception as exc:
                print(f"[refresh] 手动更新异常：{exc}", flush=True)
                self._set_update("failed", 0, 0, reason=f"{type(exc).__name__}: {exc}")

        self._update_thread = threading.Thread(target=run, name="manual-update",
                                               daemon=True)
        self._update_thread.start()
        return {"started": True}

    # ------------------------------------------------ 装载

    def load(self, progress=None) -> dict:
        """只读本地缓存，立即返回。

        有多少用多少——先把服务拉起来，缺的部分交给 sync_missing 在后台补。
        之前是同步拉取，接口限流时启动要卡几分钟，用户看到的就是"起不来"。
        """
        self.universe = fetch_universe(self.top_n)
        self.names = {u["code"]: u["name"] for u in self.universe}
        self.total_universe = len(self.universe)

        skip = _load_skip()
        loaded, missing, skipped = 0, [], 0
        for u in self.universe:
            path = RAW / "daily" / f"{u['code']}.json"
            if not path.exists():
                if u["code"] in skip:
                    skipped += 1
                else:
                    missing.append(u)
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                ks = parse_klines(payload["klines"])
                if len(ks) > 60:
                    self.series[u["code"]] = ks
                    loaded += 1
            except Exception:
                missing.append(u)

        self.missing = missing
        return {"universe": self.total_universe, "loaded": loaded,
                "skipped": skipped, "pending": len(missing)}

    def sync_missing(self, progress=None, batch_size: int | None = None,
                     batch_pause: float | None = None) -> dict:
        """后台补齐未缓存的股票。每批拉完就写进内存，正在跑的查询立刻能用到。

        全市场 5000+ 只不能一口气拉完——实测连续请求 300+ 只后，东财封 IP、
        腾讯返回 501。所以分批，并且在首批几乎全失败时直接中止。
        """
        missing = list(self.missing)
        if not missing:
            return {"fetched": 0, "failed": 0, "offline": False}

        batch_size = batch_size or _BATCH
        batch_pause = _PAUSE if batch_pause is None else batch_pause

        ok, _source = probe_source()
        if not ok:
            if progress:
                progress(f"行情接口不可用，{len(missing)} 只未缓存股票留待稍后补齐")
            return {"fetched": 0, "failed": 0, "offline": True}

        skip = _load_skip()
        total = len(missing)
        fetched_count, failed = 0, set()

        for i in range(0, total, batch_size):
            if self._stop_sync:
                break

            # 日更请求让路。放在批次边界而不是中途打断，是为了不留下半批结果。
            if self._refresh_wanted.is_set():
                print("[sync] 日更优先，本轮补数据让路", flush=True)
                break

            chunk = missing[i:i + batch_size]
            # 每批单独持锁：批次之间把闸门让出去，日更才有机会插进来。
            # 整天抱锁会让日更一直等到 4400 只补完——那是几十分钟。
            acquired = self._io_lock.acquire(timeout=120)
            if not acquired:
                print("[sync] 闸门被长时间占用，本轮补数据中止", flush=True)
                break
            try:
                got = fetch_many(chunk, "daily", days=1300, workers=_WORKERS)
            finally:
                self._io_lock.release()
            for code, klines in got.items():
                ks = parse_klines(klines)
                if len(ks) > 60:
                    self.series[code] = ks
                    fetched_count += 1
            failed |= {u["code"] for u in chunk if u["code"] not in got}

            if progress:
                progress(f"补齐 {min(i + batch_size, total)}/{total}，"
                         f"入库 {len(self.series)} 只")

            # 一整批几乎全失败 = 数据源被限流，继续拉只是白白耗时
            if len(got) < len(chunk) * 0.2 and i == 0:
                print(f"[warn] 首批成功 {len(got)}/{len(chunk)}，判定数据源不可用，"
                      f"中止本轮补数据。稍后运行 python -m tools.warmup 补齐", flush=True)
                break

            if i + batch_size < total:
                for _ in range(int(batch_pause * 10)):
                    if self._stop_sync:
                        break
                    time.sleep(0.1)

        # 失败比例过高基本就是被限流，不是这些股票不存在。
        # 这种失败绝不能写进跳过名单，否则一次限流会让几百只股票被拉黑七天。
        if failed and len(failed) <= max(20, int(total * 0.05)):
            _save_skip(skip | failed)
        elif failed:
            print(f"[warn] {len(failed)}/{total} 只拉取失败，疑似被限流，本次不记入跳过名单",
                  flush=True)

        self.pending = max(0, len(missing) - fetched_count)
        return {"fetched": fetched_count, "failed": len(failed), "offline": False}

    def refresh_loaded(self, progress=None, batch_size: int | None = None,
                       batch_pause: float | None = None,
                       incremental: bool = True) -> dict:
        """把内存里已加载的股票更新到最新。

        这是长时间运行的关键一环：series 一旦装载就再也不变，服务连续跑一周，
        用户看到的还是启动那天的数据——盘面早变了，结果全错。

        incremental=True 时只拉最近一段再与本地合并（默认走这条）：
        1300 根和 40 根的请求体积差 30 倍，被限流的概率也差很多，手机流量更是省两个数量级。
        合并时的除权检测在 source._merge_klines 里，检测到就自动整只重拉。

        替换方式是用 dict 赋值（原子）：正在跑的查询持有旧对象继续算完，
        不会读到只更新了一半的序列。
        """
        codes = set(self.series.keys())
        targets = [u for u in self.universe if u["code"] in codes]
        if not targets:
            self._set_update("done", 0, 0, 0, reason="没有可更新的股票")
            return {"refreshed": 0, "failed": 0}

        batch_size = batch_size or _BATCH
        batch_pause = _PAUSE if batch_pause is None else batch_pause

        ok, source = probe_source()
        if not ok:
            self.last_refresh_state = "offline"
            # 把「还要等多久」算出来告诉用户。只显示「不可用」会让人以为彻底坏了，
            # 实际上多半只是限流冷却，几分钟后自己就好了。
            waits = [p.health.cooldown_left() for p in registry.providers()
                     if p.supports("daily")]
            wait = min((w for w in waits if w > 0), default=0)
            reason = (f"行情源都在冷却中，约 {max(1, wait // 60)} 分钟后自动恢复"
                      if wait else "所有行情源都不可用")
            self._set_update("failed", 0, 0, 0, reason=reason)
            return {"refreshed": 0, "failed": 0, "offline": True}

        total = len(targets)
        refreshed, failed = 0, 0
        self._set_update("running", total, 0, 0)

        # 快速路径：所有股票都只落后「一个交易日」时，用批量快照补当日那一根。
        # 逐只拉 2000 只要十几分钟，批量只要几十秒——限流是按请求次数算的，
        # 一次请求带 60 只，请求数直接少两个数量级。
        # 只要有任意一只落后更多（比如 App 一周没打开），就走逐只全量，
        # 因为快照只给「今天」这一根，补不了中间缺的。
        if incremental and self._fast_update(targets, progress):
            source = "tencent-batch"
            self.last_refresh = time.strftime("%Y-%m-%d %H:%M:%S")
            self.last_refresh_state = "ok" if self._update.get("ok") else "failed"
            self.last_source = source
            return {"refreshed": self._update.get("ok", 0),
                    "failed": self._update.get("fail", 0), "source": source}

        # 先报名再抢闸门：补数据线程在批次边界看到这个标志会主动退出，
        # 所以最多等「一批」的时间，不会等到几千只补完。
        self._refresh_wanted.set()
        acquired = self._io_lock.acquire(timeout=180)
        if not acquired:
            self._refresh_wanted.clear()
            self._set_update("failed", total, 0, 0, reason="取数通道被占用，稍后重试")
            return {"refreshed": 0, "failed": 0, "busy": True}
        self._refresh_wanted.clear()

        try:
            for i in range(0, total, batch_size):
                if self._stop_sync:
                    break
                chunk = targets[i:i + batch_size]
                got = fetch_many(chunk, "daily", days=1300, workers=_WORKERS,
                                 refresh=True, incremental=incremental)
                for code, klines in got.items():
                    ks = parse_klines(klines)
                    if len(ks) > 60:
                        self.series[code] = ks
                        refreshed += 1
                failed += len(chunk) - len(got)

                self._set_update("running", total, min(i + batch_size, total),
                                 refreshed, failed)
                if progress:
                    progress(f"日更 {min(i + batch_size, total)}/{total}，成功 {refreshed}")

                # 首批几乎全失败就是被限流了，继续拉只是徒劳，还拖长限流时间
                if len(got) < len(chunk) * 0.2 and i == 0:
                    print("[warn] 日更首批几乎全失败，疑似限流，本轮中止", flush=True)
                    self._set_update("failed", total, 0, refreshed, failed,
                                     reason="数据源疑似限流，已中止")
                    break

                if i + batch_size < total:
                    for _ in range(int(batch_pause * 10)):
                        if self._stop_sync:
                            break
                        time.sleep(0.1)
        finally:
            self._io_lock.release()

        self.last_refresh = time.strftime("%Y-%m-%d %H:%M:%S")
        self.last_refresh_state = "ok" if refreshed else "failed"
        self.last_source = source
        if self._update["state"] == "running":
            self._set_update("done", total, total, refreshed, failed)
        print(f"[refresh] 完成：成功 {refreshed}/{total}，源={source}", flush=True)
        return {"refreshed": refreshed, "failed": failed, "source": source}

    def stop_sync(self) -> None:
        self._stop_sync = True

    # ------------------------------------------------ 快速更新（批量快照）

    def _fast_update(self, targets: list[dict], progress=None) -> bool:
        """用批量快照补当日 K 线。成功返回 True，走不通返回 False（调用方回退逐只）。

        什么情况下不敢用：
          - 有股票落后超过一个交易日 —— 快照只给「今天」这一根，中间补不了
          - 目标是当天但还没收盘（盘中）—— 半天的数据写进去，收盘后还得再修
          - 批量接口拿不到数据（腾讯熔断）

        宁可退回慢路径也不写错数据：慢只是等一会儿，错会让形态匹配全乱。
        """
        from .source import apply_today_bar, is_adjacent, last_closed_session

        target_day = last_closed_session(datetime.now()).strftime("%Y-%m-%d")
        need: list[str] = []

        for u in targets:
            ks = self.series.get(u["code"])
            if not ks or not ks.dates:
                return False
            last = ks.dates[-1][:10]
            if last >= target_day:
                continue
            if not is_adjacent(last, target_day):
                # 落后不止一天，快照补不全，交给逐只路径
                return False
            need.append(u["code"])

        if not need:
            self._set_update("done", 0, 0, 0, reason="数据已是最新")
            return True

        ok, fail = 0, 0
        total = len(need)
        # 一次请求 300 个代码（内部按 60 再切），比逐个拉快两个数量级
        step = 300
        for i in range(0, total, step):
            if self._stop_sync:
                break
            chunk = need[i:i + step]
            rows, source, _why = registry.fetch_today_batch(chunk)
            if not rows:
                # 批量走不通就整体退回逐只，不在半路混着用两种方法
                return False

            for code, (rowstr, prev) in rows.items():
                merged, action = apply_today_bar(code, rowstr, prev)
                if action == "rebuild":
                    # 这只发生了除权，必须整只重拉，不能靠单根补
                    return False
                if merged:
                    ks = parse_klines(merged)
                    if len(ks) > 60:
                        self.series[code] = ks
                        ok += 1
                else:
                    fail += 1
            fail += max(0, len(chunk) - len(rows))

            self._set_update("running", total, min(i + step, total), ok, fail)
            if progress:
                progress(f"批量更新 {min(i + step, total)}/{total}，成功 {ok}")

        self._set_update("done", total, total, ok, fail)
        print(f"[refresh] 批量更新完成：成功 {ok}/{total}，源={source}", flush=True)
        return True

    # ------------------------------------------------ 访问

    def iter_series(self):
        # 后台线程会往 series 里加股票，直接迭代 dict 会抛
        # "dictionary changed size during iteration"，所以给个快照。
        return list(self.series.items())

    def get_series(self, code: str) -> KSeries:
        return self.series[code]

    def name_of(self, code: str) -> str:
        return self.names.get(code, code)

    def size(self) -> int:
        return len(self.series)

    # ------------------------------------------------ 分钟线（按需）

    def load_minute_one(self, code: str, interval: int = 5) -> KSeries | None:
        """按需加载单只分时。

        详情页只看一只股票，没必要为了它去拉 80 只——那正是把接口打到限流的做法。
        顺带把当日分时视图一起建好，两个入口共用一次请求。
        """
        if code in self._minute_cache:
            return self._minute_cache[code]

        item = next((u for u in self.universe if u["code"] == code), None)
        if item is None:
            return None

        raw = fetch_minute_raw(code, item["secid"], days=5)
        if not raw:
            return None

        hist = parse_klines(aggregate_bars(raw, interval))
        if len(hist) > 20:
            self._minute_cache[code] = hist

        today = raw[-1].split(",")[0][:10]
        today_rows = [r for r in raw if r.split(",")[0][:10] == today]
        intra = parse_klines(today_rows)
        if len(intra) >= 15:
            self._intraday_cache[code] = intra

        return self._minute_cache.get(code)

    def load_minute(self, interval: int = 5, days: int = 5, top_n: int = 80) -> int:
        """分时数据懒加载。一次请求，构建两个视图。

        免费接口只给 5 个交易日，且对高频请求会限流（连续拉 300+ 只后直接断连）。
        所以默认只拉成交额前 top_n 只、并发压到 3——宁可范围小一点，也不能把接口打到不可用。
        存原始 1 分钟、按需聚合，是为了让"分时历史"和"当日实时"共用一份数据，请求量减半。
        """
        targets = [u for u in self.universe if u["code"] in self.series][:top_n]
        # 只补还没加载的：详情页可能已经按需拉过几只，不该为了它们再拉一遍
        need = [u for u in targets if u["code"] not in self._minute_cache]
        if not need:
            return len(self._minute_cache)
        fetched = fetch_many(need, "minute_raw", days=days, workers=3)

        for code, raw in fetched.items():
            if not raw:
                continue

            hist = parse_klines(aggregate_bars(raw, interval))
            if len(hist) > 20:
                self._minute_cache[code] = hist

            # 当日视图：最后一天的 1 分钟，供 open-end DTW 计算时间进度
            today = raw[-1].split(",")[0][:10]
            today_rows = [r for r in raw if r.split(",")[0][:10] == today]
            intra = parse_klines(today_rows)
            if len(intra) >= 15:
                self._intraday_cache[code] = intra

        return len(self._minute_cache)

    def minute_series(self) -> dict[str, KSeries]:
        return self._minute_cache

    def load_intraday(self) -> int:
        """当日视图由分时数据派生，不额外请求接口。"""
        if not self._minute_cache:
            self.load_minute()
        return len(self._intraday_cache)

    def intraday_series(self) -> dict[str, KSeries]:
        return self._intraday_cache
