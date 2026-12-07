/* 服务端设了 APP_TOKEN 时，用 ?token=xxx 打开一次，之后所有 API 请求自动带上。
   没设口令就完全透明，本地自用不受任何影响。 */
const APP_TOKEN = (() => {
  try {
    const q = new URLSearchParams(location.search).get("token");
    if (q) {
      sessionStorage.setItem("appToken", q);
      return q;
    }
    return sessionStorage.getItem("appToken") || "";
  } catch {
    return "";
  }
})();

if (APP_TOKEN) {
  const rawFetch = window.fetch.bind(window);
  window.fetch = (input, init = {}) => {
    const url = typeof input === "string" ? input : (input && input.url) || "";
    if (url.includes("/api/")) {
      const headers = new Headers(init.headers || {});
      headers.set("X-Token", APP_TOKEN);
      return rawFetch(input, { ...init, headers });
    }
    return rawFetch(input, init);
  };
}

const SPAN_CONF = {
  daily:    { min: 10, max: 250, def: 20, unit: "个交易日" },
  monthly:  { min: 6,  max: 120, def: 12, unit: "个月" },
  minute:   { min: 10, max: 48, def: 24, unit: "根 5 分钟K（一天 48 根）" },
  intraday: { min: 10, max: 240, def: 240, unit: "分钟（当天）" },
};

const state = {
  source: "daily",
  span: 20,
  custom: false,
  points: [],
  drawing: false,
  lastQuery: null,
};

const $ = (id) => document.getElementById(id);
const pad = $("pad");
const ctx = pad.getContext("2d");

/* ---------------------------------------------------------------- 画布 */

let padW = 0, padH = 0, dpr = 1;

function fitCanvas() {
  dpr = window.devicePixelRatio || 1;
  padW = pad.clientWidth;
  padH = pad.clientHeight;
  pad.width = Math.round(padW * dpr);
  pad.height = Math.round(padH * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  drawPad();
}

function drawPad() {
  ctx.clearRect(0, 0, padW, padH);

  // 网格：4 横 6 竖，够定位就行，不要喧宾夺主
  ctx.strokeStyle = "#eeede8";
  ctx.lineWidth = 1;
  for (let i = 1; i < 4; i++) {
    const y = (padH / 4) * i;
    ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(padW, y); ctx.stroke();
  }
  for (let i = 1; i < 6; i++) {
    const x = (padW / 6) * i;
    ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, padH); ctx.stroke();
  }

  // 中线：画线时判断"涨还是跌"的基准
  ctx.setLineDash([4, 4]);
  ctx.strokeStyle = "#dcdbd4";
  ctx.beginPath(); ctx.moveTo(0, padH / 2); ctx.lineTo(padW, padH / 2); ctx.stroke();
  ctx.setLineDash([]);

  if (state.points.length < 2) return;

  ctx.beginPath();
  ctx.moveTo(state.points[0].x, state.points[0].y);
  for (const p of state.points) ctx.lineTo(p.x, p.y);
  ctx.strokeStyle = "#185fa5";
  ctx.lineWidth = 2;
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  ctx.stroke();

  // 头部光点，让"画到哪了"有反馈
  const last = state.points[state.points.length - 1];
  ctx.beginPath();
  ctx.arc(last.x, last.y, 3.5, 0, Math.PI * 2);
  ctx.fillStyle = "#185fa5";
  ctx.fill();
}

function pos(e) {
  const r = pad.getBoundingClientRect();
  return { x: e.clientX - r.left, y: e.clientY - r.top };
}

pad.addEventListener("pointerdown", (e) => {
  pad.setPointerCapture(e.pointerId);
  state.drawing = true;
  state.points = [pos(e)];
  $("padHint").classList.add("hide");
  drawPad();
});

pad.addEventListener("pointermove", (e) => {
  if (!state.drawing) return;
  const p = pos(e);
  const prev = state.points[state.points.length - 1];
  // 距离过近的点不记，减少分辨率噪声，也让请求体小一点
  if (Math.hypot(p.x - prev.x, p.y - prev.y) < 2) return;
  state.points.push(p);
  drawPad();
});

function endStroke() {
  if (!state.drawing) return;
  state.drawing = false;
  const enough = state.points.length >= 6;
  $("btnMatch").disabled = !enough || !ready;
  if (!enough) {
    $("padHint").classList.remove("hide");
    $("padHint").textContent = "线太短了，再画长一点";
  }
}

pad.addEventListener("pointerup", endStroke);
pad.addEventListener("pointercancel", endStroke);
pad.addEventListener("pointerleave", (e) => { if (state.drawing) endStroke(); });

/* ---------------------------------------------------------------- 控件 */

function currentConf() { return SPAN_CONF[state.source]; }

function clampSpan(v) {
  const c = currentConf();
  const n = Math.round(Number(v));
  if (!Number.isFinite(n)) return c.def;
  return Math.min(Math.max(n, c.min), c.max);
}

/** 滑块、输入框、加减按钮三者共用的唯一写入口，避免互相触发死循环。 */
function setSpan(value, from) {
  const c = currentConf();
  const val = clampSpan(value);
  state.span = val;

  if (from !== "range") $("spanRange").value = val;
  if (from !== "input") $("spanInput").value = val;
  $("spanUnit").textContent = c.unit;
}

function resetSpan() {
  const c = currentConf();
  $("spanRange").min = c.min;
  $("spanRange").max = c.max;
  $("spanInput").min = c.min;
  $("spanInput").max = c.max;
  setSpan(c.def, "both");
  $("rangeMin").textContent = c.min;
  $("rangeMax").textContent = c.max;
}

