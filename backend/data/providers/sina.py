"""新浪行情源。

两个用处：
  1) 日K / 分钟K 兜底。日K 深度 1023 根，比腾讯的 640 根深。
     分钟K 的 scale=5 能给 1023 根（约 22 个交易日），是几个源里分时历史最长的。
  2) 全市场股票列表兜底。

口径警告：新浪的 K 线是**不复权**的。它和腾讯 qfq 混在一条序列上，
除权日会出现真实的价格跳空（比如 10 送 10 直接砍半），32 点重采样后
形态完全变样。所以它的 adjust 标记为 none，只能做最后兜底，
且缓存里会记下 source，下次优先回到前复权源时整只重拉。
"""
from __future__ import annotations

import json

from .base import Provider, ProviderError, row, to_symbol
from .http import get_text

_KLINE_API = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
              "CN_MarketData.getKLineData")
_LIST_API = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
             "Market_Center.getHQNodeData")

_HDR = {"Referer": "https://finance.sina.com.cn"}

# 新浪的 scale 是「分钟数」，240 就是一天（4 小时交易）
_SCALE = {"daily": 240, "5": 5, "15": 15, "30": 30, "60": 60}


class Sina(Provider):
    name = "sina"
    label = "新浪财经"
    caps = {"daily", "minute", "universe"}
    adjust = "none"
    priority = 40

    def daily(self, code: str, secid: str, days: int) -> list[str]:
        return self._kline(code, _SCALE["daily"], max(30, min(days, 1023)))

    def minute(self, code: str, secid: str, days: int) -> list[str]:
        # 新浪不支持直接指定「几天」，只能按根数要。5 分钟一天 48 根。
        want = max(120, min(int(days) * 48 + 48, 1023))
        return self._kline(code, _SCALE["5"], want)

    def _kline(self, code: str, scale: int, datalen: int) -> list[str]:
        symbol = to_symbol(code)
        if not symbol:
            raise ProviderError(f"无法识别市场 {code}")

        # 新浪这个接口是 GET 带 query，直接拼；它不认 urllib 的 dict 编码顺序问题，
        # 但参数名必须完全一致
        url = (f"{_KLINE_API}?symbol={symbol}&scale={scale}&ma=no&datalen={datalen}")
        text = get_text(url, headers=_HDR)

        rows = _loads_loose(text)
        if not rows:
            raise ProviderError(f"新浪无K线数据 {code}")

        out: list[str] = []
        for r in rows:
            try:
                d = str(r["day"])
                o = float(r["open"])
                c = float(r["close"])
                h = float(r["high"])
                low = float(r["low"])
                vol = float(r.get("volume") or 0)     # 单位是股
            except (KeyError, TypeError, ValueError):
                continue
            # 新浪不给成交额，用 收盘价 × 股数 估。只用于流动性过滤。
            out.append(row(d, o, c, h, low, vol, c * vol))
        if not out:
            raise ProviderError(f"新浪K线解析后为空 {code}")
        return out

    def universe(self) -> list[dict]:
        items: list[dict] = []
        seen: set[str] = set()
        for page in range(1, 61):
            url = (f"{_LIST_API}?page={page}&num=100&sort=symbol&asc=1"
                   f"&node=hs_a&symbol=&_s_r_a=page")
            text = get_text(url, headers=_HDR, retries=1)
            rows = _loads_loose(text)
            if not rows:
                break
            for r in rows:
                code = str(r.get("code") or "")
                name = str(r.get("name") or "")
                if len(code) != 6 or not name or code in seen:
                    continue
                if "ST" in name or "退" in name or code.startswith(("200", "900")):
                    continue
                seen.add(code)
                items.append({
                    "code": code,
                    "name": name,
                    "secid": _secid(code),
                    "amount": _num(r.get("amount")),
                    "price": r.get("trade"),
                })
            if len(rows) < 100:
                break
        if not items:
            raise ProviderError("新浪股票列表为空")
        return items


def _loads_loose(text: str) -> list:
    """新浪返回的 JSON 有时 key 不带引号（{day:"...",open:1}），标准 json 会炸。

    历史上这个接口的格式变过几次，所以先试标准解析，失败再补引号重试。
    """
    text = text.strip()
    if not text or text in ("null", "[]"):
        return []
    try:
        data = json.loads(text)
        return data if isinstance(data, list) else []
    except json.JSONDecodeError:
        pass

    import re
    # 给裸 key 补上双引号： {day: -> {"day":
    fixed = re.sub(r'([{,]\s*)([A-Za-z_]\w*)\s*:', r'\1"\2":', text)
    try:
        data = json.loads(fixed)
        return data if isinstance(data, list) else []
    except json.JSONDecodeError:
        return []


def _secid(code: str) -> str:
    if code.startswith("6"):
        return f"1.{code}"
    return f"0.{code}"


def _num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0
