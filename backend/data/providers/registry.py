"""数据源路由：按优先级链式降级。

一个请求进来，先问最优先的源；它熔断了就跳过，它报错就换下一个。
全部不可用时返回空列表（而不是抛异常），让上层去用本地缓存——
「用旧数据」永远比「页面报错」体验好。

熔断分两档，这个区分很关键：
  - 源级故障（连接被重置、429、返回 HTML 错误页）：立刻冷却 15 分钟。
    这类故障继续重试只会加深限流，越试越久才恢复。
  - 单只失败（停牌、退市、代码不存在）：只记数，不冷却。
    否则一只退市股就能把整个源判死，全市场都去挤备用源。

限速是**全局**的，不是每个任务各自限速。这点踩过坑：日更按 3 次/秒限、
补数据也按 3 次/秒限，两个任务一起跑就是 6 次/秒，照样撞限流，
而且用户这时候点「立即更新」会发现所有源都在冷却。所以所有出网请求
共用一个令牌桶。
"""
from __future__ import annotations

import os
import threading
import time

from .base import Provider, ProviderError, is_hard_failure
from .eastmoney import EastMoney
from .sina import Sina
from .tencent import Tencent
from .ths import Ths
from .xueqiu import Xueqiu

_lock = threading.Lock()


class RateLimiter:
    """令牌桶。所有源的出网请求都从这里取令牌。

    实测免费源在 4~5 次/秒持续几百次后开始限流，压到 2.5 次/秒后
    连续 2000 次无失败。所以速率设在这个水位以下，宁慢勿断。
    """

    def __init__(self, rate: float, burst: int = 4) -> None:
        self.rate = max(0.1, rate)
        self.burst = max(1, burst)
        self._tokens = float(self.burst)
        self._last = time.monotonic()
        self._mu = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self._mu:
                now = time.monotonic()
                self._tokens = min(self.burst,
                                   self._tokens + (now - self._last) * self.rate)
                self._last = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                wait = (1.0 - self._tokens) / self.rate
            # 单次最多睡 0.4 秒，保证停止信号能及时响应
            time.sleep(min(wait, 0.4))


_RATE = 2.0 if os.getenv("APP_DATA_DIR") else 2.5
_limiter = RateLimiter(_RATE)


def limiter() -> RateLimiter:
    return _limiter

# 实例化一次全局复用。雪球这种要维持 cookie 会话的，每次 new 一个会
# 反复走首页握手，既慢又容易被判为爬虫。
#
# 优先级不是按「谁名气大」排的，是按实测的可用性和数据质量：
#   xueqiu    前复权 1300 根 —— 历史最深。月K 要从日K 聚合，640 根只换 30 个月，
#             做月K 形态匹配样本太薄，所以让它排第一
#   tencent   前复权 640 根 —— 最稳，但 fqkline 被限流时会返 501
#   eastmoney 前复权，接口最全，2026-12 起连续 RemoteDisconnected
#   sina      不复权，历史 1023 根，分时能给 22 个交易日（几个源里最长）
#   ths       不复权，历史到 2001 年，终极兜底
_PROVIDERS: list[Provider] = [
    Xueqiu(),       # priority 10  前复权 1300 根
    Tencent(),      # priority 20  前复权 640 根，最稳
    EastMoney(),    # priority 30  接口最全，当前不可达
    Sina(),         # priority 40  不复权兜底，分钟线最深
    Ths(),          # priority 50  不复权，历史最长，终极兜底
]

# 最近一次成功用的源，只用于展示和排查
_last_ok: dict[str, str] = {}


def providers() -> list[Provider]:
    return list(_PROVIDERS)


def provider(name: str) -> Provider | None:
    return next((p for p in _PROVIDERS if p.name == name), None)


def candidates(kind: str, *, prefer: str | None = None) -> list[Provider]:
    """挑出能用这个 kind 的源，按优先级排。

    prefer 指定的源排到最前（用于「增量更新时优先回到上次用的源」，
    保证同一只票的序列不跨源），但它不跳过熔断。
    """
    pool = [p for p in _PROVIDERS if p.supports(kind)]
    if prefer:
        head = [p for p in pool if p.name == prefer]
        rest = [p for p in pool if p.name != prefer]
        pool = head + rest
    # 熔断中的排到最后，不是直接丢弃——万一所有源都在冷却，
    # 至少还能试一次「硬着头皮再打一次」，比直接返回空强
    ready = [p for p in pool if p.health.available()]
    cooling = [p for p in pool if not p.health.available()]
    return ready + cooling


def call(kind: str, *, prefer: str | None = None, code: str = "",
         allow_cooling: bool = True, **kwargs) -> tuple[list, str, str]:
    """按优先级调用，返回 (数据, 源名, 失败原因汇总)。

    数据为空时源名是空串，reason 里带每个源的错误，方便定位到底是
    「接口全挂」还是「这只票真的没数据」。
    """
    errors: list[str] = []
    pool = candidates(kind, prefer=prefer)

    # 丢掉调用方传的 secid：每个源的市场前缀格式都不一样
    # （东财要 1.600000，腾讯新浪要 sh600000，雪球要 SH600000），
    # 统一让 Provider 自己从 6 位代码推导，比信任调用方传的格式可靠。
    kwargs.pop("secid", None)
    kwargs.pop("code", None)

    for p in pool:
        if not p.health.available() and not allow_cooling:
            continue
        # 每次真正出网前取一个令牌。放在这里而不是各源内部，
        # 是因为限流是按 IP 算的，跟是哪个源无关——总量必须一起管。
        _limiter.acquire()
        try:
            method = getattr(p, kind)
            rows = method(code, "", **kwargs) if code else method(**kwargs)
            if rows:
                p.health.record_ok()
                _last_ok[kind] = p.name
                return rows, p.name, ""
            errors.append(f"{p.name}: 空数据")
        except ProviderError as exc:
            p.health.record_fail(exc, hard=exc.hard)
            errors.append(f"{p.name}: {exc}")
        except Exception as exc:
            hard = is_hard_failure(exc)
            p.health.record_fail(exc, hard=hard)
            errors.append(f"{p.name}: {type(exc).__name__}: {exc}")

    return [], "", " | ".join(errors)


