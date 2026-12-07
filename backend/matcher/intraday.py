"""当日分时匹配：整个系统里唯一需要新算法的场景。

用户画的是一条完整走势，但今天 10:30 只走了 60 分钟，长度对不上。
标准 DTW 会把"全天 V 型"硬塞进"半小时"，结果毫无意义。
所以走 open-end DTW：只让 query 的前缀参与匹配，并加时间进度带约束。
"""
from __future__ import annotations

import math

import numpy as np

from ..domain.spec import ShapeSpec, ShapeVector
from ..preprocess.normalize import zscore_rows
from ..preprocess.resample import resample_batch
from .base import BaseMatcher, Match, open_end_dtw

# A 股一天 4 小时，扣掉集合竞价，连续竞价 240 分钟
TRADING_MINUTES = 240


class IntradayMatcher(BaseMatcher):
    source = "intraday"
    # 当日走 open-end DTW，距离量纲和日K 不同，单独一个锚点。
    # 这个值待有盘中数据后实测标定，先用保守估计。
    d_anchor = 2.5

    def match(self, query: ShapeVector, spec: ShapeSpec,
              filters: dict, limit: int = 20) -> tuple[list[Match], dict]:
        spec.validate()
        q = query.vec
        series_map = self.store.intraday_series()
        if not series_map:
            return [], {"note": "当日分时数据未加载，请先执行同步任务"}

        min_amount = float(filters.get("min_amount", 0.0))
        results: list[Match] = []

        for code, ks in series_map.items():
            n = len(ks)
            # 开盘头 15 分钟数据太薄，任何分数都是噪声
            if n < 15:
                continue
            if min_amount > 0:
                amt = float(ks.amount.mean()) if len(ks.amount) else 0.0
                if amt > 0 and amt < min_amount:
                    continue

            # progress 用"已走分钟数 / 用户画的跨度"，而不是固定除 240：
            # 用户画的是半天形态，就该按半天算进度
            progress = min(n / max(spec.span, 1), 1.0)
            s_norm = zscore_rows(ks.close[None, :])[0]
            d = open_end_dtw(q, s_norm, progress)
            if not math.isfinite(d):
                continue

            shown = zscore_rows(resample_batch(ks.close[None, :], spec.points))[0]
            results.append(Match(
                code=code, name=self.store.name_of(code),
                score=100.0 * max(0.0, 1.0 - d / self.d_anchor),
                distance=float(d),
                start_date=ks.dates[0],
                end_date=ks.dates[-1],
                curve=shown.tolist(),
                amplitude=float(ks.close.max() / max(ks.close.min(), 1e-6) - 1.0),
                forward_return={},          # 当天还没走完，不存在"之后的表现"
                extra={
                    "bars": n,
                    "progress": round(progress, 3),
                    "last_price": round(float(ks.close[-1]), 2),
                    "curve_dates": ks.dates[:: max(1, n // spec.points)][:spec.points],
                },
            ))

        results.sort(key=lambda m: m.score, reverse=True)
        summary = {
            "scanned": len(series_map),
            "candidates": len(results),
            "form_stats": {"n": 0, "note": "当日形态不做历史统计"},
        }
        return results[:limit], summary
