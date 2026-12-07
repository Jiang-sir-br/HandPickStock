"""重采样：把任意长度的价格序列压成固定点数。

用插值权重矩阵而不是逐条 np.interp，是因为要批量处理上百万个窗口。
一旦权重矩阵 W 构造好，重采样就退化成一次矩阵乘法：
    windows (M, span) @ W.T -> (M, points)
比 Python 循环快两个数量级，这是整套匹配能进 3 秒的前提。
"""
from __future__ import annotations

import functools

import numpy as np


@functools.lru_cache(maxsize=64)
def interp_weights(n_in: int, n_out: int) -> np.ndarray:
    """构造线性插值权重矩阵 W，形状 (n_out, n_in)。

    输入窗口 x（长度 n_in）重采样后为 W @ x，等价于在 n_in 个点上
    等距取 n_out 个插值点。端点保留，所以形态的头尾不会被削掉。
    """
    if n_in < 2:
        raise ValueError(f"窗口长度至少 2，当前 {n_in}")

    W = np.zeros((n_out, n_in), dtype=np.float32)
    xs = np.linspace(0.0, n_in - 1.0, n_out)
    left = np.clip(np.floor(xs).astype(int), 0, n_in - 2)
    frac = (xs - left).astype(np.float32)

    rows = np.arange(n_out)
    W[rows, left] = 1.0 - frac
    W[rows, left + 1] += frac
    return W


def resample_batch(windows: np.ndarray, points: int) -> np.ndarray:
    """批量重采样。

    windows: (M, span) 原始价格窗口
    return : (M, points) 重采样序列（未归一化）
    """
    if windows.ndim != 2:
        raise ValueError(f"需要二维窗口矩阵，当前 {windows.shape}")
    n_in = windows.shape[1]
    if n_in == points:
        return windows.astype(np.float32, copy=False)
    W = interp_weights(n_in, points)
    return windows @ W.T


def sliding_windows(series: np.ndarray, span: int) -> np.ndarray:
    """零拷贝滑窗，返回 (n-span+1, span) 视图。

    只取视图不复制，百万级窗口的内存开销可以忽略。
    """
    if len(series) < span:
        return np.empty((0, span), dtype=np.float32)
    return np.lib.stride_tricks.sliding_window_view(series, span)