$("sourceSeg").addEventListener("click", (e) => {
  const btn = e.target.closest(".seg");
  if (!btn) return;
  document.querySelectorAll(".seg").forEach((b) => b.classList.remove("active"));
  btn.classList.add("active");
  state.source = btn.dataset.source;

  const intraday = state.source === "intraday";
  $("spanRange").disabled = intraday;
  resetSpan();
  if (intraday) {
    setSpan(240, "both");
    $("spanUnit").textContent = "分钟（当天全程）";
  }
});

$("spanRange").addEventListener("input", (e) => setSpan(e.target.value, "range"));

$("spanInput").addEventListener("input", (e) => {
  // 输入中间态（比如刚删成空、或者打出 3 位数的前缀）不强行纠正，
  // 否则用户打 "120" 的第一个字符就会被弹成 10，根本没法输入
  const v = Number(e.target.value);
  if (Number.isFinite(v) && v > 0) setSpan(v, "input");
});

$("spanInput").addEventListener("blur", (e) => {
  setSpan(e.target.value, "both");     // 失焦时才把越界/非法值纠回来
});

document.querySelectorAll(".step").forEach((btn) => {
  btn.addEventListener("click", () => {
    setSpan(state.span + Number(btn.dataset.step), "both");
  });
});

$("customToggle").addEventListener("change", (e) => {
  state.custom = e.target.checked;
  $("dateRange").hidden = !state.custom;
  if (state.custom && !$("rangeStart").value) {
    // 用本地日期而不是 toISOString：后者是 UTC，北京时间早上 8 点前会算成前一天
    const fmt = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    const end = new Date();
    const start = new Date();
    start.setMonth(start.getMonth() - 6);
    $("rangeStart").value = fmt(start);
    $("rangeEnd").value = fmt(end);
  }
});

$("btnClear").addEventListener("click", () => {
  state.points = [];
  state.drawing = false;
  $("btnMatch").disabled = true;
  $("padHint").classList.remove("hide");
  $("padHint").textContent = "按住并拖动，画出你想要的走势";
  drawPad();
});

$("btnMatch").addEventListener("click", runMatch);

/* ---------------------------------------------------------------- 请求 */

async function runMatch() {
  // 点太少直接返回会把用户晾在那儿：按钮明明是可点的，点了却毫无反应。
  // 必须给出明确提示，否则用户以为是程序坏了。
  if (state.points.length < 6) {
    $("padHint").classList.remove("hide");
    $("padHint").textContent = "线太短了，再画长一点";
    return;
  }

  const minAmp = Number($("minAmp").value || 0) / 100;
  const minAmount = Number($("minAmount").value || 0) * 1e4;

  const body = {
    points: state.points.map((p) => [Math.round(p.x * 100) / 100, Math.round(p.y * 100) / 100]),
    spec: {
      source: state.source,
      span: state.span,
      interval: 5,
      custom_range: state.custom ? [$("rangeStart").value, $("rangeEnd").value] : null,
    },
    filters: { min_amplitude: minAmp, min_amount: minAmount, exclude_st: $("excludeSt").checked },
    limit: 30,
  };

  $("loading").hidden = false;
  $("loadingText").textContent = state.source === "intraday"
    ? "正在拉取当日分时…" : "匹配中…";
  $("btnMatch").disabled = true;

  try {
    const t0 = performance.now();
    const resp = await fetch("/api/v1/pattern/match", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data?.detail?.message || `请求失败 (${resp.status})`);

    state.lastQuery = data.query_curve;
    renderSummary(data, performance.now() - t0);
    renderResults(data);
    $("emptyState").hidden = true;
    $("resultWrap").hidden = false;

    // 手机上是上下堆叠布局，结果面板整个在按钮下面、屏幕外。
    // 不自动滚过去，用户点完只会看到页面没变，以为坏了。
    if (window.innerWidth <= 620) {
      $("resultWrap").scrollIntoView({ behavior: "smooth", block: "start" });
    }
  } catch (err) {
    alert(err.message || "请求出错");
  } finally {
    $("loading").hidden = true;
    $("btnMatch").disabled = false;
  }
}

/* ---------------------------------------------------------------- 渲染 */

function pct(v) {
  if (v === undefined || v === null) return "—";
  return `${(v * 100).toFixed(1)}%`;
}

function renderSummary(data, wallMs) {
  const s = data.summary || {};
  const st = s.form_stats || {};
  const items = [
    ["扫描股票", `${s.scanned ?? 0}`],
    ["命中股票", `${s.stocks ?? data.matches.length}`],
    ["候选窗口", Number(s.candidates ?? 0).toLocaleString()],
    ["耗时", `${data.elapsed_ms} ms`],
  ];

  if (st.n > 0 && st.avg_ret !== undefined) {
    items.push(["相似形态 n", `${st.n}`]);
    items.push([`其后 ${st.label} 均值`, pct(st.avg_ret), st.avg_ret >= 0 ? "up" : "down"]);
    items.push([`${st.label} 胜率`, pct(st.win_rate)]);
  }

  $("summary").innerHTML = items
    .map(([k, v, cls]) => `<div class="item"><span class="k">${k}</span><span class="v ${cls || ""}">${v}</span></div>`)
    .join("") +
    (st.note ? `<div class="item"><span class="k">说明</span><span class="v" style="font-size:12px;color:#9a9992">${st.note}</span></div>` : "");
}

