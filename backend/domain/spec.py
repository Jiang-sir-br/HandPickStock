"""领域模型：一次查询的定义 + 统一的形状向量。

这两个类是全系统契约的根，任何匹配逻辑只认它们。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import numpy as np

Source = Literal["daily", "monthly", "minute", "intraday"]

# 跨度合法区间：(最小, 最大, 单位说明)
SPAN_RULES: dict[Source, tuple[int, int]] = {
    "daily": (10, 250),      # 交易日
    "monthly": (6, 120),     # 自然月
    "minute": (10, 48),      # 5 分钟粒度下一天 48 根，不允许跨天拼形态
    "intraday": (10, 240),   # 当日分钟数
}

# 形状向量维度：分时形态更细，给 48 点；其余 32 点
POINTS_BY_SOURCE: dict[Source, int] = {
    "daily": 32,
    "monthly": 32,
    "minute": 48,
    "intraday": 48,
}


class SpecError(ValueError):
    """入参非法。带 code 便于前端区分提示文案。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ShapeSpec:
    """一次形态匹配的完整定义。frozen 是故意的——下游任何人想改都得新建一个。"""

    source: Source = "daily"
    span: int = 20
    interval: int = 5                                  # 仅 minute 生效
    custom_range: tuple[str, str] | None = None        # ("2026-03-01","2026-06-30")

    @property
    def points(self) -> int:
        return POINTS_BY_SOURCE[self.source]

    @property
    def allow_prefix(self) -> bool:
        return self.source == "intraday"

    def validate(self) -> None:
        if self.source not in SPAN_RULES:
            raise SpecError("SOURCE_INVALID", f"不支持的周期 {self.source}，可选 daily/monthly/minute/intraday")
        lo, hi = SPAN_RULES[self.source]
        if not (lo <= self.span <= hi):
            unit = {"daily": "个交易日", "monthly": "个月", "minute": "根分钟K", "intraday": "分钟"}
            raise SpecError(
                "SPAN_OUT_OF_RANGE",
                f"跨度需在 {lo}-{hi} {unit[self.source]}之间，当前 {self.span}",
            )
        if self.custom_range:
            start, end = self.custom_range
            if start >= end:
                raise SpecError("RANGE_INVALID", f"自定义区间起点 {start} 必须早于终点 {end}")
        if self.source == "minute" and self.interval not in (1, 5, 15, 30, 60):
            raise SpecError("INTERVAL_INVALID", f"分钟周期只支持 1/5/15/30/60，当前 {self.interval}")
        if self.source == "minute":
            # 分时匹配不跨天，所以跨度不能超过一天能容纳的 bar 数
            max_bars = max(1, 240 // self.interval)
            if self.span > max_bars:
                raise SpecError(
                    "SPAN_OUT_OF_RANGE",
                    f"{self.interval} 分钟粒度下一天只有 {max_bars} 根 K，跨度不能超过它（形态不跨交易日）",
                )


@dataclass
class ShapeVector:
    """所有周期归一到这一个表示。匹配引擎只认它，不认行情来源。"""

    vec: np.ndarray              # (points,) float32，均值 0 方差 1
    amplitude: float             # 原始振幅 (max-min)/mean，归一化时被剥掉，单独保留
    meta: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.vec = np.asarray(self.vec, dtype=np.float32)
        if self.vec.ndim != 1:
            raise ValueError(f"形状向量必须是一维，当前 {self.vec.shape}")
        # 退化形态（一条直线）没有匹配价值，直接判无效
        if not np.isfinite(self.vec).all() or float(np.abs(self.vec).max()) < 1e-6:
            raise ValueError("形状向量退化（近似水平线），无法匹配")