def fetch_daily(code: str, secid: str, days: int,
                prefer: str | None = None) -> tuple[list, str, str]:
    return call("daily", prefer=prefer, code=code, secid=secid, days=days)


def fetch_minute(code: str, secid: str, days: int,
                 prefer: str | None = None) -> tuple[list, str, str]:
    return call("minute", prefer=prefer, code=code, secid=secid, days=days)


def fetch_intraday(code: str, secid: str,
                   prefer: str | None = None) -> tuple[list, str, str]:
    return call("intraday", prefer=prefer, code=code, secid=secid)


# 股票池的源顺序和 K 线不一样，必须单独排：
#   新浪 hs_a 5386 只（含北交所 920xxx）
#   东财 fs 组合 5385 只
#   腾讯 aStock 4424 只 —— 不含北交所，用它会让股票池平白少掉近千只
# 如果沿用 K 线那套「腾讯最快」的顺序，一次刷新就会把池子从 5386 缩到 4424，
# 用户会发现某些票「突然搜不到了」，而且没有任何报错提示。
_UNIVERSE_ORDER = ["sina", "eastmoney", "tencent"]


def fetch_universe(prefer: str | None = None) -> tuple[list, str, str]:
    """股票池要的是「最全」，不是「最快」，所以顺序是固定的。"""
    errors: list[str] = []
    ordered = [provider(n) for n in _UNIVERSE_ORDER]
    ordered = [p for p in ordered if p is not None and p.supports("universe")]

    # 把还没在第 _UNIVERSE_ORDER 里列出的源补在末尾，免得新增源被漏掉
    for p in _PROVIDERS:
        if p.supports("universe") and p not in ordered:
            ordered.append(p)

    if prefer:
        head = [p for p in ordered if p.name == prefer]
        ordered = head + [p for p in ordered if p.name != prefer]

    ready = [p for p in ordered if p.health.available()]
    cooling = [p for p in ordered if not p.health.available()]

    for p in ready + cooling:
        try:
            items = p.universe()
            if items:
                p.health.record_ok()
                _last_ok["universe"] = p.name
                return items, p.name, ""
            errors.append(f"{p.name}: 空列表")
        except ProviderError as exc:
            p.health.record_fail(exc, hard=exc.hard)
            errors.append(f"{p.name}: {exc}")
        except Exception as exc:
            p.health.record_fail(exc, hard=is_hard_failure(exc))
            errors.append(f"{p.name}: {type(exc).__name__}: {exc}")

    return [], "", " | ".join(errors)


def fetch_today_batch(codes: list[str]) -> tuple[dict, str, str]:
    """批量取当日 K 线。只有腾讯提供这个接口，所以没有降级链。

    取不到就返回空，调用方会退回逐只拉——功能不受影响，只是慢一个数量级。
    这也是为什么批量路径是「优化」而不是「唯一路径」。
    """
    p = provider("tencent")
    if p is None:
        return {}, "", "无批量源"
    if not p.health.available() and p.health.cooldown_left() > 60:
        return {}, "", f"腾讯冷却中（{p.health.cooldown_left()}s）"
    _limiter.acquire()
    try:
        out = p.batch_today(codes)
        if out:
            p.health.record_ok()
            _last_ok["batch"] = p.name
            return out, p.name, ""
        return {}, "", "批量接口返回空"
    except ProviderError as exc:
        p.health.record_fail(exc, hard=exc.hard)
        return {}, "", f"{p.name}: {exc}"
    except Exception as exc:
        p.health.record_fail(exc, hard=is_hard_failure(exc))
        return {}, "", f"{p.name}: {type(exc).__name__}: {exc}"


def probe() -> tuple[bool, str]:
    """启动前快速探测「还有源能用吗」。

    用一个真实标的试最优先的源，避免服务一起来就对着几千只股票逐个超时。
    """
    for p in candidates("daily"):
        if not p.health.available():
            continue
        try:
            rows = p.daily("600000", "1.600000", 5)
            if rows:
                p.health.record_ok()
                return True, p.name
        except Exception as exc:
            p.health.record_fail(exc, hard=is_hard_failure(exc))
    return False, ""


def status() -> dict:
    """给健康检查接口用：现在谁活着、谁在冷却。"""
    out = []
    for p in _PROVIDERS:
        snap = p.health.snapshot()
        out.append({
            "name": p.name,
            "label": p.label,
            "caps": sorted(p.caps),
            "adjust": p.adjust,
            "priority": p.priority,
            **snap,
        })
    out.sort(key=lambda x: x["priority"])
    return {"providers": out, "last_ok": dict(_last_ok)}


def reset_cooldown(name: str | None = None) -> int:
    """手动解除熔断。用户点了「立即更新」还失败时，给他一次强制重试的机会。"""
    n = 0
    for p in _PROVIDERS:
        if name and p.name != name:
            continue
        if not p.health.available():
            n += 1
        p.health.cool_until = 0.0
        p.health.streak = 0
    return n
