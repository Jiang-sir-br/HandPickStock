"""日K 匹配：最常用的路径，也是自定义时间段匹配的默认形态来源。"""
from __future__ import annotations

from .base import BaseMatcher


class DailyMatcher(BaseMatcher):
    source = "daily"
