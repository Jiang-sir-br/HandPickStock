"""行情数据源。对外暴露与旧版一致的函数签名，内部改成多源路由。

历史包袱说明：旧版这些函数是「东财优先 + 腾讯兜底」的硬编码写法。
现在换成 providers/registry 里的链式降级，签名保持不变，
这样 store / service / jobs 全都不用改。

新增能力：
  - 每只股票的缓存带 source 标记，保证「一段序列只来自一个源」
  - 增量更新：只拉最近若干根再合并，省流量也降低被限流的概率
  - 除权检测：合并时发现历史被整体重算就整只重拉
"""
from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

from .providers import registry

# 电脑上直接用项目目录；手机（Chaquopy）里把 APP_DATA_DIR 指到 app 私有目录，
# 否则会往 APK 解压出来的代码区写缓存，那里可能只读。
ROOT = Path(os.getenv("APP_DATA_DIR") or Path(__file__).resolve().parents[2])
RAW = ROOT / "data" / "raw"
UNIVERSE_FILE = RAW / "universe.json"

# 增量更新时，重叠区间至少要有这么多根才敢判定「没除权」。
# 少于 5 根时随便一次停牌就会让校验失真，宁可全量重拉。
_OVERLAP_MIN = 5
# 重叠区间里收盘价偏差超这个比例，就认为基准变了
_DRIFT_TOL = 0.005
# 偏差根数占比超过这个值，判定为除权/换源，整只重拉
_DRIFT_RATIO = 0.2


class DataSourceError(RuntimeError):
    pass


