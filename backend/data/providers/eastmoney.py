"""东方财富行情源。

曾经是唯一的主源，2026-12 起连续出现 RemoteDisconnected（连实时列表接口都不通，
不只是 K 线），所以现在退到第三顺位。它的接口设计最完整（前复权、周月K、
5 天分时、全市场列表都有），恢复后仍是最省事的一个。

两个必须记住的坑：
  1) secid 必须是 `1.600000` 这种「市场.代码」，传 `sh600000` 会返回 rc=102 空数据，
     然后被当成「这只票没数据」静默失败——曾让整批 600 只全部拉不到。
  2) kline 接口对分钟周期返回空（实测 klt=5 无数据），分钟级必须走 trends2。
"""
from __future__ import annotations

from .base import Provider, ProviderError, row, to_secid
from .http import get_json

_KLINE_FIELDS = "f51,f52,f53,f54,f55,f56,f57"   # 日期,开,收,高,低,量,额

_KLT = {"daily": 101, "weekly": 102, "monthly": 103,
        "1": 1, "5": 5, "15": 15, "30": 30, "60": 60}

_HDR = {"Referer": "https://quote.eastmoney.com/"}


class EastMoney(Provider):
    name = "eastmoney"
    label = "东方财富"
    caps = {"daily", "minute", "intraday", "universe"}
    adjust = "qfq"
    priority = 30

    # ------------------------------------------------------------ 日K
    def daily(self, code: str, secid: str, days: int) -> list[str]:
        em_secid = to_secid(code)
        if not em_secid:
            raise ProviderError(f"无法识别市场 {code}")

        payload = get_json(
            "https://push2his.eastmoney.com/api/qt/stock/kline/get",
            {
                "secid": em_secid, "fields1": "f1,f2,f3,f4,f5,f6",
                "fields2": _KLINE_FIELDS, "klt": _KLT["daily"], "fqt": 1,
                "end": "20500101", "lmt": max(20, days),
            },
            headers=_HDR,
        )
        data = payload.get("data") or {}
        rows = data.get("klines") or []
        if not rows:
            # rc=102 是 secid 格式错误或该票无数据
            raise ProviderError(f"东财无日K数据 {code} (rc={payload.get('rc')})")
        return [str(r) for r in rows]

    # ------------------------------------------------------------ 分时
    def minute(self, code: str, secid: str, days: int) -> list[str]:
        """东财 trends2 只给最近 5 个交易日的 1 分钟，是几个源里最浅的。"""
        return self._trends(code, ndays=max(1, min(int(days), 5)))

    def intraday(self, code: str, secid: str) -> list[str]:
        rows = self._trends(code, ndays=1)
        if not rows:
            raise ProviderError(f"东财无当日分时 {code}")
        # trends2 会带上前一交易日的尾巴，只要当天
        today = rows[-1].split(",")[0][:10]
        return [r for r in rows if r.split(",")[0][:10] == today]

    def _trends(self, code: str, ndays: int) -> list[str]:
        em_secid = to_secid(code)
        if not em_secid:
            raise ProviderError(f"无法识别市场 {code}")

        payload = get_json(
            "https://push2his.eastmoney.com/api/qt/stock/trends2/get",
            {
                "secid": em_secid,
                "fields1": "f1,f2,f3,f4,f5,f6,f7,f8",
                "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
                "ndays": ndays, "iscr": 0,
            },
            headers=_HDR,
        )
        rows = (payload.get("data") or {}).get("trends") or []
        if not rows:
            raise ProviderError(f"东财无分时数据 {code}")
        return [str(r) for r in rows]

    # ------------------------------------------------------------ 股票列表
    def universe(self) -> list[dict]:
        items: list[dict] = []
        page = 1
        total = None
        while page <= 100:
            payload = get_json(
                "https://push2.eastmoney.com/api/qt/clist/get",
                {
                    "pn": page, "pz": 100, "po": 1, "np": 1, "fltt": 2, "invt": 2,
                    "fid": "f6",
                    "fs": "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23",
                    "fields": "f12,f14,f13,f6,f2",
                },
                headers=_HDR,
            )
            data = payload.get("data") or {}
            rows = data.get("diff") or []
            if total is None:
                total = data.get("total")
            if not rows:
                break
            for r in rows:
                code, name = r.get("f12"), r.get("f14")
                if not code or not name:
                    continue
                if "ST" in name or "退" in name or code.startswith(("200", "900")):
                    continue
                items.append({
                    "code": code,
                    "name": name,
                    "secid": f"{r.get('f13')}.{code}",
                    "amount": _num(r.get("f6")),
                    "price": r.get("f2"),
                })
            page += 1
            if len(rows) < 100:
                break
        if not items:
            raise ProviderError("东财股票列表为空")
        return items


def _num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0