function renderResults(data) {
  const box = $("results");
  box.innerHTML = "";
  const query = data.query_curve;

  if (!data.matches.length) {
    box.innerHTML = `<p class="summary-empty">没有找到符合条件的形态。试试把最小振幅调低，或者换一个粒度。</p>`;
    return;
  }

  data.matches.forEach((m, i) => {
    const row = document.createElement("div");
    row.className = "row";

    const isIntraday = data.spec_echo.source === "intraday";
    let right;
    if (isIntraday) {
      right = `<div class="fwd"><span class="lbl">当前</span>${m.last_price ?? "—"}</div>`;
    } else {
      const f = m.forward || {};
      const keys = Object.keys(f);
      const key = keys.length ? keys[keys.length - 1] : null;
      const v = key ? f[key] : undefined;
      const cls = v === undefined ? "" : (v >= 0 ? "up" : "down");
      right = `<div class="fwd ${cls}"><span class="lbl">其后 ${key || "—"}</span>${pct(v)}</div>`;
    }

    const meta = isIntraday
      ? `${m.start_date} · 已走 ${(m.progress * 100).toFixed(0)}%`
      : `${m.start_date} → ${m.end_date} · 振幅 ${(m.amplitude * 100).toFixed(1)}%`;

    const occ = m.occurrences || 1;
    row.innerHTML = `
      <div class="rank">${i + 1}</div>
      <canvas class="mini" width="192" height="92"></canvas>
      <div class="info">
        <div class="name">${m.name}<span class="code">${m.code}</span>${
          occ > 1 ? `<span class="occ">${occ} 处</span>` : ""
        }</div>
        <div class="meta">${meta}</div>
      </div>
      <div class="score">${m.score}<span class="unit">分</span></div>
      ${right}
    `;
    box.appendChild(row);

    row.addEventListener("click", () => openDetail(m, data.spec_echo));

    const c = row.querySelector("canvas");
    drawOverlay(c, query, m.curve);
  });
}

/** 把"你画的线"和"该股实际走势"叠在同一张图上，这是用户判断像不像的唯一依据 */
function drawOverlay(canvas, a, b) {
  const dpr2 = window.devicePixelRatio || 1;
  const w = 96, h = 46;
  canvas.width = w * dpr2;
  canvas.height = h * dpr2;
  canvas.style.width = w + "px";
  canvas.style.height = h + "px";
  const g = canvas.getContext("2d");
  g.setTransform(dpr2, 0, 0, dpr2, 0, 0);
  g.clearRect(0, 0, w, h);

  // 两条线共用同一套 min/max，否则各自拉伸后看起来永远重合
  const all = a.concat(b);
  const min = Math.min(...all);
  const max = Math.max(...all);
  const range = max - min || 1;
  const padY = 5;

  const path = (arr, color, width, alpha) => {
    g.beginPath();
    arr.forEach((v, i) => {
      const x = 2 + (i / (arr.length - 1)) * (w - 4);
      const y = h - padY - ((v - min) / range) * (h - padY * 2);
      i === 0 ? g.moveTo(x, y) : g.lineTo(x, y);
    });
    g.strokeStyle = color;
    g.lineWidth = width;
    g.globalAlpha = alpha;
    g.lineJoin = "round";
    g.stroke();
    g.globalAlpha = 1;
  };

  path(b, "#185fa5", 1.6, 1);        // 行情走势
  path(a, "#c9c8c1", 1.2, 0.95);     // 用户画的线，压在下面当参照
}

/* ---------------------------------------------------------------- 启动 */

let ready = false;

function setReady(v) {
  ready = v;
  $("btnMatch").disabled = !v || state.points.length < 6;
  pad.style.cursor = v ? "crosshair" : "not-allowed";
}

/* ---------------------------------------------------------------- 数据新鲜度

   手机装在兜里跑，没人会手动去命令行敲同步命令。数据一旦停在打包那天，
   匹配出来的「历史形态」看着依然专业，其实全是陈年旧图——这种错误最阴，
   因为界面上一切正常。所以必须主动告诉用户「数据是哪天的」，并给一个按钮。

   提示条只在两种情况下出现：数据落后了，或者正在更新。
   数据是新的就完全隐藏，不占版面——天天显示「你的数据是最新的」没有价值。 */

let updatePoll = null;

function fmtDay(s) {
  // "2026-12-02" -> "12月2日"，比完整日期好读，也不占宽度
  if (!s || s.length < 10) return "未知";
  const m = Number(s.slice(5, 7));
  const d = Number(s.slice(8, 10));
  return `${m}月${d}日`;
}

function renderFreshness(d) {
  const box = $("freshness");
  if (!box) return;

  const u = d.update || {};
  const ds = d.data || {};

  if (u.state === "running") {
    const total = u.total || d.stocks || 0;
    box.hidden = false;
    box.className = "freshness is-busy";
    $("freshTrack").hidden = false;
    $("freshBar").style.width = (u.percent || 0) + "%";
    $("btnUpdate").disabled = true;
    $("btnUpdate").textContent = "更新中";
    $("freshText").textContent = total
      ? `正在更新行情 ${u.done} / ${total}（${u.percent}%）`
      : "正在准备更新…";
    pollUpdate();
    return;
  }

  if (u.state === "failed") {
    box.hidden = false;
    box.className = "freshness is-error";
    $("freshTrack").hidden = true;
    $("btnUpdate").disabled = false;
    $("btnUpdate").textContent = "重试";
    $("freshText").textContent = `更新没成功：${u.reason || "行情接口暂时不可用"}`;
    return;
  }

  if (!ds.stale) {
    box.hidden = true;
    return;
  }

  box.hidden = false;
  box.className = "freshness";
  $("freshTrack").hidden = true;
  $("btnUpdate").disabled = false;
  $("btnUpdate").textContent = "立即更新";
  const lag = ds.lag_days ? `，落后约 ${ds.lag_days} 个交易日` : "";
  $("freshText").innerHTML =
    `行情数据停在 <b>${fmtDay(ds.last_date)}</b>${lag}`;
}

