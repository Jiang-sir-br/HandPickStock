"""命令行同步任务：把行情预热到本地缓存。

盘后跑一次，第二天查询就不用等网络：
    python -m backend.jobs.sync daily --top 300
    python -m backend.jobs.sync minute
    python -m backend.jobs.sync intraday

不出网也能跑：全部命中缓存时，这个脚本几乎是瞬时的。
"""
from __future__ import annotations

import argparse
import time

from ..data.source import DataSourceError, fetch_many, fetch_universe
from ..data.store import Store


def sync_daily(top: int, years_days: int = 1300) -> None:
    print(f"[sync] 拉取股票池 top {top} …", flush=True)
    universe = fetch_universe(top)
    print(f"[sync] 股票池 {len(universe)} 只，开始拉日K（并发 8）", flush=True)

    t0 = time.time()
    got = fetch_many(universe, "daily", days=years_days)
    print(f"[sync] 日K 完成：{len(got)}/{len(universe)} 只，耗时 {time.time() - t0:.1f}s", flush=True)

    if len(got) < len(universe) * 0.8:
        print("[sync] 警告：超过 20% 的股票拉取失败，检查网络或接口字段", flush=True)


def sync_minute(top: int, interval: int = 5, days: int = 20) -> None:
    universe = fetch_universe(top)
    print(f"[sync] 拉取 5 分钟线（近 {days} 日），{len(universe)} 只 …", flush=True)
    t0 = time.time()
    got = fetch_many(universe, "minute", interval=interval, days=days)
    print(f"[sync] 分钟线完成：{len(got)}/{len(universe)} 只，耗时 {time.time() - t0:.1f}s", flush=True)


def sync_intraday(top: int) -> None:
    universe = fetch_universe(top)
    print(f"[sync] 拉取当日分时，{len(universe)} 只 …", flush=True)
    t0 = time.time()
    got = fetch_many(universe, "intraday")
    print(f"[sync] 当日分时完成：{len(got)}/{len(universe)} 只，耗时 {time.time() - t0:.1f}s", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="行情缓存同步")
    parser.add_argument("kind", choices=["daily", "minute", "intraday", "all"])
    parser.add_argument("--top", type=int, default=200, help="股票池大小")
    parser.add_argument("--days", type=int, default=1300, help="日K 回看天数")
    args = parser.parse_args()

    try:
        if args.kind in ("daily", "all"):
            sync_daily(args.top, args.days)
        if args.kind in ("minute", "all"):
            sync_minute(args.top)
        if args.kind in ("intraday", "all"):
            sync_intraday(args.top)
    except DataSourceError as exc:
        print(f"[sync] 失败：{exc}", flush=True)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
