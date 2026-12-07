"""同花顺行情源 —— 最后的兜底，图它一个「历史长」。

同花顺的日K数据能一直追到 2001 年（total=6056 根），是所有免费源里最长的。
东财/腾讯/新浪/雪球全挂的时候，它还能给出一段足够长的历史让匹配引擎跑起来。

但它是**不复权**的，且字段顺序和别家不一样：
    日期,开,高,低,收,量,额,换手率,...
注意是「开高低收」，而统一格式要的是「开收高低」。这个顺序写错的话，
画出来的K线看着像正常的图，但每根的高低点都是错的——极难靠肉眼发现，
所以这里单独解构字段，不硬套通用解析。

last.js 只给最近约 140 根；要更长历史得按年拉 {year}.js。
"""
from __future__ import annotations

import json
from datetime import datetime

from .base import Provider, ProviderError, row, to_symbol
from .http import get_jsonp, get_text

_BASE = "https://d.10jqka.com.cn/v6/line"
_HDR = {"Referer": "https://stockpage.10jqka.com.cn/"}

# 同花顺的复权标记：00=不复权 01=前复权 02=后复权
_ADJ_NONE = "00"


class Ths(Provider):
    name = "ths"
    label = "同花顺"
    caps = {"daily"}
    adjust = "none"
    priority = 50

    def daily(self, code: str, secid: str, days: int) -> list[str]:
        symbol = to_symbol(code)
        if not symbol:
            raise ProviderError(f"无法识别市场 {code}")
        # 同花顺的路径用 hs_ 前缀 + 6 位代码，不带 sh/sz
        path = f"{_BASE}/hs_{code}/{_ADJ_NONE}/last.js"

        rows = self._read(path)
        if not rows:
            raise ProviderError(f"同花顺无数据 {code}")

        # last.js 固定约 140 根。要更长的历史，往前补年份文件。
        # 只在确实需要且缺口明显时才补，避免为了看最近 160 根去拉十年数据。
        if len(rows) < min(days, 400):
            rows = self._extend_by_year(code, rows, days)

        out: list[str] = []
        for r in rows:
            parsed = _parse_row(r)
            if parsed:
                out.append(parsed)
        if not out:
            raise ProviderError(f"同花顺解析后为空 {code}")
        return out

    # ------------------------------------------------------------ 内部
    def _read(self, path: str) -> list[str]:
        # path 传进来时已经带协议头了，不要再拼 https://
        # （之前拼过一次，URL 变成 https://https://... ，报的是 Tunnel 502，
        #  看着像代理问题，其实是自己写错了）
        text = get_text(path, headers=_HDR, retries=1)
        payload = _unwrap(text)
        data = str(payload.get("data") or "")
        return [x for x in data.split(";") if x.strip()]

    def _extend_by_year(self, code: str, rows: list[str], days: int) -> list[str]:
        """按年往前补，直到够 days 根或补满 3 年。

        限 3 年是有意的：兜底源的作用是「让服务别彻底瘫痪」，
        不是「无限回溯」。真需要十年数据，那是离线warmup的活。
        """
        have = len(rows)
        year = datetime.now().year
        merged: list[str] = []
        for back in range(0, 4):
            if have + len(merged) >= days:
                break
            path = f"{_BASE}/hs_{code}/{_ADJ_NONE}/{year - back}.js"
            try:
                merged = self._read(path) + merged
            except ProviderError:
                continue
        # 年份文件和 last.js 有重叠，用日期去重后按时间排序
        seen: set[str] = set()
        out: list[str] = []
        for r in merged + rows:
            day = r.split(",")[0]
            if day and day not in seen:
                seen.add(day)
                out.append(r)
        out.sort(key=lambda x: x.split(",")[0])
        return out


def _unwrap(text: str) -> dict:
    """同花顺返回 quotebridge_v6_line_hs_600519_00_last({...})。

    有时外面还裹一层 callback，所以取最外层括号之间的内容。
    """
    start = text.find("(")
    end = text.rfind(")")
    if start < 0 or end <= start:
        raise ProviderError(f"同花顺非 JSONP: {text[:100]!r}", hard=True)
    try:
        return json.loads(text[start + 1:end])
    except json.JSONDecodeError as exc:
        raise ProviderError(f"同花顺解析失败: {text[start:start + 100]!r}",
                            hard=True) from exc


def _parse_row(raw: str) -> str | None:
    """字段顺序：日期,开,高,低,收,量(股),额(元),换手率,...

    特别注意第 2~5 位是「开高低收」，统一格式要「开收高低」，
    取的时候必须换位。这是整份代码里最容易写错的一行。
    """
    parts = raw.strip().split(",")
    if len(parts) < 7:
        return None
    try:
        d = parts[0]
        o = float(parts[1])
        h = float(parts[2])
        low = float(parts[3])
        c = float(parts[4])
        vol = float(parts[5])
        amt = float(parts[6])
    except (TypeError, ValueError):
        return None
    if not d or len(d) != 8:
        return None
    day = f"{d[0:4]}-{d[4:6]}-{d[6:8]}"
    return row(day, o, c, h, low, vol, amt)