/** 更新中轮询进度。更新结束后再拉一次 health，让顶栏的股票数跟上。 */
function pollUpdate() {
  if (updatePoll) return;
  updatePoll = setInterval(async () => {
    try {
      const r = await fetch("/api/v1/update/status");
      const d = await r.json();
      const u = d.update || {};
      if (u.state === "running") {
        const total = u.total || 0;
        $("freshBar").style.width = (u.percent || 0) + "%";
        $("freshText").textContent = total
          ? `正在更新行情 ${u.done} / ${total}（${u.percent}%）`
          : "正在准备更新…";
        return;
      }
      // 结束了：停轮询，把最新状态一次性画出来
      clearInterval(updatePoll);
      updatePoll = null;
      renderFreshness({
        update: u, data: d.data,
        stocks: u.series, universe: u.series,
      });
      boot();     // 股票数、数据日期都可能变了，重新拉 health
    } catch {
      // 网络抖一下就跳过，下个周期再试
    }
  }, 1500);
}

async function triggerUpdate() {
  $("btnUpdate").disabled = true;
  $("btnUpdate").textContent = "启动中";
  try {
    const r = await fetch("/api/v1/update", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const d = await r.json();
    if (!r.ok) {
      // 409 = 已经在更新了，这不算错误，直接进轮询看进度
      if (r.status !== 409) {
        $("freshText").textContent = d.message || "启动更新失败";
        $("btnUpdate").disabled = false;
        $("btnUpdate").textContent = "重试";
        return;
      }
    }
    pollUpdate();
  } catch {
    $("freshText").textContent = "连不上后端";
    $("btnUpdate").disabled = false;
    $("btnUpdate").textContent = "重试";
  }
}

async function boot() {
  fitCanvas();

  try {
    const r = await fetch("/api/v1/health");
    const d = await r.json();

    if (d.state === "ready") {
      $("dot").className = d.syncing ? "dot loading" : "dot ok";
      const total = d.universe ? ` / ${d.universe}` : "";
      const bits = [`${d.stocks}${total} 只股票`];
      // 离线/补齐中都要说清楚：股票数少不是 bug，是数据还没到位
      if (d.syncing) bits.push("后台补齐中");
      else if (d.offline) bits.push("离线（行情接口不可用，仅用本地缓存）");
      if (d.loaded_at) bits.push(d.loaded_at);
      $("statusText").textContent = bits.join(" · ");
      renderFreshness(d);
      setReady(true);
      // 从链接/刷新进来时直接回到那只股票的详情，不用重新画线
      if (!restored) { restored = restoreFromHash(); }
      // 后台还在补数据，隔一会儿刷新一下数字，让用户看到它确实在长
      if (d.syncing) setTimeout(boot, 15000);
      return;
    }

    if (d.state === "error") {
      $("dot").className = "dot";
      $("statusText").textContent = `数据装载失败：${d.message || "未知错误"}`;
      setReady(false);
      return;   // 这种错重试也没用，等用户看日志
    }

    $("dot").className = "dot loading";
    $("statusText").textContent = `正在装载… 已入库 ${d.loaded ?? 0} / ${d.universe || "?"} 只`;
    setReady(false);
    setTimeout(boot, 2000);
  } catch {
    $("statusText").textContent = "连不上后端，服务可能已停止";
    setReady(false);
    setTimeout(boot, 3000);
  }
}

window.addEventListener("resize", () => fitCanvas());
$("btnUpdate").addEventListener("click", triggerUpdate);
boot();

/* ---------------------------------------------------------------- 个股详情 */

const detail = { code: null, period: "daily", data: null, range: null, view: "all", span: 20,
                 shapes: [], active: 0 };
let restored = false;   // hash 只恢复一次，避免轮询 health 时反复重载详情

// 匹配用的采样粒度 -> 详情页的K线周期。当日分时没有独立的K线周期，用分时视图
const PERIOD_OF = { daily: "daily", monthly: "monthly", minute: "minute", intraday: "minute" };

// 聚焦视图下前后各留多少根上下文：只给区间本身的话，看不出它从哪来、往哪去
const PAD_OF = { daily: 12, weekly: 8, monthly: 6, minute: 10 };

function syncHash() {
  if (!detail.code) return;
  const p = new URLSearchParams({ stock: detail.code, period: detail.period });
  if (detail.range && detail.view === "focus") {
    p.set("start", detail.range.start);
    p.set("end", detail.range.end);
  } else {
    p.set("view", "all");
  }
  history.replaceState(null, "", `#${p}`);
}

/** 刷新或从链接进入时，回到同一只股票的同一段区间 */
function restoreFromHash() {
  const h = new URLSearchParams(location.hash.replace(/^#/, ""));
  const code = h.get("stock");
  if (!code) return false;

  const start = h.get("start");
  const end = h.get("end");
  detail.code = code;
  detail.period = h.get("period") || "daily";
  detail.range = start && end ? { start, end } : null;
  detail.shapes = [];      // 链接里没有其他形态的信息，展开列表留空
  detail.active = 0;
  detail.view = detail.range && h.get("view") !== "all" ? "focus" : "all";

  document.querySelectorAll("#dPeriods .p").forEach((b) => {
    b.classList.toggle("active", b.dataset.period === detail.period);
  });
  $("dViews").hidden = !detail.range;
  syncViewButtons();
  $("emptyState").hidden = true;
  $("resultWrap").hidden = true;
  $("detailView").hidden = false;
  loadDetail();
  return true;
}

function openDetail(m, spec) {
  spec = spec || { source: "daily", span: 20 };
  detail.code = m.code;
  detail.period = PERIOD_OF[spec.source] || "daily";
  detail.span = spec.span || 20;
  // 结果里的区间就是这个窗口的真实起止，详情页必须落在这段上，而不是最近半年
  detail.range = m.start_date && m.end_date
    ? {
        // 分时要精确到分钟，截成日期会让高亮变成整天
        start: detail.period === "minute" ? m.start_date : m.start_date.slice(0, 10),
        end: detail.period === "minute" ? m.end_date : m.end_date.slice(0, 10),
      }
    : null;
  // 同一只股票可能有多段都像这条线，全部带过来在底部列出
  detail.shapes = [
    { start_date: m.start_date, end_date: m.end_date, score: m.score },
    ...(m.others || []),
  ];
  detail.active = 0;
  detail.view = detail.range ? "focus" : "all";

  document.querySelectorAll("#dPeriods .p").forEach((b) => {
    b.classList.toggle("active", b.dataset.period === detail.period);
  });
  $("dViews").hidden = !detail.range;
  syncViewButtons();

  $("emptyState").hidden = true;
  $("resultWrap").hidden = true;
  $("detailView").hidden = false;
  syncHash();
  loadDetail();
}

function syncViewButtons() {
  document.querySelectorAll("#dViews .p").forEach((b) => {
    b.classList.toggle("active", b.dataset.view === detail.view);
  });
}

function closeDetail() {
  $("detailView").hidden = true;
  $("resultWrap").hidden = false;
  detail.code = null;
  detail.shapes = [];
  history.replaceState(null, "", location.pathname);
}

async function loadDetail() {
  const { code, period, range, view } = detail;
  $("chartNote").textContent = "加载中…";

  const qs = new URLSearchParams({ period, limit: "160" });
  if (range && view === "focus") {
    qs.set("start", range.start);
    qs.set("end", range.end);
    qs.set("pad", String(PAD_OF[period] ?? 10));
  }

  try {
    const r = await fetch(`/api/v1/stock/${code}?${qs}`);
    const d = await r.json();
    if (!r.ok) throw new Error(d.message || `加载失败 (${r.status})`);
    detail.data = d;
    renderDetail(d);
  } catch (err) {
    $("chartNote").textContent = err.message;
  }
}

/** 底部列出这只股票所有相似的形态段，点一下切过去看那一段 */
function renderOtherShapes() {
  const list = detail.shapes || [];
  if (list.length < 2) {
    $("otherShapes").hidden = true;
    return;
  }
  const isMin = detail.period === "minute";
  $("otherShapes").hidden = false;
  $("osCount").textContent = list.length;

  $("osList").innerHTML = list
    .map((s, i) => {
      const a = String(s.start_date || "");
      const b = String(s.end_date || "");
      const label = isMin ? `${a.slice(11, 16)} → ${b.slice(11, 16)}` : `${a.slice(0, 10)} → ${b.slice(0, 10)}`;
      return `<button class="os-item${i === detail.active ? " active" : ""}" data-i="${i}">
        <span class="os-range">${label}</span>
        <span class="os-score">${s.score}<i>分</i></span>
      </button>`;
    })
    .join("");
}

function renderDetail(d) {
  const s = d.snapshot;
  const isMinute = d.period === "minute";
  const cls = s.change_pct > 0 ? "up-color" : s.change_pct < 0 ? "down-color" : "flat-color";
  const sign = s.change >= 0 ? "+" : "";

  $("dName").textContent = d.name;
  $("dCode").textContent = d.code;
  $("dPrice").textContent = s.close.toFixed(2);
  $("dPrice").className = cls;
  $("dChange").textContent = `${sign}${s.change.toFixed(2)}  ${sign}${(s.change_pct * 100).toFixed(2)}%`;
  $("dChange").className = cls;

  // 同一个 snapshot 在不同周期下含义不同：日K 的"今开"是今天开，
  // 月K 的其实是当月开。标签必须跟着走，否则数字会被误读。
  const U = {
    daily: ["今开", "昨收", "最高", "最低", "近 20 日"],
    weekly: ["本周开", "上周收", "周最高", "周最低", "近 20 周"],
    monthly: ["本月开", "上月收", "月最高", "月最低", "近 20 月"],
    minute: ["今开", "昨收", "最高", "最低", "均价"],
  }[d.period] || ["今开", "昨收", "最高", "最低", "近 20 日"];

  // 分时的开盘价只能从日K 取：分时接口的第一列恒为 0
  const openPx = isMinute && d.open !== undefined ? d.open : s.open;
  const avgPx = isMinute && d.avg && d.avg.length ? d.avg[d.avg.length - 1] : null;
  const last = isMinute ? d.bars.length - 1 : Math.min(d.bars.length - 1, 19);
  const hiPx = isMinute ? Math.max(...d.bars.map((b) => b[3])) : s.high;
  const loPx = isMinute ? Math.min(...d.bars.map((b) => b[4])) : s.low;

  const stats = [
    [U[0], openPx.toFixed(2)],
    [U[1], s.pre_close.toFixed(2)],
    [U[2], hiPx.toFixed(2)],
    [U[3], loPx.toFixed(2)],
    ["成交额", `${s.amount.toFixed(2)} 亿`],
    isMinute
      ? [U[4], avgPx === null ? "—" : avgPx.toFixed(2)]
      : [U[4], `${sign}${(s.pct20 * 100).toFixed(2)}%`],
    ["视图内", `${d.bars.length} 根`],
    d.focus ? ["区间结束", s.date] : ["数据截止", s.date],
  ];
  $("dStats").innerHTML = stats
    .map(([k, v]) => `<div class="stat"><span class="k">${k}</span><span class="v">${v}</span></div>`)
    .join("");

  const f = d.focus;
  const focus = f ? { from: f.from, to: f.to } : null;

  if (isMinute) {
    $("maLegend").innerHTML =
      `<span><i style="background:#c62828"></i>价格</span>` +
      `<span><i style="background:#ef9f27"></i>均价</span>` +
      `<span><i style="background:#b9b8b0"></i>昨收 ${(d.pre_close || 0).toFixed(2)}</span>`;
    drawTimeline($("kline"), d.bars, d.avg || [], d.pre_close || 0, focus);
    const day = (d.bars[0] || [""])[0].slice(0, 10);
    const wholeDay = f && f.from <= 0 && f.to >= d.bars.length - 1;
    const tag = !f ? ""
      : wholeDay
        ? `<span class="focus-tag"><i></i>匹配区间为全天</span>`
        : `<span class="focus-tag"><i></i>匹配区间 ${f.start.slice(11)} → ${f.end.slice(11)}，浅色为区间外</span>`;
    $("chartNote").innerHTML =
      `分时 · ${day} · 共 ${d.bars.length} 根 · 成交额单位为亿元${tag}`;
    renderOtherShapes();
    return;
  }

  // 只列真正有数据的均线：月K 十几根时 MA20/MA30 全是空线，摆着是噪声
  const closes = d.bars.map((b) => b[2]);
  $("maLegend").innerHTML = [[5, "#c62828"], [10, "#ef9f27"], [20, "#185fa5"], [30, "#7f77dd"]]
    .filter(([p]) => closes.length >= p)
    .map(([p, c]) => `<span><i style="background:${c}"></i>MA${p}</span>`)
    .join("");

  drawKline($("kline"), d.bars, focus);

  const label = { daily: "日K", weekly: "周K", monthly: "月K" }[d.period] || d.period;
  const tail = f
    ? `<span class="focus-tag"><i></i>匹配区间 ${f.start.slice(0, 10)} → ${f.end.slice(0, 10)}（${f.bars} 根），浅色为区间外</span>`
    : `数据截止 ${s.date}`;
  $("chartNote").innerHTML = `${label} · 共 ${d.bars.length} 根 · 成交额单位为亿元 · ${tail}`;
  renderOtherShapes();
}

function ma(closes, period) {
  const out = new Array(closes.length).fill(null);
  let sum = 0;
  for (let i = 0; i < closes.length; i++) {
    sum += closes[i];
    if (i >= period) sum -= closes[i - period];
    if (i >= period - 1) out[i] = sum / period;
  }
  return out;
}

/** 分时走势图：价格折线 + 均价线 + 昨收基准 + 成交量。
 *
 *  分时不能拿蜡烛画：5 分钟 bar 的开高低收在日内基本是噪音，用户要看的是
 *  "价格曲线怎么走的、均价在它上面还是下面"。所以这里是折线 + 面积，
 *  跟行情软件的分时页一致。
 */
function drawTimeline(canvas, bars, avg, preClose, focus) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 640;
  const h = canvas.clientHeight || 430;
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);

  const g = canvas.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);

  const n = bars.length;
  if (!n) return;

  const padL = 44, padR = 50, padT = 12, padB = 22;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const mainH = plotH * 0.76;
  const volH = plotH * 0.16;
  const volTop = padT + mainH + plotH * 0.08;

  const prices = bars.map((b) => b[2]);
  const base = preClose > 0 ? preClose : prices[0];

  // 纵轴对称于昨收：基准线落在正中，涨跌幅度一眼可比，这是分时图的惯例
  let dev = base * 0.004;
  for (const b of bars) {
    dev = Math.max(dev, Math.abs(b[3] - base), Math.abs(b[4] - base));
  }
  for (const v of avg) {
    if (v > 0) dev = Math.max(dev, Math.abs(v - base));
  }
  dev *= 1.12;
  const top = base + dev;
  const bot = base - dev;

  const xOf = (i) => padL + (n === 1 ? plotW / 2 : (i / (n - 1)) * plotW);
  const yOf = (v) => padT + mainH - ((v - bot) / (top - bot)) * mainH;
  const yBase = yOf(base);

  const up = prices[n - 1] >= base;
  const lineColor = up ? "#c62828" : "#2e7d32";
  const fillTop = up ? "rgba(198,40,40,.20)" : "rgba(46,125,50,.20)";
  const fillBot = up ? "rgba(198,40,40,.01)" : "rgba(46,125,50,.01)";

  const inFocus = (i) => !focus || (i >= focus.from && i <= focus.to);
  // 匹配区间覆盖整天时不要铺底色——那等于整张图都高亮，反而看不出重点
  const showBand = focus && !(focus.from <= 0 && focus.to >= n - 1);

  // 匹配区间底色
  if (showBand) {
    const step = n > 1 ? plotW / (n - 1) : plotW;
    const x1 = xOf(Math.max(0, focus.from)) - step / 2;
    const x2 = xOf(Math.min(n - 1, focus.to)) + step / 2;
    g.fillStyle = "rgba(185,138,42,.10)";
    g.fillRect(Math.max(padL, x1), padT, Math.min(padL + plotW, x2) - Math.max(padL, x1),
               volTop + volH - padT);
    g.strokeStyle = "rgba(185,138,42,.5)";
    g.setLineDash([3, 3]);
    for (const x of [Math.max(padL, x1), Math.min(padL + plotW, x2)]) {
      g.beginPath();
      g.moveTo(x, padT);
      g.lineTo(x, volTop + volH);
      g.stroke();
    }
    g.setLineDash([]);
  }

  // 网格 + 左右两侧刻度（左价格、右涨跌幅）
  g.font = "10px -apple-system, sans-serif";
  g.textBaseline = "middle";
  for (let i = 0; i <= 4; i++) {
    const v = top - ((top - bot) * i) / 4;
    const y = yOf(v);
    g.strokeStyle = i === 2 ? "transparent" : "#f0efea";
    g.lineWidth = 1;
    g.beginPath();
    g.moveTo(padL, y);
    g.lineTo(padL + plotW, y);
    g.stroke();

    // 左价格、右涨跌幅：两个都放右边会挤成一串，参考的分时图也是分居两侧
    g.fillStyle = "#9a9992";
    g.textAlign = "right";
    g.fillText(v.toFixed(2), padL - 6, y);

    const pct = (v / base - 1) * 100;
    g.textAlign = "left";
    g.fillStyle = pct > 0.001 ? "#c62828" : pct < -0.001 ? "#2e7d32" : "#9a9992";
    g.fillText(`${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%`, padL + plotW + 6, y);
  }

  // 昨收基准虚线
  g.strokeStyle = "#b9b8b0";
  g.lineWidth = 1;
  g.setLineDash([4, 4]);
  g.beginPath();
  g.moveTo(padL, yBase);
  g.lineTo(padL + plotW, yBase);
  g.stroke();
  g.setLineDash([]);

  // 面积填充：从价格曲线到基准线
  const grad = g.createLinearGradient(0, padT, 0, yBase);
  grad.addColorStop(0, fillTop);
  grad.addColorStop(1, fillBot);
  g.beginPath();
  g.moveTo(xOf(0), yBase);
  for (let i = 0; i < n; i++) g.lineTo(xOf(i), yOf(prices[i]));
  g.lineTo(xOf(n - 1), yBase);
  g.closePath();
  g.fillStyle = grad;
  g.fill();

  // 价格线：按段描边，区间外的部分一起淡化，否则高亮只剩个底色没有重点
  g.strokeStyle = lineColor;
  g.lineWidth = 1.4;
  g.lineJoin = "round";
  for (let i = 1; i < n; i++) {
    g.globalAlpha = inFocus(i) ? 1 : 0.32;
    g.beginPath();
    g.moveTo(xOf(i - 1), yOf(prices[i - 1]));
    g.lineTo(xOf(i), yOf(prices[i]));
    g.stroke();
  }
  g.globalAlpha = 1;

  // 均价线
  const avgs = avg.filter((v) => v > 0);
  if (avgs.length === n) {
    g.strokeStyle = "#ef9f27";
    g.lineWidth = 1.2;
    for (let i = 1; i < n; i++) {
      g.globalAlpha = inFocus(i) ? 1 : 0.32;
      g.beginPath();
      g.moveTo(xOf(i - 1), yOf(avgs[i - 1]));
      g.lineTo(xOf(i), yOf(avgs[i]));
      g.stroke();
    }
    g.globalAlpha = 1;
  }

  // 成交量（用成交额，跌的时候和价格线一样淡化处理）
  let vmax = 0;
  for (const b of bars) if (b[5] > vmax) vmax = b[5];
  vmax = vmax || 1;
  const bw = Math.max(plotW / n * 0.62, 1);
  for (let i = 0; i < n; i++) {
    const hgt = (bars[i][5] / vmax) * volH;
    const prev = i > 0 ? prices[i - 1] : base;
    g.globalAlpha = inFocus(i) ? 1 : 0.3;
    g.fillStyle = prices[i] >= prev ? "rgba(198,40,40,.55)" : "rgba(46,125,50,.55)";
    g.fillRect(xOf(i) - bw / 2, volTop + volH - hgt, bw, hgt);
  }
  g.globalAlpha = 1;

  g.strokeStyle = "#e4e3dd";
  g.lineWidth = 1;
  g.beginPath();
  g.moveTo(padL, volTop + volH);
  g.lineTo(padL + plotW, volTop + volH);
  g.stroke();

  // 时间轴：固定 5 个刻度，首尾贴边改对齐方式
  g.fillStyle = "#9a9992";
  const marks = n > 1 ? [0, 0.25, 0.5, 0.75, 1].map((t) => Math.round(t * (n - 1))) : [0];
  for (const i of new Set(marks)) {
    const x = xOf(i);
    g.textAlign = x < padL + 22 ? "left" : (x > padL + plotW - 22 ? "right" : "center");
    g.fillText(bars[i][0].slice(11, 16), x, h - 8);
  }
}

