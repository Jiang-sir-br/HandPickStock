"""数据源抽象层。

为什么要有这一层：免费行情接口的可用性完全掌握在别人手里——东财封 IP 能封
几十分钟到几天，腾讯偶尔 501，新浪改字段不通知。原来把东财写死在 source.py 里，
它一挂整个应用就只剩「匹配中」转圈。这里把每个源做成一个可插拔的 Provider，
由 registry 按优先级链式降级，一个不行自动换下一个。

契约（重要）：所有 Provider 的返回值必须是同一种字符串格式
    "日期,开,收,高,低,量,额"            # 日K / 周K / 月K
    "日期,开,收,高,低,量,额,均价"        # 分时
上层 parse_klines 只认这个格式，所以换成谁的数据，匹配层一行都不用改。

复权口径（最容易埋雷的地方）：
    前复权的"前"指的是最后一次除权日之后的价格不变，之前的全部按复权因子重算。
    不同源的重算算法并不完全一致——实测同一只票，腾讯 qfq 和雪球 before 在
    637 根重叠区间里只有 107 根收盘价相同，最大差 27 元。
    所以：一段连续的历史序列只能来自同一个源。切换源必须整只重拉，
    绝不允许「前面用 A 的，新几根用 B 的」拼接，那样会拼出一条断崖。
    这条规则由 adjust 字段和缓存里的 source 标记共同保证。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field


class ProviderError(RuntimeError):
    """单个源取数失败。

    hard=True 表示「这个源整体不可用」（连接被重置、403、429 限流），
    应当立刻熔断；hard=False 表示「只是这只票没数据」（停牌、退市、代码错），
    不该因此把整个源判死——否则一只退市股就能让全市场都走备用源。
    """

    def __init__(self, message: str, *, hard: bool = False):
        super().__init__(message)
        self.hard = hard


def is_hard_failure(exc: BaseException) -> bool:
    """判断一次失败是不是「源级」故障。

    urllib 的异常类型在不同 Python 版本上不完全一致，所以按类名和文本兜一层，
    比精确 import 每个异常类更抗变化。
    """
    name = type(exc).__name__
    text = str(exc).lower()

    if name in ("RemoteDisconnected", "ConnectionResetError", "ConnectionRefusedError",
                "TimeoutError", "socket.timeout", "SSLError", "IncompleteRead"):
        return True
    if name in ("HTTPError", "URLError"):
        # 4xx/5xx 基本都是源侧问题；DNS 失败、连接被拒也是
        return True
    for needle in ("connection reset", "connection aborted", "timed out",
                   "tunnel connection failed", "bad gateway", "too many requests",
                   "remote end closed", "empty reply"):
        if needle in text:
            return True
    return False


@dataclass
class Health:
    """单个源的运行状态，同时用于熔断和前端展示。"""

    ok: int = 0                 # 累计成功次数
    fail: int = 0               # 累计失败次数
    streak: int = 0             # 连续失败次数，成功即清零
    cool_until: float = 0.0     # 熔断到期时间戳
    last_error: str = ""
    last_ok_at: float = 0.0

    # 连续失败几次才熔断。设 3 而不是 1：偶发的单只超时很常见，
    # 立即熔断会让源在可用/不可用之间反复横跳，反而拉低整体成功率。
    BREAK_AFTER = 3
    COOL_SECONDS = 300.0        # 软熔断 5 分钟
    HARD_COOL_SECONDS = 900.0   # 源级故障 15 分钟

    def available(self) -> bool:
        return time.time() >= self.cool_until

    def record_ok(self) -> None:
        self.ok += 1
        self.streak = 0
        self.last_ok_at = time.time()

    def record_fail(self, exc: BaseException, *, hard: bool) -> None:
        self.fail += 1
        self.streak += 1
        self.last_error = f"{type(exc).__name__}: {exc}"[:200]
        if hard:
            # 源级故障不用等到连续三次，立刻熔断
            self.cool_until = time.time() + self.HARD_COOL_SECONDS
            self.streak = 0
        elif self.streak >= self.BREAK_AFTER:
            self.cool_until = time.time() + self.COOL_SECONDS
            self.streak = 0

    def cooldown_left(self) -> int:
        return max(0, int(self.cool_until - time.time()))

    def snapshot(self) -> dict:
        total = self.ok + self.fail
        return {
            "ok": self.ok,
            "fail": self.fail,
            "rate": round(self.ok / total * 100) if total else None,
            "available": self.available(),
            "cooldown": self.cooldown_left(),
            "last_error": self.last_error,
        }


class Provider:
    """一个行情数据源。

    caps 声明能提供哪些数据，registry 只把请求派给支持的源，
    避免「让新浪去取当日分时」这种注定失败的尝试浪费一次超时。

    这里刻意**不用 dataclass**：子类是靠覆盖类属性来声明 name / caps / adjust 的，
    而 dataclass 生成的 __init__ 会把父类默认值写成实例属性，
    一实例化就把子类的类属性全部冲掉——表现是所有源都叫 "base"、caps 为空、
    路由一个都派不出去。这个坑踩过一次，别再改回去。
    """

    name: str = "base"
    label: str = "未命名源"
    caps: set[str] = set()      # daily / minute / intraday / universe
    adjust: str = "none"        # qfq（前复权）/ none（不复权）
    priority: int = 100         # 数字小优先；同档按列表顺序

    def __init__(self) -> None:
        # 每个实例一份独立状态，绝不能写成类属性——那会让所有实例共用熔断计数
        self.health = Health()

    def supports(self, kind: str) -> bool:
        return kind in self.caps

    # 以下四个由子类实现，不支持的直接抛 ProviderError
    def daily(self, code: str, secid: str, days: int) -> list[str]:
        raise ProviderError(f"{self.name} 不支持日K", hard=False)

    def minute(self, code: str, secid: str, days: int) -> list[str]:
        raise ProviderError(f"{self.name} 不支持分时历史", hard=False)

    def intraday(self, code: str, secid: str) -> list[str]:
        raise ProviderError(f"{self.name} 不支持当日分时", hard=False)

    def universe(self) -> list[dict]:
        raise ProviderError(f"{self.name} 不支持股票列表", hard=False)

    def close(self) -> None:
        """释放连接资源。雪球这种要维持 cookie 会话的源需要。"""


# ---------------------------------------------------------------- 代码格式互转

def to_symbol(code: str) -> str | None:
    """6 位代码 -> 腾讯/新浪的 symbol（sh600000）。"""
    if code.startswith("6"):
        return f"sh{code}"
    if code.startswith(("0", "3")):
        return f"sz{code}"
    if code.startswith(("8", "4", "9")):
        return f"bj{code}"
    return None


def to_secid(code: str) -> str | None:
    """6 位代码 -> 东财 secid（1.600000 / 0.000001）。

    东财拿到 sh600000 会返回 rc=102 空数据，然后被当成「这只票没数据」静默失败。
    这个格式差异曾经让整批 600 只全部拉不到，务必只在东财源里用。
    """
    if code.startswith("6"):
        return f"1.{code}"
    if code.startswith(("0", "3", "8", "4", "9")):
        return f"0.{code}"
    return None


def to_xq(symbol_code: str) -> str | None:
    """6 位代码 -> 雪球 symbol（SH600000）。"""
    s = to_symbol(symbol_code)
    return s.upper() if s else None


def row(d: str, o: float, c: float, h: float, low: float,
        vol: float = 0.0, amt: float = 0.0, avg: str = "") -> str:
    """统一拼一行。"日期,开,收,高,低,量,额[,均价]" —— 注意是「开收高低」，
    不是常见的「开高低收」。上游 parse_klines 按这个顺序读，写反了
    高开低收全会错位，画出来的K线长得像但完全不对，极难排查。
    """
    base = f"{d},{o:.2f},{c:.2f},{h:.2f},{low:.2f},{vol:.0f},{amt:.2f}"
    return f"{base},{avg}" if avg else base
