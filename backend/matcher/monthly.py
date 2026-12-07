"""月K 匹配。

注意一个先天缺陷：一只股 10 年只有 120 根月K，形态彼此高度雷同，
只用形状分排序会让用户觉得"选出来都差不多"。
所以月K 结果在接口层会附带区间振幅，前端做二次排序提示。
"""
from __future__ import annotations

from ..data.loader import to_monthly
from .base import BaseMatcher


class MonthlyMatcher(BaseMatcher):
    source = "monthly"
    # 月K 的随机基线距离比日K 更长（实测 3.34），锚点要跟着调
    d_anchor = 3.34
    # 月K 序列里一根 bar 就是一个月，收益口径必须按"月"算
    forward_points = [("3月", 3), ("6月", 6), ("12月", 12)]

    def prepare_series(self, series, spec):
        # 月K 不单独存储，按需从日K 聚合，保证永远和日K 口径一致。
        # 基类拿到的是聚合后的序列，后续滑窗/边界/收益都基于它，所以这里不需要再订正 start_bounds。
        return to_monthly(series)