/** 蜡烛图 + 均线 + 成交量。A 股习惯：红涨绿跌。
 *  focus 给出匹配区间的下标范围时，区块加底色高亮，区间外淡化。 */
function drawKline(canvas, bars, focus) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 640;
  const h = canvas.clientHeight || 430;
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);

  const g = canvas.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);

  const n = bars.length;
  if (!n) return;

  const padL = 8, padR = 56, padT = 10, padB = 20;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const mainH = plotH * 0.70;
  const volH = plotH * 0.24;
  const volTop = padT + mainH + plotH * 0.06;

  const closes = bars.map((b) => b[2]);
  const maCfg = [[5, "#c62828"], [10, "#ef9f27"], [20, "#185fa5"], [30, "#7f77dd"]];
  const maSeries = maCfg.map(([p]) => ma(closes, p));

  let lo = Infinity, hi = -Infinity;
  for (const b of bars) {
    if (b[4] < lo) lo = b[4];
    if (b[3] > hi) hi = b[3];
  }
  for (const s of maSeries) {
    for (const v of s) {
      if (v == null) continue;
      if (v < lo) lo = v;
      if (v > hi) hi = v;
    }
  }
  const padV = (hi - lo) * 0.06 || 1;
  lo -= padV;
  hi += padV;

  const xOf = (i) => padL + (i + 0.5) * (plotW / n);
  const yOf = (v) => padT + mainH - ((v - lo) / (hi - lo)) * mainH;

  const cw = plotW / n;
  // 根数少时（月K 只有十几根）不限制宽度的话，蜡烛会变成一张张色块
  const bodyW = Math.min(Math.max(cw * 0.62, 1), 16);

  // 匹配区间：先铺一层底色，再画网格压在上面，保证刻度不被遮
  if (focus) {
    const f0 = Math.max(0, focus.from);
    const f1 = Math.min(n - 1, focus.to);
    const x1 = xOf(f0) - cw / 2;
    const x2 = xOf(f1) + cw / 2;
    g.fillStyle = "rgba(185,138,42,.11)";
    g.fillRect(x1, padT, x2 - x1, volTop + volH - padT);

    g.strokeStyle = "rgba(185,138,42,.5)";
    g.lineWidth = 1;
    g.setLineDash([3, 3]);
    for (const x of [x1, x2]) {
      g.beginPath();
      g.moveTo(x, padT);
      g.lineTo(x, volTop + volH);
      g.stroke();
    }
    g.setLineDash([]);
  }

  const inFocus = (i) => !focus || (i >= focus.from && i <= focus.to);

  g.font = "10px -apple-system, sans-serif";
  g.textAlign = "left";
  g.textBaseline = "middle";
  for (let i = 0; i <= 4; i++) {
    const v = lo + ((hi - lo) * i) / 4;
    const y = yOf(v);
    g.strokeStyle = "#f0efea";
    g.lineWidth = 1;
    g.beginPath();
    g.moveTo(padL, y);
    g.lineTo(padL + plotW, y);
    g.stroke();
    g.fillStyle = "#9a9992";
    g.fillText(v.toFixed(2), padL + plotW + 6, y);
  }

  for (let i = 0; i < n; i++) {
    const o = bars[i][1], c = bars[i][2], hh = bars[i][3], ll = bars[i][4];
    const color = c >= o ? "#c62828" : "#2e7d32";
    const x = xOf(i);
    g.globalAlpha = inFocus(i) ? 1 : 0.42;
    g.strokeStyle = color;
    g.fillStyle = color;
    g.lineWidth = 1;
    g.beginPath();
    g.moveTo(x, yOf(hh));
    g.lineTo(x, yOf(ll));
    g.stroke();

    const yO = yOf(o), yC = yOf(c);
    const top = Math.min(yO, yC);
    const hgt = Math.max(Math.abs(yO - yC), 1);
    g.fillRect(x - bodyW / 2, top, bodyW, hgt);
  }

  // 均线分段描边，才能让区间外的部分一起淡化（整条画就没法分段控制透明度）
  maCfg.forEach(([, color], k) => {
    g.strokeStyle = color;
    g.lineWidth = 1.2;
    const s = maSeries[k];
    for (let i = 1; i < n; i++) {
      if (s[i] == null || s[i - 1] == null) continue;
      g.globalAlpha = inFocus(i) ? 1 : 0.42;
      g.beginPath();
      g.moveTo(xOf(i - 1), yOf(s[i - 1]));
      g.lineTo(xOf(i), yOf(s[i]));
      g.stroke();
    }
  });

  let vmax = 0;
  for (const b of bars) if (b[5] > vmax) vmax = b[5];
  vmax = vmax || 1;

  for (let i = 0; i < n; i++) {
    const up = bars[i][2] >= bars[i][1];
    const hgt = (bars[i][5] / vmax) * volH;
    g.globalAlpha = inFocus(i) ? 1 : 0.4;
    g.fillStyle = up ? "rgba(198,40,40,.5)" : "rgba(46,125,50,.5)";
    g.fillRect(xOf(i) - bodyW / 2, volTop + volH - hgt, bodyW, hgt);
  }
  g.globalAlpha = 1;
  g.strokeStyle = "#e4e3dd";
  g.lineWidth = 1;
  g.beginPath();
  g.moveTo(padL, volTop + volH);
  g.lineTo(padL + plotW, volTop + volH);
  g.stroke();

  g.fillStyle = "#9a9992";
  // 固定切 6 段在手机窄屏上会挤到一起，"24-08-1336-24-09-04" 这种重叠比不显示更糟。
  // 按可用宽度算最小间距，宽度不够就少画几个。
  const labelW = 46;
  const step = Math.max(1, Math.round((n * labelW) / Math.max(plotW, 1)));
  // 每根 K 线分到的宽度太窄时，只保留"月-日"：8 个字符的完整日期在这里必然重叠
  const dense = plotW / Math.max(n, 1) < 12;
  for (let i = 0; i < n; i += step) {
    const x = xOf(i);
    // 贴边的标签居中对齐会溢出画布，首尾改成左/右对齐
    g.textAlign = x < padL + 22 ? "left" : (x > padL + plotW - 22 ? "right" : "center");
    g.fillText(dense ? bars[i][0].slice(5, 10) : bars[i][0].slice(2, 10), x, h - 8);
  }
}

