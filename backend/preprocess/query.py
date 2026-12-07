"""把用户手绘的线转成统一的形状向量。

两个容易错的地方：
  1. 画布 y 轴向下，行情 y 轴向上，必须翻转，否则"先跌后涨"会被当成"先涨后跌"
  2. 用户画的点数远多于 32，且横向间距不均，必须按 x 等距重采样后再归一化
"""
from __future__ import annotations

import numpy as np

from ..domain.spec import ShapeSpec, ShapeVector


def build_query(points: list[list[float]], spec: ShapeSpec) -> ShapeVector:
    if len(points) < 6:
        raise ValueError("线太短了，至少画 6 个点")

    pts = sorted(((float(p[0]), float(p[1])) for p in points if len(p) >= 2), key=lambda p: p[0])
    xs = np.asarray([p[0] for p in pts], dtype=np.float64)
    ys = np.asarray([p[1] for p in pts], dtype=np.float64)

    # 画布 y 向下 -> 翻成向上为涨
    ys = -ys

    # 同一 x 上可能有多点（手抖来回画），按 x 分组取均值，避免 np.interp 拿到乱序
    uniq, inverse = np.unique(xs, return_inverse=True)
    if len(uniq) < len(xs):
        sums = np.zeros(len(uniq))
        counts = np.zeros(len(uniq))
        np.add.at(sums, inverse, ys)
        np.add.at(counts, inverse, 1.0)
        ys = sums / np.maximum(counts, 1.0)
        xs = uniq

    if len(xs) < 2 or xs[-1] - xs[0] < 1e-6:
        raise ValueError("线太短或退化成一条竖线，无法识别形态")

    grid = np.linspace(xs[0], xs[-1], spec.points)
    curve = np.interp(grid, xs, ys)

    raw_amp = float(curve.max() - curve.min())
    curve = curve - curve.mean()
    std = float(curve.std())
    if std < 1e-8:
        raise ValueError("画的是一条直线，没有形态可言")

    vec = (curve / std).astype(np.float32)
    return ShapeVector(
        vec=vec,
        amplitude=raw_amp,
        meta={"source": spec.source, "span": spec.span, "points": spec.points},
    )
