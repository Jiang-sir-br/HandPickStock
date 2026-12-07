"""备用数据源：腾讯 K 线 + 新浪全市场列表。

为什么要有这个文件：东财接口对密集请求会直接封 IP（实测连续拉 300+ 只后，
连 K 线接口都返回空，且持续几十分钟）。单点依赖一个免费源，等于把自己的可用性
押在别人的风控策略上。

两个备用源的数据格式和东财不同，这里统一转成东财那套
"日期,开,收,高,低,量,额" 的字符串格式，上层解析代码一行都不用改。
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

_UA = {
    "User-Agent": "Mozilla/5.0",
    "Referer": "https://finance.sina.com.cn",
}


class FallbackError(RuntimeError):
    pass


def _get(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(url, headers=_UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def to_symbol(code: str) -> str | None:
    """6 位代码 -> 带市场前缀的 symbol（腾讯用）。不认识的代码段返回 None。"""
    if code.startswith("6"):
        return f"sh{code}"
    if code.startswith(("0", "3")):
        return f"sz{code}"
    if code.startswith(("8", "4", "9")):
        return f"bj{code}"
    return None


def to_secid(code: str) -> str | None:
    """6 位代码 -> 东财 secid（市场.代码）。1 = 沪市，0 = 深市/北交所。

    这两个格式不能混用：东财拿到 "sh600000" 会返回 rc=102 空数据，
    然后被当成"这只股票没数据"，整批拉取静默失败。
    """
    if code.startswith("6"):
        return f"1.{code}"
    if code.startswith(("0", "3", "8", "4", "9")):
        return f"0.{code}"
    return None


# ---------------------------------------------------------------- 腾讯 K 线

def fetch_kline_qq(code: str, days: int = 1300) -> list[str]:
    """前复权日K。腾讯返回 [日期,开,收,高,低,量(手)]，补上估算成交额。"""
    symbol = to_symbol(code)
    if not symbol:
        raise FallbackError(f"无法识别市场 {code}")

    url = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?"
           + urllib.parse.urlencode({"param": f"{symbol},day,,,{days},qfq"}))
    payload = json.loads(_get(url))
    if payload.get("code") != 0:
        raise FallbackError(f"腾讯返回异常：{payload.get('msg')}")

    node = (payload.get("data") or {}).get(symbol) or {}
    rows = node.get("qfqday") or node.get("day") or []
    if not rows:
        raise FallbackError(f"腾讯无数据 {code}")

    out: list[str] = []
    for r in rows:
        if len(r) < 6:
            continue
        d, o, c, h, low, vol = r[0], r[1], r[2], r[3], r[4], r[5]
        try:
            amount = float(c) * float(vol) * 100.0    # 量单位是手，乘 100 折成股
        except (TypeError, ValueError):
            amount = 0.0
        out.append(f"{d},{o},{c},{h},{low},{vol},{amount:.2f}")
    return out


# ---------------------------------------------------------------- 新浪股票列表

def fetch_universe_sina(max_pages: int = 80) -> list[dict]:
    """全市场 A 股列表。node=hs_a 覆盖沪深主板/创业板/科创板/北交所。"""
    items: list[dict] = []
    seen: set[str] = set()

    for page in range(1, max_pages + 1):
        params = {
            "page": page, "num": 100, "sort": "symbol", "asc": 1,
            "node": "hs_a", "symbol": "", "_s_r_a": "page",
        }
        url = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
               "Market_Center.getHQNodeData?" + urllib.parse.urlencode(params))
        try:
            raw = _get(url, timeout=15)
            rows = json.loads(raw) if raw.strip().startswith("[") else []
        except Exception:
            break
        if not rows:
            break

        for r in rows:
            code = str(r.get("code") or "")
            name = str(r.get("name") or "")
            if len(code) != 6 or not name:
                continue
            if "ST" in name or "退" in name:
                continue
            if code in seen:
                continue
            symbol = to_secid(code)
            if not symbol:
                continue
            seen.add(code)
            items.append({
                "code": code,
                "name": name,
                "secid": symbol,
                "amount": _num(r.get("amount")),
                "price": r.get("trade"),
            })

        if len(rows) < 100:
            break

    if not items:
        raise FallbackError("新浪股票列表为空")
    return items


def _num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def fetch_daily_many(codes: list[str], days: int = 1300, workers: int = 6) -> dict[str, list[str]]:
    """并发从腾讯拉日K。单只失败不影响整体。"""
    out: dict[str, list[str]] = {}

    def work(code: str):
        try:
            return code, fetch_kline_qq(code, days)
        except Exception:
            return code, []

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for code, rows in pool.map(work, codes):
            if rows:
                out[code] = rows
    return out
