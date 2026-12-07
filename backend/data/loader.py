"""数据装载与派生：把接口返回的字符串 K 线，变成匹配引擎要的 numpy 序列。

月K / 周K 一律从这里由日K 聚合得出，不单独落库、不单独请求。
存一份源数据算两种视图，永远比存两份数据手工对账强。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import numpy as np


@dataclass
class KSeries:
    """一段连续的 K 线。所有周期共用同一种结构，匹配层不区分来源。"""

    dates: list[str]
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray      # 匹配只用收盘价
    amount: np.ndarray     # 成交额，用于流动性过滤
    avg: np.ndarray | None = None   # 分时均价（只有分时数据有），画均线用

    def __len__(self) -> int:
        return len(self.dates)

    def _slice(self, start: int, end: int) -> "KSeries":
        return KSeries(
            dates=self.dates[start:end],
            open=self.open[start:end],
            high=self.high[start:end],
            low=self.low[start:end],
            close=self.close[start:end],
            amount=self.amount[start:end],
            avg=None if self.avg is None else self.avg[start:end],
        )

    @classmethod
    def empty(cls) -> "KSeries":
        def z():
            return np.empty(0, dtype=np.float32)

        return cls(dates=[], open=z(), high=z(), low=z(), close=z(), amount=z())

    def slice_range(self, start: str, end: str) -> "KSeries":
        """按日期闭区间截取，用于"自定义时间段"匹配。"""
        idx = [i for i, d in enumerate(self.dates) if start <= d <= end]
        if not idx:
            return KSeries.empty()
        return self._slice(idx[0], idx[-1] + 1)

    def tail(self, n: int) -> "KSeries":
        n = min(n, len(self))
        return self._slice(len(self) - n, len(self))

    def slice_idx(self, start: int, end: int) -> "KSeries":
        """按索引区间切，用于分时按天分段。"""
        return self._slice(start, end)


def parse_klines(klines: list[list[str]]) -> KSeries:
    """东财/腾讯统一格式: ["日期,开,收,高,低,量,额", ...]

    分时数据多一列均价（第 8 列），有就带上——分时图的均线就是它，
    用收盘价另算一条会跟行情软件对不上。
    """
    dates, opens, close, high, low, amount, avg = [], [], [], [], [], [], []
    has_avg = False
    for row in klines:
        parts = str(row).split(",")
        if len(parts) < 6:
            continue
        try:
            dates.append(parts[0])
            opens.append(float(parts[1]))
            close.append(float(parts[2]))
            high.append(float(parts[3]))
            low.append(float(parts[4]))
            amount.append(float(parts[6]) if len(parts) > 6 and parts[6] else 0.0)
            if len(parts) > 7 and parts[7]:
                avg.append(float(parts[7]))
                has_avg = True
            else:
                avg.append(0.0)
        except (ValueError, IndexError):
            continue   # 单根脏数据丢弃，不因一行坏数据废掉整只股票

    return KSeries(
        dates=dates,
        open=np.asarray(opens, dtype=np.float32),
        high=np.asarray(high, dtype=np.float32),
        low=np.asarray(low, dtype=np.float32),
        close=np.asarray(close, dtype=np.float32),
        amount=np.asarray(amount, dtype=np.float32),
        avg=np.asarray(avg, dtype=np.float32) if has_avg and len(avg) == len(dates) else None,
    )


def to_monthly(daily: KSeries) -> KSeries:
    """日K 聚合为月K：收盘取末日、开盘取首日、高低取区间极值、成交额求和。"""
    return _aggregate(daily, lambda d: d[:7])


def to_weekly(daily: KSeries) -> KSeries:
    """日K 聚合为周K，按 ISO 周（年-周号）分组，跨年那一周不会被合并错。"""
    def iso_key(d: str) -> str:
        try:
            dt = datetime.strptime(d[:10], "%Y-%m-%d")
        except ValueError:
            return d[:10]
        y, w, _ = dt.isocalendar()
        return f"{y}-{w:02d}"

    return _aggregate(daily, iso_key)


def _aggregate(daily: KSeries, key_fn) -> KSeries:
    if len(daily) == 0:
        return KSeries.empty()

    buckets: dict[str, list[int]] = {}
    for i, d in enumerate(daily.dates):
        buckets.setdefault(key_fn(d), []).append(i)

    dates, opens, close, high, low, amount, avg = [], [], [], [], [], [], []
    has_avg = daily.avg is not None
    for idxs in buckets.values():
        dates.append(daily.dates[idxs[-1]])          # 用区间最后一个交易日做标签
        opens.append(float(daily.open[idxs[0]]))     # 开盘取区间第一根
        close.append(float(daily.close[idxs[-1]]))   # 收盘取区间最后一根
        high.append(float(daily.high[idxs].max()))
        low.append(float(daily.low[idxs].min()))
        amount.append(float(daily.amount[idxs].sum()))
        avg.append(float(daily.avg[idxs[-1]]) if has_avg else 0.0)

    return KSeries(
        dates=dates,
        open=np.asarray(opens, dtype=np.float32),
        high=np.asarray(high, dtype=np.float32),
        low=np.asarray(low, dtype=np.float32),
        close=np.asarray(close, dtype=np.float32),
        amount=np.asarray(amount, dtype=np.float32),
        avg=np.asarray(avg, dtype=np.float32) if has_avg else None,
    )
