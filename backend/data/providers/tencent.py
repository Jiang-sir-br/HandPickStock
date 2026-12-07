"""腾讯行情源。

为什么放在优先级第一位：它是最稳的。东财封 IP 的时候腾讯基本还能用，
真正需要降级到新浪/同花顺的次数很少。

三个接口分工：
  fqkline    日/周/月K，qfq=前复权。稳定给约 640 根（请求超过 1000 会被忽略）
  mkline     m5/m15/m30/m60 分钟K，一次约 480 根（≈20 个交易日）
  day/query  最近 5 个交易日的 1 分钟分时，一次全给
  minute/query 当日 1 分钟分时

注意 mkline 必须走 ifzq.gtimg.cn，走 web.ifzq.gtimg.cn 会 502。
"""
from __future__ import annotations

import json

from .base import Provider, ProviderError, is_hard_failure, row, to_symbol
from .http import get_json, get_text


class Tencent(Provider):
    name = "tencent"
    label = "腾讯财经"
    caps = {"daily", "minute", "intraday", "universe"}
    adjust = "qfq"
    priority = 20

    # ------------------------------------------------------------ 日K
    def daily(self, code: str, secid: str, days: int) -> list[str]:
        symbol = to_symbol(code)
        if not symbol:
            raise ProviderError(f"无法识别市场 {code}")

        # 超过 1000 会被服务端忽略并回落到默认 640 根，所以夹一下，
        # 免得请求 1300 却只拿到 640 还以为是数据缺失
        want = max(20, min(days, 1000))
        payload = get_json(
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
            {"param": f"{symbol},day,,,{want},qfq"},
        )
        if payload.get("code") not in (0, None):
            raise ProviderError(f"腾讯返回 {payload.get('code')}: {payload.get('msg')}")

        node = (payload.get("data") or {}).get(symbol) or {}
        rows = node.get("qfqday") or node.get("day") or []
        if not rows:
            raise ProviderError(f"腾讯无日K数据 {code}")

        out: list[str] = []
        for r in rows:
            if len(r) < 6:
                continue
            d, o, c, h, low, vol = r[0], r[1], r[2], r[3], r[4], r[5]
            try:
                vol_f = float(vol)
                # 腾讯量的单位是「手」，1 手 = 100 股。成交额接口不直接给，
                # 用 收盘价 × 股数 估算。这个值只用于流动性过滤，不需要精确。
                amt = float(c) * vol_f * 100.0
                out.append(row(str(d), float(o), float(c), float(h), float(low),
                               vol_f, amt))
            except (TypeError, ValueError):
                continue
        if not out:
            raise ProviderError(f"腾讯日K解析后为空 {code}")
        return out

    # ------------------------------------------------------------ 分时历史
    def minute(self, code: str, secid: str, days: int) -> list[str]:
        """5 分钟K。一次约 480 根 ≈ 20 个交易日，够画分时历史了。"""
        symbol = to_symbol(code)
        if not symbol:
            raise ProviderError(f"无法识别市场 {code}")

        # 请求根数按「每日 48 根」折算，夹在合理区间
        want = max(120, min(int(days) * 48 + 48, 640))
        payload = get_json(
            "https://ifzq.gtimg.cn/appstock/app/kline/mkline",
            {"param": f"{symbol},m5,,,{want}"},
        )
        node = (payload.get("data") or {}).get(symbol) or {}
        rows = node.get("m5") or []
        if not rows:
            raise ProviderError(f"腾讯无5分钟数据 {code}")

        out: list[str] = []
        for r in rows:
            if len(r) < 6:
                continue
            ts, o, c, h, low, vol = r[0], r[1], r[2], r[3], r[4], r[5]
            # mkline 的时间是 202612041500 这种紧凑格式，补成 2026-12-04 15:00
            t = str(ts)
            if len(t) == 12 and t.isdigit():
                t = f"{t[0:4]}-{t[4:6]}-{t[6:8]} {t[8:10]}:{t[10:12]}"
            try:
                vol_f = float(vol)
                out.append(row(t, float(o), float(c), float(h), float(low),
                               vol_f, float(c) * vol_f * 100.0))
            except (TypeError, ValueError):
                continue
        if not out:
            raise ProviderError(f"腾讯5分钟解析后为空 {code}")
        return out

    # ------------------------------------------------------------ 当日分时
    def intraday(self, code: str, secid: str) -> list[str]:
        """当日 1 分钟。格式 "0930 1489.88 726 108165288.00"
        只有时间/价/量/额，没有开高低——分时图不画蜡烛，够用。
        """
        symbol = to_symbol(code)
        if not symbol:
            raise ProviderError(f"无法识别市场 {code}")

        payload = get_json(
            "https://web.ifzq.gtimg.cn/appstock/app/minute/query",
            {"code": symbol},
        )
        node = ((payload.get("data") or {}).get(symbol) or {}).get("data") or {}
        raw_date = str(node.get("date") or "")
        lines = node.get("data") or []
        if not raw_date or not lines:
            raise ProviderError(f"腾讯无当日分时 {code}")

        day = (f"{raw_date[0:4]}-{raw_date[4:6]}-{raw_date[6:8]}"
               if len(raw_date) == 8 and raw_date.isdigit() else raw_date)

        return _parse_minute_lines(day, lines)

    def intraday_multi(self, code: str, days: int = 5) -> list[str]:
        """最近 N 个交易日的 1 分钟，一次请求全给（腾讯 day/query）。

        这个接口比 minute/query 划算得多：同样是一次请求，拿到 5 天而不是 1 天。
        """
        symbol = to_symbol(code)
        if not symbol:
            raise ProviderError(f"无法识别市场 {code}")
        payload = get_json(
            "https://web.ifzq.gtimg.cn/appstock/app/day/query",
            {"code": symbol},
        )
        node = (payload.get("data") or {}).get(symbol) or {}
        day_blocks = node.get("data") or []
        out: list[str] = []
        for block in day_blocks[-max(1, days):]:
            raw_date = str(block.get("date") or "")
            day = (f"{raw_date[0:4]}-{raw_date[4:6]}-{raw_date[6:8]}"
                   if len(raw_date) == 8 and raw_date.isdigit() else raw_date)
            out.extend(_parse_minute_lines(day, block.get("data") or []))
        if not out:
            raise ProviderError(f"腾讯无多日分时 {code}")
        return out

    # ------------------------------------------------------------ 批量快照
    def batch_today(self, codes: list[str]) -> dict[str, str]:
        """一次拿一批股票的当日 K 线。60 只一行请求，这是日更提速的关键。

        逐只拉 2000 只要十几分钟，批量只要几十秒。差别在于「请求次数」而不是
        「数据量」——限流是按请求数算的。

        为什么补当日这一根是安全的：前复权的定义就是「最新价不变、历史按
        因子重算」，所以今天的 K 线在前复权口径下本来就等于真实成交价。
        万一今天正好除权，历史需要重算，那由 source._merge_klines 的价格漂移
        检测兜住——会发现重叠区间对不上，触发整只重拉。

        返回 {code: (行, 昨收)}。昨收是给调用方做除权检测用的：本地缓存最后一根
        还留着除权前的旧价格时，它和这里的昨收对不上，就说明要整只重拉。
        取不到当日数据的股票不会出现在结果里（停牌、退市、代码不存在）。
        """
        out: dict[str, tuple[str, float]] = {}
        symbols = [(c, to_symbol(c)) for c in codes]
        symbols = [(c, s) for c, s in symbols if s]
        if not symbols:
            return out

        by_symbol = {s: c for c, s in symbols}
        # 60 只一批：再大 URL 会被截断，再小请求数就多了
        chunk = 60
        for i in range(0, len(symbols), chunk):
            part = [s for _, s in symbols[i:i + chunk]]
            url = "https://qt.gtimg.cn/q=" + ",".join(part)
            try:
                text = get_text(url, headers={"Referer": "https://gu.qq.com/"},
                                encoding="gbk", timeout=12)
            except ProviderError:
                # 整批失败不影响其他批；外层按「返回里没有这只」判定失败
                continue

            for line in text.splitlines():
                parsed = _parse_qt_line(line, by_symbol)
                if parsed:
                    code, rowstr, prev = parsed
                    out[code] = (rowstr, prev)
        return out

    # ------------------------------------------------------------ 股票列表
    def universe(self) -> list[dict]:
        """全市场排行，按成交额降序翻页。

        腾讯这个接口一次最多给 200 条，offset 翻页。翻到空为止。
        """
        items: list[dict] = []
        seen: set[str] = set()
        offset = 0
        while offset < 6000:
            payload = get_json(
                "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList",
                {"board_code": "aStock", "sort_type": "turnover", "direct": "down",
                 "offset": offset, "count": 200},
            )
            rows = ((payload.get("data") or {}).get("rank_list")) or []
            if not rows:
                break
            for r in rows:
                sym = str(r.get("code") or "")      # sz300308
                code = sym[-6:] if len(sym) >= 6 else ""
                name = str(r.get("name") or "")
                if len(code) != 6 or not name or code in seen:
                    continue
                if "ST" in name or "退" in name or code.startswith(("200", "900")):
                    continue
                seen.add(code)
                try:
                    amount = float(r.get("turnover") or 0)
                except (TypeError, ValueError):
                    amount = 0.0
                items.append({
                    "code": code,
                    "name": name,
                    "secid": _secid_of(code),
                    "amount": amount,
                    "price": r.get("zxj"),
                })
            offset += len(rows)
            if len(rows) < 200:
                break
        if not items:
            raise ProviderError("腾讯股票列表为空")
        return items


