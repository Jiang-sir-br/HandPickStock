# 手绘形态选股 · Hand-Drawn Pattern Stock Screener

[![Python](https://img.shields.io/badge/Python-3.11%2B-blue.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-See%20repo-lightgrey.svg)](#license)

**中文** · [English](#english)

在画布上画一条走势线，从全市场股票里找出历史上形态相似的票，并展示匹配之后实际发生了什么。支持日 K、月 K、分时、当日实时、自定义时间段五种匹配。

Draw a trend line on the canvas and find stocks whose historical price shape looks alike, then see what actually happened *after* each match. Supports five matching modes: daily K-line, monthly K-line, intraday, live intraday, and custom date ranges.

> ⚠️ 本项目是形态检索工具，不是预测工具，也不构成任何投资建议。
> ⚠️ This is a shape-retrieval tool, not a prediction tool, and is not investment advice.

---

<a name="中文"></a>

## 中文文档

### ✨ 功能

**画线匹配**
- 采样粒度：日 K / 月 K / 分时 / 当日四种粒度共用一套匹配引擎
- 跨度可调：滑块、加减按钮、直接输入三种方式，双向同步（日 K 10–250 交易日，月 K 6–120 月，分时 10–48 根）
- 支持限定时间段搜索；区间只收窄窗口起点，不截断序列（否则算不出「之后发生了什么」）
- 过滤条件：最小振幅、日均成交额、排除 ST

**一只股票可能有多处都像你画的线** — 列表中一只股票只占一行（取分最高那段），名字后标注「N 处」。点进去后页面底部列出该股全部相似形态段，点击即可切换。相邻滑窗的重叠部分会先合并，所以「N 处」是真正不同的几段，而不是同一段挪了几天。

**个股详情** — 点任一结果进入详情，默认落在这条结果对应的时间段（而非最近半年）：
- 图表只画匹配窗口 + 前后上下文（日 K 前后各 12 根、周 K 8、月 K 6、分时 10）
- 匹配区间用底色高亮，区间外的 K 线 / 均线 / 成交量统一淡化
- 「匹配区间 / 全览」可切换，全览看最近 160 根
- 蜡烛图（红涨绿跌）+ MA5/10/20/30 + 成交量，日 K / 周 K / 月 K / 分时四周期可切
- 分时是**走势图不是 K 线**：价格折线 + 均价线 + 渐变面积 + 昨收基准线，左轴价格、右轴涨跌幅，只画一个交易日，匹配区间精确到分钟
- 快照（开/收/高/低/成交额/涨跌幅）显示的是**区间结束时**的状态
- 地址栏带 `#stock=代码&start=…&end=…`，刷新或分享链接能回到同一段

K 线用原生 Canvas 绘制，未引入任何图表库——零构建环境下，任何 CDN 依赖都是隐患。

### 🚀 快速开始

依赖只有一个：**Python 3.11+** 和 **numpy**。

**Windows**：双击 `start.bat`（或 `start.bat 8010` 换端口）

**macOS / Linux / Git Bash**：
```bash
./start.sh        # 默认 8000 端口
./start.sh 8010   # 换端口
```

脚本会自动找 Python、检查依赖、检测端口，然后启动服务并打开浏览器。电脑上访问 `http://127.0.0.1:8000`，同一 Wi-Fi 下手机用脚本打印的局域网地址访问。

<details>
<summary>关于 Python 环境选择（Windows 常见坑）</summary>

一台机器上装多个 Python 很常见。脚本的挑选规则是**优先选已经装了 numpy 的那个**，而不是「先找到的那个」。两个 Windows 特有的坑已绕开：
- `WindowsApps\python.exe` 是 Microsoft Store 的应用执行别名，不是真解释器，脚本会排除它；
- 每个候选都会实际执行一次 `-c "import numpy"` 验证。

如果脚本挑错了，可手动指定：
```bat
set PY=C:\Users\你\AppData\Local\Programs\Python\Python313\python.exe
start.bat
```
若 `pip install` 连不上索引，可离线装 wheel：
```bash
pip install --no-index --no-deps .wheels/numpy-2.5.5-cp313-cp313-win_amd64.whl
```
</details>

**启动即用，不等数据**：服务先读本地缓存，4–5 秒就绪，缺的股票由后台线程分批补，补一只就能查一只。页面顶部显示装载进度。接口不可用时标「离线（仅用本地缓存）」而不是卡住或报错。

> `start.bat` 必须保持**纯 ASCII**：cmd 按 OEM 代码页（简中 GBK）解析批处理，UTF-8 中文字节会吞掉引号和换行。所有中文提示都在 `start.py` 里打印。

### 🔧 长期运行

| 方式 | 开机自启 | 崩溃自愈 | 管理员 | 适合 |
|---|---|---|---|---|
| `install_service.bat`（NSSM） | ✅ | ✅ | 需要 | **推荐**，真正的后台服务 |
| `run_forever.bat`（watchdog） | 手动放启动项 | ✅ | 不需要 | 没有 nssm.exe 时 |
| `start.bat` | ❌ | ❌ | 不需要 | 临时用 |

```bat
install_service.bat            rem 默认 8000，双击自动申请管理员并下载 nssm
set APP_TOKEN=your-secret
install_service.bat 8010       rem 换端口并开启口令
install_service.bat --check    rem 只体检，不改动系统
uninstall_service.bat          rem 卸载（不动 data 和 logs）
```

为长期运行做的加固：行情每天 15:35 自动更新；缓存原子写（临时文件 + `os.replace`）；日志落盘轮转 `logs/app.log`（10MB × 5）；并发上限 32（超出 503）；优雅退出（SIGINT/SIGTERM 先停后台线程）。

**监控**：看 `GET /api/v1/health`，重点四个数：`state` 是否 `ready`、`stocks` 有无下降、`refresh_state` 是否 `ok`、`last_refresh` 有无超过 24 小时没变。

**访问口令**：设环境变量 `APP_TOKEN` 后所有 API 要求 `X-Token` 头；用 `http://host:8000/?token=xxx` 打开一次前端会记住。不设则完全开放。

### 🧪 自测

```bash
python -m tools.selftest --top 200 --span 20
```
输出三个可判定指标：自匹配回收率、抖动鲁棒性（同一条线画两遍的 Top20 重合率）、单次匹配耗时。实测：回收率 100%、重合率 86.9%、300ms/170 只。

### 📁 目录结构

```
backend/
  runlog.py             日志落盘 + 轮转
  domain/spec.py        ShapeSpec / ShapeVector —— 全系统契约的根
  preprocess/
    resample.py         插值权重矩阵 + 批量重采样（矩阵乘法，非循环）
    normalize.py        ★ 唯一的归一化入口
    query.py            手绘点 -> 形状向量
  matcher/
    base.py             粗排欧氏 + 精排 DTW + 打分
    daily.py / monthly.py / minute.py / intraday.py   四种周期
  data/
    source.py           行情接口 + 本地缓存
    loader.py           解析 / 月K周K聚合 / 区间截取
    store.py            内存仓库
    providers/          多数据源 + 降级链 + 全局限流
  service.py            业务编排
  server.py             HTTP 服务（标准库，只需 numpy）
  jobs/sync.py          命令行同步任务
web/                    前端（原生 JS + Canvas，零构建）
tools/                  自测 / 补数据 / 进程守护 / 校验脚本
start.py / start.bat / start.sh   启动入口
install_service.bat / run_forever.bat / uninstall_service.bat
data/raw/               行情缓存
logs/                   运行日志（自动轮转）
android/                Android 独立版工程（见下）
```

### 💡 关键设计

- **统一形状向量**：所有周期最后都变成 32 个（分时 48 个）归一化浮点数。匹配引擎不知道数据从哪来，所以一套代码支持五种匹配。
- **归一化剥离什么、保留什么**：减均值剥掉绝对价位，除标准差剥掉波动幅度（振幅单独存下来做过滤），但**趋势方向不翻转**——先跌后涨 ≠ 先涨后跌。
- **不做全市场窗口矩阵预计算**：span 用户可选（10–250），预计算所有组合不现实。改成按股流式计算，每次只占一只股票内存（约 100KB），内存恒定。
- **分时只用 5 分钟粒度匹配**：1 分钟粒度下窗口矩阵要 3GB 内存，5 分钟粒度 614MB，而 48 个点描述日内形态已够用。
- **当日模式走 open-end DTW**：只让 query 的前缀参与匹配，并加时间进度约束 `|j/m − i/n| < 0.15`，解决「画全天 vs 今天只走了半小时」的长度不匹配。

### 🔌 HTTP 接口

```
POST /api/v1/pattern/match
{
  "points": [[x,y], ...],                       // 画布坐标，前端不加工
  "spec": { "source": "daily", "span": 20, "custom_range": null },
  "filters": { "min_amplitude": 0.03, "min_amount": 50000000 },
  "limit": 30
}

GET  /api/v1/health                            # 装载状态
GET  /api/v1/meta                              # 股票池、日期范围
GET  /api/v1/sources                           # 数据源状态
GET  /api/v1/update/status                     # 更新进度
POST /api/v1/update                            # 手动触发更新
GET  /api/v1/stock/688195?period=daily&start=2025-09-24&end=2025-10-29&pad=12
```

`source` 取值：`daily` / `monthly` / `minute` / `intraday`。`limit` 是**股票数**不是窗口数；一只股票多段相似时只占一行，其余挂在 `others`，重叠超过半个窗口的相邻段会被合并。

### 📊 数据源

默认全市场 **5386 只 A 股**（沪深主板 / 创业板 / 科创板 / 北交所，剔除 ST 与退市）。五个源组成降级链，按优先级逐个尝试：

| 源 | 复权 | 日 K 深度 | 分时 | 当日 | 列表 |
|---|---|---|---|---|---|
| 雪球 | 前复权 | 1300 根 | 300 根 | — | — |
| 腾讯 | 前复权 | 640 根 | 482 根 | ✅ | ✅ |
| 东方财富 | 前复权 | 1300 根 | 5 日 | ✅ | ✅ |
| 新浪 | 不复权 | 1023 根 | 1023 根（22 日） | — | ✅ |
| 同花顺 | 不复权 | 到 2001 年 | — | — | — |

三条必须知道的规则：
1. **一段历史序列只能来自同一个源**——不同源的复权算法不同，拼接会在接缝处出现断崖。缓存里记着 `source`，换源时整只重拉。
2. **不复权的源只能兜底**——新浪、同花顺排在最后，除权日有真实跳空。
3. **增量更新必须做除权检测**——重叠区间收盘价偏差 > 0.5% 的根数占比超 20% 即判定除权，整只全量重拉。

所有出网请求共用一个**全局令牌桶**（2.5 次/秒，手机 2.0）；源级故障冷却 15 分钟，单只失败只记数不冷却。默认**绕过系统代理**直连；海外走代理设 `APP_HTTP_PROXY=http://host:port`。

补齐全市场数据：
```bash
python -m tools.warmup --status       # 只看进度
python -m tools.warmup --limit 400    # 本次拉 400 只
python -m tools.warmup                # 一直拉到全量
```

### 📱 手机独立版（不依赖电脑）

Gradle 工程在 `android/standalone/`，Python 引擎、numpy、前端页面、行情种子数据全部打包进 APK，装上就能用，不需要电脑开着。

| 项 | 电脑版 | 手机独立版 |
|---|---|---|
| 引擎 | 本机 Python | 同代码，Chaquopy 打包 Python 3.11 |
| 股票池 | 全市场 5386 只 | 1937 只（种子库里带足够历史的） |
| 日 K / 周 K / 月 K 匹配 | 支持 | 支持 |
| 自定义时间段 | 支持 | 支持 |
| 分时 / 当日 | 支持 | 支持（联网按需拉，多源降级） |
| 数据更新 | 每天 15:35 自动 | 每天 15:35 自动 + 手动按钮，增量拉取 |

构建：
```bash
python android/prepare_python.py
cd android/standalone
JAVA_HOME=../dl/jdk-17.0.21.1+2 ../dl/gradle-8.9/bin/gradle assembleDebug
```
产物：`android/standalone/app/build/outputs/apk/debug/app-debug.apk`

### ⚠️ 已知限制

- 数据源是免费公开接口，无 SLA，字段可能变；商用需换持牌数据商并取得行情授权。
- 分钟 K 接口返回空，分时走 `trends2` 接口，只给 5 个交易日，所以分时历史深度是 5 天。
- 分时接口有限流，密集拉取 300+ 只后会断连，需等几分钟恢复。
- 分时形态不跨交易日；自定义时间段天然过拟合。
- 月 K 区分度偏低（一只股 10 年只有 120 根月 K），建议配合振幅做二次判断。
- **本工具不构成投资建议。**

### ⚡ 性能参考（200 只股票池，实测）

| 模式 | 候选窗口 | 后端耗时 |
|---|---|---|
| 日 K·20 日 | 510 | 0.31–0.42 s |
| 月 K·6 月 | 498 | 0.57 s |
| 分时·24 根 | 2532 | 0.8–1.2 s |
| 当日·240 分 | 80–170 | < 0.2 s |

评分口径：形态得分 = `100 × (1 − 距离 / 锚点)`，0 分完全不相似、100 分完全一致，是绝对量、跨查询可比（日 K 锚点 2.75、月 K 3.34、当日 2.5）。

---

<a name="english"></a>

## English Documentation

### ✨ Features

**Draw-to-match**
- Granularity: daily K-line / monthly K-line / intraday / live — all four share one matching engine
- Adjustable span via slider, +/- buttons, or direct input (daily 10–250 trading days, monthly 6–120 months, intraday 10–48 bars)
- Optional date-range search; the range only narrows the window's start, it never truncates the series (otherwise "what happened after" cannot be computed)
- Filters: minimum amplitude, minimum average turnover, exclude ST stocks

**One stock can match in several places** — each stock occupies a single row in the result list (its best-scoring segment), labeled "N spots". Open it and the bottom of the page lists every similar segment; click to jump. Overlapping adjacent windows are merged first, so "N spots" are genuinely distinct periods, not one segment shifted by a few days.

**Stock detail** — clicking a result opens the detail page focused on *that match's* period (not the latest six months):
- Chart renders the match window plus surrounding context (daily ±12 bars, weekly 8, monthly 6, intraday 10)
- The match range is highlighted; candles, moving averages and volume outside it are dimmed
- Toggle between "match range" and "full view" (last 160 bars)
- Candlestick chart (red up / green down) + MA5/10/20/30 + volume, switchable across daily / weekly / monthly / intraday
- Intraday is a **line chart, not candlesticks**: price line + average-price line + gradient area + previous-close baseline, price on the left axis and change % on the right, one trading day only, minute-precise highlighting
- Snapshot (open/close/high/low/turnover/change %) shows the state **at the end of the range**
- URL carries `#stock=CODE&start=…&end=…`, so refresh or share returns to the same segment

Candlesticks are drawn with native Canvas — no charting library, because in a zero-build setup any CDN dependency is a liability.

### 🚀 Quick Start

Only two dependencies: **Python 3.11+** and **numpy**.

**Windows**: double-click `start.bat` (or `start.bat 8010` for a different port)

**macOS / Linux / Git Bash**:
```bash
./start.sh        # port 8000 by default
./start.sh 8010   # custom port
```

The script finds Python, checks dependencies, detects the port, then starts the server and opens a browser. Open `http://127.0.0.1:8000` on the PC; on the same Wi-Fi, phones use the LAN address the script prints.

<details>
<summary>Python environment selection (common Windows pitfalls)</summary>

Multiple Pythons on one machine are common. The script **prefers the interpreter that already has numpy**, rather than "the first one found". Two Windows-specific traps are handled:
- `WindowsApps\python.exe` is a Microsoft Store execution alias, not a real interpreter — excluded by the script;
- every candidate is verified by actually running `-c "import numpy"`.

If the script picks wrong, specify manually:
```bat
set PY=C:\Users\you\AppData\Local\Programs\Python\Python313\python.exe
start.bat
```
If `pip install` cannot reach the index, install the wheel offline:
```bash
pip install --no-index --no-deps .wheels/numpy-2.5.5-cp313-cp313-win_amd64.whl
```
</details>

**Ready immediately, no waiting for data**: the server reads the local cache first (ready in 4–5 s), and missing stocks are backfilled in batches by background threads — each becomes queryable as soon as it is loaded. Loading progress is shown at the top of the page. When providers are unavailable it marks "offline (cache only)" instead of hanging or erroring.

> `start.bat` must stay **pure ASCII**: cmd parses batch files in the OEM codepage (GBK on zh-CN), and UTF-8 Chinese bytes swallow quotes and newlines. All Chinese messages are printed from `start.py`.

### 🔧 Long-Running Deployment

| Method | Start on boot | Auto-restart | Admin | Best for |
|---|---|---|---|---|
| `install_service.bat` (NSSM) | ✅ | ✅ | required | **Recommended**, a real background service |
| `run_forever.bat` (watchdog) | manual startup item | ✅ | not needed | when nssm.exe is unavailable |
| `start.bat` | ❌ | ❌ | not needed | temporary use |

```bat
install_service.bat            rem port 8000; auto-elevates and downloads nssm
set APP_TOKEN=your-secret
install_service.bat 8010       rem custom port + access token
install_service.bat --check    rem health check only, no system changes
uninstall_service.bat          rem uninstall (leaves data and logs intact)
```

Hardening for long runs: daily data refresh at 15:35; atomic cache writes (temp file + `os.replace`); rotating disk logs `logs/app.log` (10 MB × 5); concurrency cap 32 (503 beyond); graceful shutdown (SIGINT/SIGTERM stops background threads first).

**Monitoring**: check `GET /api/v1/health` — four numbers matter: `state` is `ready`, `stocks` is not dropping, `refresh_state` is `ok`, `last_refresh` is not older than 24 h.

**Access token**: setting `APP_TOKEN` makes all APIs require an `X-Token` header; open `http://host:8000/?token=xxx` once and the frontend remembers it. Without it, access is fully open.

### 🧪 Self-Test

```bash
python -m tools.selftest --top 200 --span 20
```
Reports three decidable metrics: self-match recall, jitter robustness (Top-20 overlap when drawing the same line twice), and per-match latency. Measured: 100% recall, 86.9% overlap, 300 ms / 170 stocks.

### 📁 Project Layout

```
backend/
  runlog.py             disk logging + rotation
  domain/spec.py        ShapeSpec / ShapeVector — the root contract
  preprocess/
    resample.py         interpolation weight matrix + batch resampling (matmul, not loops)
    normalize.py        ★ the single normalization entry point
    query.py            hand-drawn points -> shape vector
  matcher/
    base.py             coarse Euclidean + fine DTW + scoring
    daily.py / monthly.py / minute.py / intraday.py   four periods
  data/
    source.py           market API + local cache
    loader.py           parsing / monthly-weekly aggregation / range slicing
    store.py            in-memory repository
    providers/          multiple providers + fallback chain + global rate limit
  service.py            business orchestration
  server.py             HTTP server (stdlib, only numpy needed)
  jobs/sync.py          CLI sync task
web/                    frontend (vanilla JS + Canvas, zero build)
tools/                  self-test / backfill / watchdog / verification scripts
start.py / start.bat / start.sh   launch entry points
install_service.bat / run_forever.bat / uninstall_service.bat
data/raw/               market data cache
logs/                   runtime logs (auto-rotating)
android/                standalone Android project (below)
```

### 💡 Key Design Decisions

- **Unified shape vector**: every period becomes 32 (intraday 48) normalized floats. The matcher knows nothing about the data source, so one codebase serves five matching modes.
- **What normalization strips and keeps**: subtracting the mean removes absolute price level, dividing by std removes volatility (amplitude is stored separately for filtering), but **trend direction is never flipped** — down-then-up ≠ up-then-down.
- **No precomputed all-market window matrix**: span is user-selectable (10–250), so precomputing all combinations is impractical. Instead compute per stock in a stream, using ~100 KB per stock and constant memory.
- **Intraday uses 5-minute granularity only**: 1-minute windows need ~3 GB, 5-minute ~614 MB, and 48 points already describe an intraday shape well enough.
- **Live mode uses open-end DTW**: only the query prefix participates, with a time-progress constraint `|j/m − i/n| < 0.15`, solving the "drawn full day vs only 30 minutes elapsed today" length mismatch.

### 🔌 HTTP API

```
POST /api/v1/pattern/match
{
  "points": [[x,y], ...],                       // canvas coords, unprocessed by frontend
  "spec": { "source": "daily", "span": 20, "custom_range": null },
  "filters": { "min_amplitude": 0.03, "min_amount": 50000000 },
  "limit": 30
}

GET  /api/v1/health                            # loading state
GET  /api/v1/meta                              # stock universe, date range
GET  /api/v1/sources                           # provider status
GET  /api/v1/update/status                     # update progress
POST /api/v1/update                            # trigger update manually
GET  /api/v1/stock/688195?period=daily&start=2025-09-24&end=2025-10-29&pad=12
```

`source` is one of `daily` / `monthly` / `minute` / `intraday`. `limit` counts **stocks, not windows**; a stock with several similar segments still occupies one row, extras attached under `others`, and adjacent segments overlapping more than half a window are merged.

### 📊 Data Sources

Defaults to the full **5,386 A-shares** market (Shanghai / Shenzhen main boards, ChiNext, STAR Market, Beijing Stock Exchange; ST and delisted removed). Five providers form a fallback chain, tried in priority order:

| Provider | Adjustment | Daily depth | Intraday | Live | Universe |
|---|---|---|---|---|---|
| Xueqiu | forward-adjusted | 1300 bars | 300 bars | — | — |
| Tencent | forward-adjusted | 640 bars | 482 bars | ✅ | ✅ |
| EastMoney | forward-adjusted | 1300 bars | 5 days | ✅ | ✅ |
| Sina | **unadjusted** | 1023 bars | 1023 bars (22 d) | — | ✅ |
| THS | **unadjusted** | back to 2001 | — | — | — |

Three rules worth knowing:
1. **One historical series must come from a single provider** — adjustment algorithms differ, and mixing creates a cliff at the seam. The cache records `source`; switching providers re-fetches the whole stock.
2. **Unadjusted providers are fallback only** — Sina and THS rank last because ex-dividend days contain real gaps.
3. **Incremental updates must detect adjustment events** — if >20% of overlapping bars differ in close by >0.5%, treat it as an adjustment and re-fetch the whole stock.

All outbound requests share one **global token bucket** (2.5 req/s, 2.0 on mobile); provider-level failures cool down for 15 min, single-stock failures only increment a counter. System proxy is **bypassed by default**; set `APP_HTTP_PROXY=http://host:port` for overseas proxy use.

Backfill the whole market:
```bash
python -m tools.warmup --status       # progress only
python -m tools.warmup --limit 400    # fetch 400 this run
python -m tools.warmup                # run until complete
```

### 📱 Standalone Mobile App (PC not required)

The Gradle project is in `android/standalone/`; the Python engine, numpy, frontend and seed market data are all packaged into the APK — install and use it without a PC running.

| Item | Desktop | Standalone mobile |
|---|---|---|
| Engine | local Python | same code, Python 3.11 via Chaquopy |
| Universe | full 5,386 | 1,937 (those with enough seed history) |
| Daily / weekly / monthly matching | ✅ | ✅ |
| Custom date range | ✅ | ✅ |
| Intraday / live | ✅ | ✅ (fetched on demand, multi-provider fallback) |
| Data update | daily 15:35 auto | daily 15:35 auto + manual button, incremental |

Build:
```bash
python android/prepare_python.py
cd android/standalone
JAVA_HOME=../dl/jdk-17.0.21.1+2 ../dl/gradle-8.9/bin/gradle assembleDebug
```
Output: `android/standalone/app/build/outputs/apk/debug/app-debug.apk`

### ⚠️ Known Limitations

- Data comes from free public endpoints with no SLA; fields may change. Commercial use requires a licensed data vendor and market-data authorization.
- The minute K-line endpoint returns empty; intraday uses `trends2` which provides only 5 trading days, so intraday history depth is 5 days.
- The intraday endpoint is rate-limited; pulling 300+ stocks densely causes disconnection, recovering after a few minutes.
- Intraday shapes never cross trading days; custom date ranges are naturally prone to overfitting.
- Monthly K-line has low discriminative power (only 120 bars in 10 years); combine with amplitude for a second judgment.
- **This tool is not investment advice.**

### ⚡ Performance (200-stock universe, measured)

| Mode | Candidate windows | Backend time |
|---|---|---|
| Daily · 20 days | 510 | 0.31–0.42 s |
| Monthly · 6 months | 498 | 0.57 s |
| Intraday · 24 bars | 2532 | 0.8–1.2 s |
| Live · 240 min | 80–170 | < 0.2 s |

Score = `100 × (1 − distance / anchor)`; 0 means completely dissimilar, 100 means identical, an absolute value comparable across queries (anchors: daily 2.75, monthly 3.34, live 2.5).

---

## License

See the repository for license information. / 许可证信息见仓库。

> **Disclaimer / 免责声明**: This project is a technical tool for historical shape retrieval. It does not predict prices and does not constitute investment advice. Providing paid buy/sell recommendations requires the appropriate securities-investment consulting qualification in mainland China.
>
> 本项目是用于历史形态检索的技术工具，不预测价格，不构成投资建议。在中国境内对外收费提供买卖建议属于证券投资咨询业务，需要相应资格。
