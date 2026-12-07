"""全市场数据预热。支持断点续传，反复运行不会重复请求。

免费接口扛不住 5000+ 只的连续拉取（东财封 IP、腾讯回 501），所以设计成可以
分多次跑：每次拉几百只，间隔一段时间再跑下一批。已落盘的股票自动跳过。

用法：
    python -m tools.warmup              # 一直拉到全量
    python -m tools.warmup --limit 400  # 本次最多拉 400 只，跑完就停
    python -m tools.warmup --status     # 只看进度，不拉数据
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.data.source import RAW, fetch_many, fetch_universe  # noqa: E402
from backend.data.store import _load_skip  # noqa: E402


def survey() -> tuple[list[dict], list[dict], int]:
    """返回 (全部股票, 待拉股票, 已缓存数量)。"""
    universe = fetch_universe(0)
    skip = _load_skip()
    daily_dir = RAW / "daily"

    cached, missing = 0, []
    for u in universe:
        if (daily_dir / f"{u['code']}.json").exists():
            cached += 1
        elif u["code"] not in skip:
            missing.append(u)
    return universe, missing, cached


def main() -> int:
    ap = argparse.ArgumentParser(description="全市场日K预热")
    ap.add_argument("--limit", type=int, default=0, help="本次最多拉多少只，0 表示全部")
    ap.add_argument("--batch", type=int, default=300, help="每批数量")
    ap.add_argument("--pause", type=float, default=12.0, help="批间隔秒数")
    ap.add_argument("--workers", type=int, default=3, help="并发数")
    ap.add_argument("--status", action="store_true", help="只看进度")
    args = ap.parse_args()

    universe, missing, cached = survey()
    total = len(universe)
    skip = _load_skip()

    print(f"股票池    {total} 只")
    print(f"已缓存    {cached} 只")
    print(f"跳过名单  {len(skip)} 只（多次确认无数据的）")
    print(f"待拉取    {len(missing)} 只")
    if missing:
        print(f"完成度    {cached / total * 100:.1f}%")

    if args.status or not missing:
        return 0

    targets = missing[: args.limit] if args.limit > 0 else missing
    print(f"\n本次计划拉取 {len(targets)} 只（并发 {args.workers}，每批 {args.batch} 只，批间隔 {args.pause:.0f}s）")
    print("中途可以 Ctrl+C 中断，下次运行会接着拉\n")

    ok, failed = 0, 0
    t0 = time.time()

    for i in range(0, len(targets), args.batch):
        chunk = targets[i:i + args.batch]
        got = fetch_many(chunk, "daily", days=1300, workers=args.workers)
        ok += len(got)
        failed += len(chunk) - len(got)

        done = min(i + args.batch, len(targets))
        rate = ok / max(time.time() - t0, 1) * 60
        print(f"  进度 {done}/{len(targets)}  成功 {ok}  失败 {failed}  "
              f"速度 {rate:.0f} 只/分", flush=True)

        if i + args.batch < len(targets):
            time.sleep(args.pause)

    print(f"\n本次完成：成功 {ok}，失败 {failed}，耗时 {(time.time() - t0) / 60:.1f} 分钟")

    _, still_missing, _ = survey()
    if still_missing:
        print(f"还剩 {len(still_missing)} 只没拉。建议间隔几分钟后再跑一次：")
        print("    python -m tools.warmup --limit 300")
    else:
        print("全市场数据已就绪。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