def _secid_of(code: str) -> str:
    if code.startswith("6"):
        return f"1.{code}"
    return f"0.{code}"


def _parse_qt_line(line: str, by_symbol: dict[str, str]
                   ) -> tuple[str, str, float] | None:
    """解析 v_sh600519="1~贵州茅台~600519~1513.00~...".

    字段位置（腾讯行情协议的固定顺序，实测过的，不要凭感觉改）：
      1 名称 / 3 当前价 / 4 昨收 / 5 今开 / 30 时间 / 33 最高 / 34 最低
      36 成交量(手) / 37 成交额(万元)
    """
    if "=" not in line:
        return None
    key, _, val = line.partition("=")
    sym = key.strip().replace("v_", "")
    code = by_symbol.get(sym)
    if not code:
        return None

    f = val.strip().strip('"').split("~")
    if len(f) < 38:
        return None

    try:
        price = float(f[3])
        # 停牌时价格是 0，不能写进 K 线——会把均线和形态全带偏
        if price <= 0:
            return None
        open_px = float(f[5]) or price
        high = float(f[33]) or price
        low = float(f[34]) or price
        vol = float(f[36] or 0)
        amt = float(f[37] or 0) * 10000.0        # 万元 -> 元
        prev = float(f[4] or 0)                  # 昨收，除权检测用
    except (TypeError, ValueError):
        return None

    stamp = f[30].strip()
    if len(stamp) < 8 or not stamp[:8].isdigit():
        return None
    day = f"{stamp[0:4]}-{stamp[4:6]}-{stamp[6:8]}"

    return code, row(day, open_px, price, high, low, vol, amt), prev


def _parse_minute_lines(day: str, lines: list[str]) -> list[str]:
    """腾讯分时行 "0930 1489.88 726 108165288.00" -> 统一格式。

    分时没有开高低，用同一个价格填三列——分时图只画折线和均价线，
    蜡烛字段是占位，让下游结构不用为分时开特例。
    均价列留空：腾讯不直接给，画图时会按累计额/累计量自己算。
    """
    out: list[str] = []
    for line in lines:
        parts = str(line).split()
        if len(parts) < 3:
            continue
        try:
            hm, price = parts[0], float(parts[1])
            vol = float(parts[2])
            amt = float(parts[3]) if len(parts) > 3 else 0.0
        except (TypeError, ValueError):
            continue
        t = date_time(day, hm)
        out.append(row(t, price, price, price, price, vol, amt))
    return out


def date_time(day: str, hm: str) -> str:
    """把 "0930" 拼到日期后面，得到 "2026-12-04 09:30"。"""
    hm = str(hm)
    if len(hm) == 4 and hm.isdigit():
        return f"{day} {hm[0:2]}:{hm[2:4]}"
    return day
