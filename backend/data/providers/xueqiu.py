"""雪球行情源。

为什么值得专门接一个：它是目前唯一能稳定给到 1300 根**前复权**日K 的源
（腾讯 fqkline 只给约 640 根，请求更大值会被静默忽略）。月K 需要长历史，
640 根日K 只够换 30 个月，做月K 形态匹配时样本太薄。

代价：必须先访问一次首页拿 cookie，否则接口返回 400。所以这里维持一个
带 CookieJar 的 opener，跨请求复用。

口径警告：雪球 before 和腾讯 qfq 虽然都叫「前复权」，但除权因子的算法不同。
实测同一只票 637 根重叠区间里只有 107 根收盘价相同，最大差 27 元。
两者不能拼在同一条序列上——这点由 registry 的「换源必须整只重拉」规则保证。
"""
from __future__ import annotations

import http.cookiejar
import json
import os
import threading
import urllib.request
from datetime import datetime, timedelta, timezone

from .base import Provider, ProviderError, row, to_symbol, to_xq

_KLINE_API = "https://stock.xueqiu.com/v5/stock/chart/kline.json"
_HOME = "https://xueqiu.com/"

_TZ = timezone(timedelta(hours=8))

# 雪球的 period 取值
_PERIOD = {"daily": "day", "week": "week", "month": "month",
           "5": "5m", "15": "15m", "30": "30m", "60": "60m"}


class Xueqiu(Provider):
    name = "xueqiu"
    label = "雪球"
    caps = {"daily", "minute"}
    adjust = "qfq"
    priority = 10

    def __init__(self) -> None:
        super().__init__()
        # 每个线程一个独立会话。共享同一个 opener + CookieJar 时，
        # 4 个 worker 并发会被 CookieJar 内部的锁串行化，
        # 实测退化成单线程速度——批量拉 300 只要从 40 秒变成 2 分钟以上。
        self._local = threading.local()

    # ------------------------------------------------------------ 会话
    def _session(self) -> urllib.request.OpenerDirector:
        op = getattr(self._local, "opener", None)
        if op is not None:
            return op

        jar = http.cookiejar.CookieJar()
        # 和 http.py 保持一致：不走系统代理。代理不支持 CONNECT 时
        # 这里会报 "Tunnel connection failed: 502"，看着像雪球挂了。
        proxy = os.getenv("APP_HTTP_PROXY", "").strip()
        proxy_handler = (urllib.request.ProxyHandler({"http": proxy, "https": proxy})
                         if proxy else urllib.request.ProxyHandler({}))
        op = urllib.request.build_opener(
            proxy_handler, urllib.request.HTTPCookieProcessor(jar))
        op.addheaders = [(
            "User-Agent",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        ), ("Accept", "application/json, text/plain, */*"),
           ("Referer", "https://xueqiu.com/")]
        try:
            op.open(_HOME, timeout=12).read()
        except Exception as exc:
            raise ProviderError(f"雪球会话建立失败: {type(exc).__name__}: {exc}",
                                hard=True) from exc
        self._local.opener = op
        return op

    def _fetch(self, symbol: str, period: str, count: int) -> list[str]:
        xq = to_xq(symbol)
        if not xq:
            raise ProviderError(f"无法识别市场 {symbol}")

        op = self._session()
        url = (f"{_KLINE_API}?symbol={xq}&begin={int(datetime.now().timestamp() * 1000)}"
               f"&period={period}&type=before&count=-{abs(count)}&indicator=kline")
        try:
            raw = op.open(urllib.request.Request(url), timeout=15).read().decode("utf-8")
        except Exception as exc:
            # cookie 过期会返回 400：丢掉本线程的会话，下次调用重建
            self._local.opener = None
            raise ProviderError(f"雪球请求失败 {symbol}: {type(exc).__name__}: {exc}",
                                hard=True) from exc

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            self._local.opener = None
            raise ProviderError(f"雪球返回非 JSON: {raw[:120]!r}", hard=True) from exc

        data = payload.get("data") or {}
        cols = data.get("column") or []
        items = data.get("item") or []
        if not items or not cols:
            raise ProviderError(f"雪球无数据 {symbol}")

        idx = {name: i for i, name in enumerate(cols)}
        try:
            i_ts = idx["timestamp"]
            i_o, i_h, i_l, i_c = idx["open"], idx["high"], idx["low"], idx["close"]
        except KeyError as exc:
            raise ProviderError(f"雪球字段变更，缺 {exc}", hard=True) from exc
        i_v = idx.get("volume")
        i_a = idx.get("amount")

        out: list[str] = []
        for it in items:
            try:
                ts = it[i_ts]
                # 雪球给毫秒时间戳，按北京时间转；用 UTC 会整体偏 8 小时，
                # 跨日边界上日期就错了（09:30 的分钟线会跑到前一天）
                dt = datetime.fromtimestamp(ts / 1000, tz=_TZ)
                is_minute = period.endswith("m")
                d = dt.strftime("%Y-%m-%d %H:%M" if is_minute else "%Y-%m-%d")
                o, h, low, c = (float(it[i_o]), float(it[i_h]),
                                float(it[i_l]), float(it[i_c]))
                vol = float(it[i_v]) if i_v is not None and it[i_v] is not None else 0.0
                amt = (float(it[i_a]) if i_a is not None and it[i_a] is not None
                       else c * vol)
                out.append(row(d, o, c, h, low, vol, amt))
            except (IndexError, TypeError, ValueError):
                continue
        if not out:
            raise ProviderError(f"雪球解析后为空 {symbol}")
        return out

    # ------------------------------------------------------------ 对外
    def daily(self, code: str, secid: str, days: int) -> list[str]:
        return self._fetch(code, _PERIOD["daily"], max(60, min(days, 2000)))

    def minute(self, code: str, secid: str, days: int) -> list[str]:
        want = max(120, min(int(days) * 48 + 48, 1000))
        return self._fetch(code, _PERIOD["5"], want)

    def close(self) -> None:
        self._local.opener = None
