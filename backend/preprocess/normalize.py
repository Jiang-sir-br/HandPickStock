"""归一化：全系统唯一入口。

别处不许再写 (x - mean) / std。同一个概念两处实现，就是三个月后不一致的开始。

归一化剥掉了什么，必须想清楚：
  减均值   -> 剥掉绝对价位（10 元和 100 元的股可以有同样形态）
  除标准差 -> 剥掉波动幅度（但要单独把振幅存下来，见 ShapeVector.amplitude）
  不翻转   -> 趋势方向必须保留，先跌后涨 != 先涨后跌
"""
from __future__ import annotations

import numpy as np


def zscore_rows(matrix: np.ndarray) -> np.ndarray:
    """按行做 Z-score，返回 float32。常数行（方差为 0）输出全 0，由调用方过滤。"""
    m = matrix.astype(np.float32, copy=False)
    mean = m.mean(axis=1, keepdims=True)
    std = m.std(axis=1, keepdims=True)
    std = np.where(std < 1e-8, 1.0, std)
    return (m - mean) / std


def amplitude_rows(matrix: np.ndarray) -> np.ndarray:
    """窗口原始振幅 (max-min)/mean，用于"同样形状但波动完全不同"的过滤。"""
    m = matrix.astype(np.float32, copy=False)
    mean = np.abs(m.mean(axis=1))
    mean = np.where(mean < 1e-8, 1.0, mean)
    return (m.max(axis=1) - m.min(axis=1)) / mean
