"""分时历史匹配。

工程取舍：只用 5 分钟粒度做形态匹配，1 分钟数据只用于前端画图。
算过一笔账——1 分钟粒度下近 20 日窗口矩阵要 3.0 GB 内存，得加机器；
5 分钟粒度 614 MB，8G 机器随便放，而日内 48 个点描述形态已经够用。
这条取舍决定了这个项目一个人能不能维护。
"""
from __future__ import annotations

from .base import BaseMatcher


class MinuteMatcher(BaseMatcher):
    source = "minute"
    # 5 分钟粒度：12 根约 1 小时，48 根正好一个交易日
    forward_points = [("1时", 12), ("2时", 24), ("1日", 48)]

    def segments(self, series, spec):
        """按交易日切段。跨隔夜缺口的窗口没有交易意义，必须断开。"""
        dates = series.dates
        if not dates:
            return []
        out = []
        start = 0
        cur = dates[0][:10]
        for i in range(1, len(dates)):
            if dates[i][:10] != cur:
                out.append((start, series.slice_idx(start, i)))
                start = i
                cur = dates[i][:10]
        out.append((start, series.slice_idx(start, len(dates))))
        return out

    def iter_source(self):
        return self.store.minute_series().items()

    def get_source_series(self, code: str):
        return self.store.minute_series()[code]