def _safe_float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _read_cache(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _cached(path: Path, max_age_sec: int) -> dict | None:
    payload = _read_cache(path)
    if payload is None:
        return None
    try:
        if time.time() - path.stat().st_mtime > max_age_sec:
            return None
    except OSError:
        return None
    return payload


def _cached_any_age(path: Path) -> dict | None:
    """不看年龄，只读内容。接口挂掉时降级用。"""
    return _read_cache(path)


def _write_cache(path: Path, payload: dict) -> None:
    """原子写：先写临时文件，再 os.replace 覆盖。

    直接 write_text 时进程被杀或断电，会留下半个 JSON。下次启动这只股票解析失败
    被跳过，而文件看着是「存在」的，问题极难发现。同目录内 replace 是原子的，
    读到的要么是旧内容，要么是完整的新内容。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------- 股票池

def fetch_universe(top_n: int = 0, refresh: bool = False) -> list[dict]:
    """按成交额降序取股票池。top_n=0 表示全市场。"""
    target = top_n if top_n > 0 else 10 ** 9

    # 手机端只认本地种子股票池：一旦去联网拿全市场列表，那个 5385 只的
    # 清单会让后台同步去补几千只，免费接口几分钟就能把 IP 拉黑。
    if os.getenv("APP_OFFLINE") == "1":
        stale = _cached_any_age(UNIVERSE_FILE) or {}
        items = _fix_secids(stale.get("items") or [])
        if items:
            return items[:target] if top_n > 0 else items

    if not refresh:
        cached = _cached(UNIVERSE_FILE, 3600 * 6)
        if cached:
            items = _fix_secids(cached.get("items") or [])
            if items and (top_n == 0 or len(items) >= top_n):
                return items[:target] if top_n > 0 else items

    rows, source, reason = registry.fetch_universe()
    if rows:
        items = _fix_secids(rows)
        print(f"[universe] {source} 全市场 {len(items)} 只", flush=True)
        _write_cache(UNIVERSE_FILE, {
            "date": datetime.now().strftime("%Y-%m-%d"),
            "source": source,
            "total": len(items),
            "items": items,
        })
        return items[:target] if top_n > 0 else items

    # 全部源都失败，退回缓存
    stale_items = _fix_secids((_cached_any_age(UNIVERSE_FILE) or {}).get("items") or [])
    if stale_items:
        print(f"[warn] 股票池全部源不可用（{reason}），用缓存 {len(stale_items)} 只",
              flush=True)
        return stale_items[:top_n] if top_n > 0 else stale_items
    raise DataSourceError(f"股票池拉取失败：{reason}")


def _fix_secids(items: list[dict]) -> list[dict]:
    """把 secid 统一成东财的 `市场.代码` 格式。

    新浪源给的是 symbol 风格（sh600000），混进来之后东财一律返回空，
    表现是「这批股票都没有数据」。缓存里已有的旧名单也要过一遍。
    """
    from .providers.base import to_secid
    for it in items:
        right = to_secid(str(it.get("code") or ""))
        if right and it.get("secid") != right:
            it["secid"] = right
    return items


# ---------------------------------------------------------------- 日K

def _gap_estimate(last_date: str) -> int:
    """估算距今天隔了多少个交易日，用来决定增量要拉多少根。

    粗算就够：一年约 244 个交易日，按日历天数乘 0.68 折算，
    再留一倍余量。多拉几十根的成本远小于「拉少了导致中间缺一段」。
    """
    if not last_date:
        return 400
    try:
        last = datetime.strptime(last_date[:10], "%Y-%m-%d")
    except ValueError:
        return 400
    days = (datetime.now() - last).days
    if days <= 0:
        return 0
    return max(1, int(days * 0.7) + 1)


def _merge_klines(old: list[str], new: list[str]) -> tuple[list[str], str]:
    """把新拉的几根并进旧序列，返回 (合并结果, 动作)。

    动作取值：
      append    正常追加，历史没变
      rebuild   检测到除权（重叠区间价格对不上），必须整只重拉
      replace   没有旧数据，直接用新数据

    为什么必须做除权检测：前复权的定义是「以最新价为基准，把历史价格按复权因子
    重算」。一旦除权，**所有历史价格都会变**，不只是新增那几根。
    如果只把新几根拼到旧尾巴上，就会出现「历史还是除权前的老价格，最后几根是
    除权后的新价格」——曲线中间一个断崖，32 点重采样后形态完全不是真实形态。
    这个错误在界面上看不出来，只会让选股结果莫名其妙。
    """
    if not old:
        return new, "replace"
    if not new:
        return old, "append"

    old_map = {r.split(",")[0]: r for r in old}
    new_map = {r.split(",")[0]: r for r in new}

    overlap = sorted(set(old_map) & set(new_map))
    if overlap:
        # 重叠不足 _OVERLAP_MIN 根时不能直接跳过——增量拉取经常只重叠最后一两根
        # （本地落后 60 个交易日、只拉了 63 根，重叠区就这么点），而这恰恰是
        # 最需要检测除权的时候：除权后整条历史都变了，只拼尾巴就是断崖。
        # 所以少量重叠时改成「只看最后一根」，门槛提到 1% 抵消单点噪声。
        if len(overlap) >= _OVERLAP_MIN:
            drifted = 0
            for d in overlap:
                try:
                    c_old = float(old_map[d].split(",")[2])
                    c_new = float(new_map[d].split(",")[2])
                except (IndexError, ValueError):
                    continue
                # 用相对偏差，绝对偏差会让低价股永远判定为「一致」
                base = max(abs(c_old), 1e-6)
                if abs(c_new - c_old) / base > _DRIFT_TOL:
                    drifted += 1
            if drifted / len(overlap) > _DRIFT_RATIO:
                return new, "rebuild"
        else:
            d = overlap[-1]
            try:
                c_old = float(old_map[d].split(",")[2])
                c_new = float(new_map[d].split(",")[2])
                base = max(abs(c_old), 1e-6)
                if abs(c_new - c_old) / base > 0.01:
                    return new, "rebuild"
            except (IndexError, ValueError):
                pass

    merged = dict(old_map)
    merged.update(new_map)           # 新数据覆盖旧的同一天
    out = [merged[k] for k in sorted(merged)]
    return out, "append"


def fetch_daily(code: str, secid: str, days: int = 1300,
                refresh: bool = False, *, incremental: bool = False) -> list[str]:
    """日K。多源自动降级；支持增量更新。

    incremental=True 时只拉最近一段再合并，适合每日盘后更新——
    1300 根和 40 根的流量差 30 倍，被限流概率也差很多。
    """
    path = RAW / "daily" / f"{code}.json"
    cached = _cached_any_age(path) if incremental else _cached(path, 3600 * 8)

    if cached and not refresh and not incremental:
        return cached.get("klines") or []

    old_rows: list[str] = (cached or {}).get("klines") or []
    old_source: str = (cached or {}).get("source") or ""
    last_date = old_rows[-1].split(",")[0] if old_rows else ""

    # 旧缓存没有 source 字段（升级前的老数据），无法判断它和当前源是不是同一口径。
    # 这种情况下别走「先增量合并、发现价格漂移、再整只重拉」——
    # 那等于每只票都请求两遍，643 只就是多打 643 次接口，纯属自己把自己限流。
    # 直接全量拉一次，一步换到统一口径。
    if incremental and old_rows and not old_source:
        incremental = False

    if incremental and old_rows:
        # 只拉够覆盖缺口 + 重叠校验的量
        want = min(max(_gap_estimate(last_date) + 30, 40), days)
        prefer = old_source or None
    else:
        want = days
        prefer = old_source or None

    rows, source, reason = registry.fetch_daily(code, secid, want, prefer=prefer)

    if not rows:
        if old_rows:
            # 所有源都拿不到，用旧数据顶着。日K 是历史数据，昨天的今天照样能用。
            return old_rows
        return []

    if not old_rows:
        _write_cache(path, {"code": code, "source": source, "klines": rows})
        return rows

    # 换源时不能增量合并：不同源的前复权算法不同，拼起来必然断崖。
    # 这一步是整份代码里保证「序列同源」的关键闸门。
    if source and old_source and source != old_source and incremental:
        full, fsource, _ = registry.fetch_daily(code, secid, days, prefer=source)
        if full:
            _write_cache(path, {"code": code, "source": fsource,
                                "klines": full, "updated": _now()})
            return full
        # 全量也拿不到，退回增量结果（不同源，但比没有强），并改写 source
        _write_cache(path, {"code": code, "source": source,
                            "klines": rows, "updated": _now()})
        return rows

    merged, action = _merge_klines(old_rows, rows)

    if action == "rebuild":
        # 检测到除权：整只全量重拉，用同一口径重建整条序列
        full, fsource, _ = registry.fetch_daily(code, secid, days, prefer=source or None)
        if full and len(full) >= len(merged) * 0.9:
            _write_cache(path, {"code": code, "source": fsource,
                                "klines": full, "updated": _now()})
            return full
        # 全量拉不到时，至少把检测到的除权结果写进去（新口径覆盖旧历史）
        _write_cache(path, {"code": code, "source": source,
                            "klines": merged, "updated": _now(),
                            "note": "drift-full-miss"})
        return merged

    _write_cache(path, {"code": code, "source": source or old_source,
                        "klines": merged, "updated": _now()})
    return merged


# ---------------------------------------------------------------- 分时

def fetch_minute_raw(code: str, secid: str, days: int = 5,
                     refresh: bool = False) -> list[str]:
    """分时原始数据，按需缓存。"""
    path = RAW / "minute1" / f"{code}.json"
    if not refresh:
        cached = _cached(path, 1800)
        if cached:
            return cached.get("klines") or []

    cached = _cached_any_age(path) or {}
    prefer = cached.get("source") or None

    rows, source, reason = registry.fetch_minute(code, secid, days, prefer=prefer)
    if rows:
        _write_cache(path, {"code": code, "source": source,
                            "klines": rows, "updated": _now()})
        return rows

    # 拿不到新的就用旧的，哪怕过期。分时是历史数据，昨天今天都能看，
    # 总比页面直接报「数据不可用」强。
    return cached.get("klines") or []


def fetch_minute(code: str, secid: str, interval: int = 5, days: int = 5,
                 refresh: bool = False) -> list[str]:
    """分时历史：原始 1 分钟聚合成目标粒度。"""
    rows = fetch_minute_raw(code, secid, days=days, refresh=refresh)
    return aggregate_bars(rows, interval)


def fetch_intraday(code: str, secid: str, refresh: bool = True) -> list[str]:
    """当日 1 分钟线。缓存 60 秒——盘中它一直在变，盘后就是当天定稿。"""
    path = RAW / "intraday" / f"{code}.json"
    if not refresh:
        cached = _cached(path, 60)
        if cached:
            return cached.get("klines") or []

    rows, source, reason = registry.fetch_intraday(code, secid)
    if rows:
        today = rows[-1].split(",")[0][:10]
        rows = [r for r in rows if r.split(",")[0][:10] == today]
        _write_cache(path, {"code": code, "source": source, "klines": rows})
        return rows

    stale = _cached_any_age(path) or {}
    return stale.get("klines") or []


def aggregate_bars(rows: list[str], n: int) -> list[str]:
    """1 分钟 bar 按 n 根合并。按日期分组，绝不跨天拼接——
    隔夜缺口拼出来的「形态」没有交易意义。
    """
    if n <= 1:
        return rows

    by_day: dict[str, list[str]] = {}
    for r in rows:
        by_day.setdefault(r.split(",")[0][:10], []).append(r)

    out: list[str] = []
    for day_rows in by_day.values():
        groups = [day_rows[i:i + n] for i in range(0, len(day_rows), n)]
        # 尾部不足一组的并进前一组，而不是丢掉。丢掉会把 15:00 的收盘价
        # 一起扔了，分时图最后一根就停在 14:59，收盘价怎么都对不上。
        if len(groups) > 1 and len(groups[-1]) < n:
            groups[-2].extend(groups.pop())

        for chunk in groups:
            first = chunk[0].split(",")
            last = chunk[-1].split(",")
            hi = max(float(c.split(",")[3]) for c in chunk)
            lo = min(float(c.split(",")[4]) for c in chunk)
            vol = sum(float(c.split(",")[5]) for c in chunk)
            amt = sum(float(c.split(",")[6]) for c in chunk)
            # 均价是累计值，取这一组最后一根的；丢了它分时图就画不出均价线
            avg = last[7] if len(last) > 7 and last[7] else ""
            # 分时接口的开盘列恒为 0，用这一组第一个价格顶上，免得下游拿到 0
            open_px = first[2] if float(first[1]) == 0 else first[1]
            out.append(f"{last[0]},{open_px},{last[2]},{hi},{lo},{vol:.0f},{amt:.2f},{avg}")
    return out


# ---------------------------------------------------------------- 当日单根合并

def apply_today_bar(code: str, new_row: str, prev_close: float = 0.0
                    ) -> tuple[list[str] | None, str]:
    """把批量快照拿到的一根当日 K 线并进本地缓存。

    返回 (合并结果, 动作)。动作是 "rebuild" 时表示检测到除权，调用方应当
    退回逐只全量重拉。

    除权检测在这里换了办法：常规增量靠「重叠区间的收盘价比对」，但补当日这一根
    时新日期比本地最后一根还大，根本没有重叠区间，那套办法用不上。
    所以改用快照给的「昨收」去比本地最后一根的收盘价：
      - 没除权：本地最后一根（前一交易日）的前复权价 == 昨收
      - 除权了：本地还留着除权前的旧价格，而交易所给的昨收已经是除权后的价
                （10 送 10 的话正好差一倍），两者对不上
    这个比对只在「本地最后日期确实就是前一交易日」时有意义，所以调用方
    必须先确认日期相邻，否则落后好几天时会把正常情况误判成除权。
    """
    path = RAW / "daily" / f"{code}.json"
    cached = _cached_any_age(path)
    if not cached:
        return None, "missing"

    old = cached.get("klines") or []
    if not old:
        return None, "missing"

    new_day = new_row.split(",")[0][:10]
    last_day = old[-1].split(",")[0][:10]

    # 已经有这一天了就直接覆盖（快照可能比上次更新更晚，比如盘中转盘后）
    if new_day == last_day:
        merged, action = _merge_klines(old, [new_row])
        _write_cache(path, {**cached, "klines": merged, "updated": _now()})
        return merged, action

    if new_day < last_day:
        # 快照比本地还旧，说明不是交易日或者数据异常，不动它
        return old, "skip"

    # 正常情况：新的一天，追加。先做除权校验。
    if prev_close > 0:
        try:
            last_close = float(old[-1].split(",")[2])
            if abs(prev_close - last_close) / max(abs(last_close), 1e-6) > 0.005:
                return None, "rebuild"
        except (IndexError, ValueError):
            pass

    merged = old + [new_row]
    _write_cache(path, {**cached, "klines": merged, "updated": _now()})
    return merged, "append"


def is_adjacent(last_day: str, new_day: str) -> bool:
    """判断本地最后一根是不是真的「新行日期的前一交易日」。

    用日历天数放宽到 4 天：跨周末时周五到周一差 3 天，长假更久。
    放宽的代价是偶尔把「落后两三天」误当成相邻，那会让除权检测多看一次，
    但比对结果不一致时只是多拉一次全量，不会写错数据，所以可以接受。
    """
    try:
        a = datetime.strptime(last_day[:10], "%Y-%m-%d")
        b = datetime.strptime(new_day[:10], "%Y-%m-%d")
    except ValueError:
        return False
    return 0 < (b - a).days <= 4


# ---------------------------------------------------------------- 批量

def fetch_today_batch(codes: list[str]) -> tuple[dict, str, str]:
    """批量取当日 K 线。只有腾讯有批量接口，没有降级路径——

    别的源要么只能逐只拉，要么没有当日快照。取不到就返回空，
    调用方退回逐只拉，功能不受影响，只是慢一些。
    """
    return registry.fetch_today_batch(codes)


def fetch_many(codes: list[dict], kind: str, workers: int = 8,
               **kwargs) -> dict[str, list]:
    """并发批量拉取。单只失败不影响整体——返回结果里缺哪只就少哪只。

    workers 默认压到 4 以下是刻意的：免费接口对「同一 IP 的并发连接数」也有限制，
    并发开太大时表现不是变快，而是成片 RemoteDisconnected，最后反而更慢。
    """
    out: dict[str, list] = {}

    def work(item: dict):
        code = item.get("code") or ""
        secid = item.get("secid") or ""
        try:
            if kind == "daily":
                return code, fetch_daily(code, secid, **kwargs)
            if kind == "intraday":
                return code, fetch_intraday(code, secid)
            if kind == "minute_raw":
                return code, fetch_minute_raw(code, secid, **kwargs)
            return code, fetch_minute(code, secid, **kwargs)
        except Exception:
            # 单只异常不能拖垮整批。上层按「返回里没有这只」判定失败。
            return code, []

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for code, klines in pool.map(work, codes):
            if klines:
                out[code] = klines
    return out


# ---------------------------------------------------------------- 诊断

def probe(timeout: int = 4) -> bool:
    """快速探测还有没有源可用。启动装载前问一句，避免对着几千只逐个超时。"""
    ok, _name = registry.probe()
    return ok


def last_closed_session(now: datetime, hour: int = 15, minute: int = 35) -> date:
    """最近一个「已经收盘」的交易日。

    用途：判断数据是否已经是最新，避免周末或盘前把一次无意义的更新当成必要更新，
    也避免周一把「数据是上周五的」误报成「落后三天」。

    规则：
      - 工作日且已过收盘时刻 -> 就是今天
      - 工作日但还没到收盘时刻 -> 退回上一个工作日
      - 周末 -> 退回上周五
    不考虑法定节假日（免费接口拿不到可靠的交易日历），代价只是节假日多跑一次
    空更新，比误判成「数据缺失」要轻。
    """
    today = now.date()
    if today.weekday() < 5 and (now.hour, now.minute) >= (hour, minute):
        return today
    d = today
    for _ in range(7):
        d -= timedelta(days=1)
        if d.weekday() < 5:
            return d
    return today


def data_status() -> dict:
    """数据新鲜度：最新一根 K 线是哪天，是否落后于最近已收盘交易日。

    前端据此决定要不要弹「该更新了」的提示条。
    stale 的判定刻意不用「日历天数」估算：周一早上数据是上周五的，
    日历上差 3 天，但那是完全正确的状态，不该提示；
    而周四收盘后数据还停在周二，日历上只差 2 天，却真的该更新了。
    所以直接和「最近已收盘交易日」比大小。
    """
    daily_dir = RAW / "daily"
    latest = ""
    if daily_dir.is_dir():
        # 抽 40 只采样，比全量遍历上千个文件快得多，结论一样
        names = [n for n in os.listdir(daily_dir) if n.endswith(".json")][:40]
        for n in names:
            payload = _read_cache(daily_dir / n)
            if not payload:
                continue
            rows = payload.get("klines") or []
            if rows:
                d = rows[-1].split(",")[0][:10]
                if d > latest:
                    latest = d

    target = last_closed_session(datetime.now()).strftime("%Y-%m-%d")
    return {
        "last_date": latest,
        "target_date": target,
        "lag_days": _gap_estimate(latest),
        "stale": bool(latest) and latest < target,
    }


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")