$("btnBack").addEventListener("click", closeDetail);

$("dPeriods").addEventListener("click", (e) => {
  const btn = e.target.closest(".p");
  if (!btn) return;
  document.querySelectorAll("#dPeriods .p").forEach((b) => b.classList.remove("active"));
  btn.classList.add("active");
  detail.period = btn.dataset.period;
  syncHash();
  loadDetail();
});

$("dViews").addEventListener("click", (e) => {
  const btn = e.target.closest(".p");
  if (!btn) return;
  detail.view = btn.dataset.view;
  syncViewButtons();
  syncHash();
  loadDetail();
});

$("osList").addEventListener("click", (e) => {
  const btn = e.target.closest(".os-item");
  if (!btn) return;
  const idx = Number(btn.dataset.i);
  const s = (detail.shapes || [])[idx];
  if (!s) return;

  detail.active = idx;
  const isMin = detail.period === "minute";
  detail.range = {
    start: isMin ? s.start_date : String(s.start_date).slice(0, 10),
    end: isMin ? s.end_date : String(s.end_date).slice(0, 10),
  };
  detail.view = "focus";
  syncViewButtons();
  renderOtherShapes();
  syncHash();
  loadDetail();
});

window.addEventListener("resize", () => {
  // 分时和K线是两套渲染，直接重跑一次渲染比判断该调哪个更省心
  if (detail.data && !$("detailView").hidden) renderDetail(detail.data);
});
