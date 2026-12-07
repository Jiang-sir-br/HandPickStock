"""验证多源适配层：每个源单独能通、降级链路能走、格式统一。"""
import sys

sys.path.insert(0, r"D:\gggg")

from backend.data.providers import registry
from backend.data.loader import parse_klines

CODE = "600519"

print("=" * 66)
print("一、单源连通性（日K）")
for p in registry.providers():
    if not p.supports("daily"):
        continue
    try:
        rows = p.daily(CODE, "1.600519", 300)
        ks = parse_klines(rows)
        print(f"  [OK]   {p.name:10s} {p.adjust:4s} {len(rows):5d} 根 "
              f"{ks.dates[0]} ~ {ks.dates[-1]}  末收={ks.close[-1]:.2f}")
    except Exception as exc:
        print(f"  [FAIL] {p.name:10s} {type(exc).__name__}: {str(exc)[:90]}")

print()
print("=" * 66)
print("二、单源连通性（分时历史 / 当日分时）")
for kind, label in (("minute", "分时历史"), ("intraday", "当日分时")):
    print(f"  -- {label}")
    for p in registry.providers():
        if not p.supports(kind):
            continue
        try:
            rows = getattr(p, kind)(CODE, "1.600519", 5) if kind == "minute" \
                else getattr(p, kind)(CODE, "1.600519")
            ks = parse_klines(rows)
            days = len({d[:10] for d in ks.dates})
            print(f"     [OK]   {p.name:10s} {len(rows):5d} 根 / {days} 个交易日 "
                  f"{ks.dates[0]} ~ {ks.dates[-1]}")
        except Exception as exc:
            print(f"     [FAIL] {p.name:10s} {type(exc).__name__}: {str(exc)[:80]}")

print()
print("=" * 66)
print("三、股票池")
for p in registry.providers():
    if not p.supports("universe"):
        continue
    try:
        items = p.universe()
        print(f"  [OK]   {p.name:10s} {len(items)} 只  首位={items[0]['code']} {items[0]['name']}")
    except Exception as exc:
        print(f"  [FAIL] {p.name:10s} {type(exc).__name__}: {str(exc)[:80]}")

print()
print("=" * 66)
print("四、路由状态")
st = registry.status()
for s in st["providers"]:
    flag = "可用" if s["available"] else f"冷却{s['cooldown']}s"
    rate = f"{s['rate']}%" if s["rate"] is not None else "-"
    print(f"  {s['priority']:3d} {s['name']:10s} {s['adjust']:4s} {flag:10s} "
          f"成功率{rate:5s} ok={s['ok']} fail={s['fail']}")
    if s["last_error"]:
        print(f"        上次错误: {s['last_error'][:110]}")
print(f"  最近成功源: {st['last_ok']}")
