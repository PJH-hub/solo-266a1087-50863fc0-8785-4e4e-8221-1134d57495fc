/* TSN 两跳错窗试配台 —— 原生 JS，无外部依赖。 */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const PALETTE = ["#2aa7c7", "#38b27a", "#e0a32e", "#d97048", "#5b8def", "#c05bd1"];

let defaults = null;
let lastSolve = null;
let selectedT2 = null;

/* ---------------- 工具 ---------------- */

function fmt(x, digits = 3) {
  if (x === null || x === undefined) return "—";
  const n = typeof x === "number" ? x : Number(x);
  if (!Number.isFinite(n)) return "—";
  const rounded = Math.round(n * 10 ** digits) / 10 ** digits;
  return String(rounded);
}

function niceStep(raw) {
  if (raw <= 0) return 1;
  const pow = 10 ** Math.floor(Math.log10(raw));
  const n = raw / pow;
  let f;
  if (n <= 1) f = 1;
  else if (n <= 2) f = 2;
  else if (n <= 5) f = 5;
  else f = 10;
  return f * pow;
}

function niceAxisMax(rawMax) {
  const step = niceStep(rawMax / 9);
  return { max: Math.ceil(rawMax / step) * step || step, step };
}

function el(tag, cls, html) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (html !== undefined) node.innerHTML = html;
  return node;
}

async function postJSON(url, body) {
  const resp = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  let data = null;
  try { data = await resp.json(); } catch (_) { /* ignore */ }
  if (!resp.ok || (data && data.ok === false)) {
    const msg = (data && data.error) || `请求失败（HTTP ${resp.status}）`;
    const err = new Error(msg);
    err.field = data && data.field;
    throw err;
  }
  return data;
}

function showToast(msg, isError = true) {
  const old = $(".toast");
  if (old) old.remove();
  const t = el("div", "toast", msg);
  if (!isError) t.style.borderLeftColor = "var(--ok)";
  document.body.appendChild(t);
  setTimeout(() => t.remove(), 4200);
}

function showFormError(msg, field) {
  const box = $("#form-error");
  box.textContent = msg;
  box.hidden = false;
  $$("#trial-form input").forEach(i => i.classList.remove("invalid"));
  if (field) {
    const map = {
      rate1_mbps: "rate1_mbps", rate2_mbps: "rate2_mbps", period_us: "period_us",
      w1_start_us: "w1_start_us", w1_width_us: "w1_width_us",
      w2_width_us: "w2_width_us", deadline_us: "deadline_us", t2_us: "t2_us",
    };
    const input = $("#" + (map[field] || field));
    if (input) input.classList.add("invalid");
  }
}
function clearFormError() {
  $("#form-error").hidden = true;
  $$("#trial-form input.invalid").forEach(i => i.classList.remove("invalid"));
}

/* ---------------- 表单 ---------------- */

function fillForm(cfg) {
  for (const [k, v] of Object.entries(cfg)) {
    const input = $("#" + k);
    if (input && v !== null && v !== undefined) input.value = v;
  }
}

function collectConfig() {
  const ids = ["rate1_mbps", "rate2_mbps", "period_us", "w1_start_us",
    "w1_width_us", "w2_width_us", "deadline_us", "ctrl_len_bytes", "fwd_delay_us"];
  const body = {};
  for (const id of ids) {
    const node = $("#" + id);
    if (node && node.value.trim() !== "") body[id] = node.value.trim();
  }
  return body;
}

function setBusy(btn, busy, label) {
  if (!btn) return;
  btn.disabled = busy;
  if (label) btn.dataset.label = label;
  if (busy) {
    btn._orig = btn.innerHTML;
    btn.innerHTML = `<span class="spinner"></span> ${btn.dataset.busy || "计算中…"}`;
  } else if (btn._orig) {
    btn.innerHTML = btn._orig;
  }
}

/* ---------------- 渲染：总览横幅 ---------------- */

function renderBanner(sim) {
  const banner = $("#verdict-banner");
  banner.classList.remove("banner-loading", "banner-ok", "banner-bad", "banner-warn");
  const chain = sim.chain;
  const h2 = chain.hop2;
  const mode = chain.fail_mode;

  if (sim.feasible) {
    banner.classList.add("banner-ok");
    banner.innerHTML = `
      <div class="banner-title">
        <span>✔ 试配成功：第二口开窗时刻可守住端到端时限</span>
      </div>
      <div class="banner-sub">
        当前演练 t₂ = <span class="big-t2">${sim.t2_us}</span> µs
        ｜第二口窗 [${fmt(h2.window_start_us, 0)}, ${fmt(h2.window_end_us, 0)}] µs，
        控制帧实发 ${fmt(h2.actual_tx_start_us)}→${fmt(h2.actual_tx_end_us)} µs 发完
      </div>
      <div class="banner-meta">
        <span class="meta-item">端到端完成 <b>${fmt(chain.actual_completion_us)} µs</b></span>
        <span class="meta-item">时限 D <b>${fmt(chain.e2e_deadline_us)} µs</b></span>
        <span class="meta-item">时限余量 <b style="color:var(--ok)">${fmt(chain.e2e_slack_us)} µs</b></span>
        <span class="meta-item">第二口窗余量 <b>${fmt(h2.window_slack_us)} µs</b></span>
      </div>`;
    return;
  }

  if (mode === "hop1_blocked") {
    banner.classList.add("banner-bad");
    banner.innerHTML = `
      <div class="banner-title">
        <span>✘ 本次试配无解：<span class="diag-frame" style="font-size:13px">CTRL@P1</span>
        赶不上第一口窗尾，未发出</span>
      </div>
      <div class="banner-sub">
        第一口控制帧按试算需到 ${fmt(chain.hop1.control_tx_end_us)} µs 才发完，
        晚于第一口窗尾 ${fmt(chain.hop1.window_end_us)} µs
        （超窗 ${fmt(chain.hop1.control_tx_end_us - chain.hop1.window_end_us)} µs）；
        按规则本口不发出该帧，第二口标为<b>未收到</b>，不绘制第二口控制帧实发条。
      </div>
      <div class="banner-meta">
        <span class="meta-item">第一口实发 <b style="color:var(--bad)">未发出</b></span>
        <span class="meta-item">第二口控制帧 <b style="color:var(--bad)">未收到</b></span>
        <span class="meta-item">时限 <b>${fmt(chain.e2e_deadline_us)} µs</b></span>
      </div>`;
  } else if (mode === "hop2_blocked") {
    banner.classList.add("banner-bad");
    const over = h2.control_tx_end_us - h2.window_end_us;
    banner.innerHTML = `
      <div class="banner-title">
        <span>✘ 本次试配无解：<span class="diag-frame" style="font-size:13px">CTRL@P2</span>
        赶不上第二口窗尾，未发出</span>
      </div>
      <div class="banner-sub">
        第一口已于 ${fmt(chain.hop1.actual_tx_end_us)} µs 实发完；
        第二口控制帧若照试算发出要 ${fmt(h2.control_tx_end_us)} µs 才发完，
        晚于第二口窗尾 ${fmt(h2.window_end_us)} µs（超窗 ${fmt(over)} µs）。
        按“赶不上本口窗尾就不发”，第二口本次<b>未发出</b>该控制帧。
      </div>
      <div class="banner-meta">
        <span class="meta-item">第一口实发完 <b>${fmt(chain.hop1.actual_tx_end_us)} µs</b></span>
        <span class="meta-item">第二口实发 <b style="color:var(--bad)">未发出</b></span>
        <span class="meta-item">试算超窗 <b style="color:var(--bad)">+${fmt(over)} µs</b></span>
      </div>`;
  } else {  // late：两口都实发完，只是超过端到端时限
    banner.classList.add("banner-warn");
    const late = chain.actual_completion_us - chain.e2e_deadline_us;
    banner.innerHTML = `
      <div class="banner-title">
        <span>⚠ 两跳均已实发，但迟到：超过端到端时限 ${fmt(late)} µs</span>
      </div>
      <div class="banner-sub">
        第一口 ${fmt(chain.hop1.actual_tx_start_us)}→${fmt(chain.hop1.actual_tx_end_us)} µs、
        第二口 ${fmt(h2.actual_tx_start_us)}→${fmt(h2.actual_tx_end_us)} µs
        均已在各自控制窗内发完（未超窗）；第二口实发完
        ${fmt(chain.actual_completion_us)} µs 晚于时限 D=${fmt(chain.e2e_deadline_us)} µs。
      </div>
      <div class="banner-meta">
        <span class="meta-item">两跳实发完 <b>${fmt(chain.actual_completion_us)} µs</b></span>
        <span class="meta-item">时限 D <b>${fmt(chain.e2e_deadline_us)} µs</b></span>
        <span class="meta-item">超时限 <b style="color:var(--bad)">+${fmt(late)} µs</b></span>
      </div>`;
  }
}

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

/* ---------------- 渲染：诊断卡 ---------------- */

function renderDiagnosis(failure) {
  const card = $("#diagnosis-card");
  if (!failure) { card.hidden = true; card.innerHTML = ""; return; }
  card.hidden = false;
  const statusText = {
    hop1_blocked: "第一口未发出（第二口未收到）",
    blocked_window: "第二口未发出（赶不上窗尾）",
    sent: "两跳均已实发（仅迟到）",
  }[failure.send_status] || "—";
  const isLate = failure.send_status === "sent";
  const cells = [];
  if (failure.trial_t2_us != null)
    cells.push(["本次试配 t₂", `${failure.trial_t2_us} µs`]);
  cells.push(["实发状态", statusText]);
  if (failure.window_end_us != null)
    cells.push(["第二口窗尾", `${fmt(failure.window_end_us)} µs`]);
  if (failure.limit_us != null)
    cells.push([failure.limit_name || "限制", `${fmt(failure.limit_us)} µs`]);
  if (failure.deadline_us != null)
    cells.push(["端到端时限", `${fmt(failure.deadline_us)} µs`]);
  if (isLate) {
    if (failure.actual_tx_start_us != null)
      cells.push(["第二口实发开始", `${fmt(failure.actual_tx_start_us)} µs`]);
    if (failure.actual_tx_end_us != null)
      cells.push(["第二口实发完", `${fmt(failure.actual_tx_end_us)} µs`]);
  } else {
    if (failure.actual_start_us != null)
      cells.push(["试算开始", `${fmt(failure.actual_start_us)} µs`]);
    if (failure.actual_end_us != null)
      cells.push(["试算发完", `${fmt(failure.actual_end_us)} µs`]);
    if (failure.actual_tx_start_us != null)
      cells.push(["第二口实发开始", `${fmt(failure.actual_tx_start_us)} µs`]);
    if (failure.actual_tx_end_us != null)
      cells.push(["第二口实发完", `${fmt(failure.actual_tx_end_us)} µs`]);
  }
  if (failure.window_overrun_us)
    cells.push(["试算超窗量", `+${fmt(failure.window_overrun_us)} µs`]);
  if (failure.deadline_overrun_us)
    cells.push(["试算超时限量", `+${fmt(failure.deadline_overrun_us)} µs`]);
  if (failure.overrun_us != null && !failure.window_overrun_us && !failure.deadline_overrun_us)
    cells.push(["超时量", `+${fmt(failure.overrun_us)} µs`]);

  card.innerHTML = `
    <h2>${isLate ? "⚠ 控制帧迟到定位（一次试配）" : "⚠ 超时控制帧定位（一次试配）"}</h2>
    <div style="font-size:13.5px">
      超时帧：<span class="diag-frame">${escapeHtml(failure.frame_id)}</span>
      <span style="margin-left:8px;color:var(--ink-soft)">${escapeHtml(failure.frame_name || "")}</span>
    </div>
    <div class="diag-grid">
      ${cells.map(([k, v]) => `<div class="diag-cell"><div class="k">${escapeHtml(k)}</div><div class="v">${escapeHtml(v)}</div></div>`).join("")}
    </div>
    <div class="diag-detail">${escapeHtml(failure.detail || "")}</div>
    ${failure.reasons && failure.reasons.length ? `<div class="diag-detail" style="margin-top:8px;border-style:solid">判定：${failure.reasons.map(escapeHtml).join("；")}</div>` : ""}
    ${failure.suggestion ? `<div class="diag-suggest">建议：${escapeHtml(failure.suggestion)}</div>` : ""}`;
}

/* ---------------- 渲染：可行区间 ---------------- */

function renderFeasible(result) {
  const card = $("#feasible-card");
  card.hidden = false;
  $("#feasible-count").textContent = `${result.feasible_count} 个可行时刻`;
  const list = $("#feasible-ranges");
  list.innerHTML = "";

  if (result.feasible_count === 0) {
    list.innerHTML = `<div class="range-row"><span class="range-interval" style="color:var(--bad)">无可行整微秒时刻</span>
      <span class="range-count">请查看下方超时控制帧诊断，调整参数后重新求解。</span></div>`;
  } else {
    result.feasible_ranges.forEach(([lo, hi]) => {
      const row = el("div", "range-row");
      const recInRange = result.recommended_t2_us != null &&
        result.recommended_t2_us >= lo && result.recommended_t2_us <= hi;
      row.innerHTML = `
        <span class="range-interval">[${lo}, ${hi}] µs</span>
        <span class="range-count">连续区间 · 共 ${hi - lo + 1} 个整微秒开窗时刻</span>
        <span class="range-actions">
          <button class="mini-btn" data-t="${lo}">演练起点 ${lo}</button>
          ${recInRange ? `<button class="mini-btn" data-t="${result.recommended_t2_us}">推荐 ${result.recommended_t2_us}</button>` : ""}
          <button class="mini-btn" data-t="${hi}">演练终点 ${hi}</button>
        </span>`;
      $$("button[data-t]", row).forEach(btn => {
        btn.addEventListener("click", () => {
          const t = Number(btn.dataset.t);
          $("#t2_us").value = t;
          runSimulation(t);
        });
      });
      list.appendChild(row);
    });
  }

  $("#feasible-note").textContent = result.opens_truncated
    ? `可行时刻超过 2000 个，页面只展示连续区间；可在左侧“手动试配开窗时刻”输入任意整数 t₂ 演练。`
    : `扫描范围 t₂ ∈ [${result.scan.t2_min}, ${result.scan.t2_max}] µs，步长 1 µs；点击区间按钮可查看该时刻的完整两跳时序与普通帧等待。`;
}

function markSelectedRange(t) {
  $$(".range-actions .mini-btn").forEach(b =>
    b.classList.toggle("active", Number(b.dataset.t) === t));
}

/* ---------------- 渲染：两跳链路 ---------------- */

function renderChain(sim) {
  $("#chain-card").hidden = false;
  const c = sim.chain;
  const h1 = c.hop1, h2 = c.hop2, b = c.between_hops;

  const sentPill = (h, idx) => {
    if (idx === 2 && !h.received)
      return `<span class="pill bad">未收到（第一口未发出）</span>`;
    if (h.sent)
      return `<span class="pill ok">窗内已发出 ✓</span>`;
    return `<span class="pill bad">未发出（赶不上窗尾）</span>`;
  };

  const hopBlock = (h, idx) => {
    const actual = h.sent
      ? `${fmt(h.actual_tx_start_us)} – ${fmt(h.actual_tx_end_us)} µs`
      : (idx === 2 && !h.received ? "未收到，无发送" : "未发出，无发送");
    const slackOk = h.window_slack_us >= 0;
    return `
    <div class="hop-block ${h.sent ? "" : "hop-block-blocked"}">
      <h3>第${idx === 1 ? "一" : "二"}口 · ${idx === 1 ? "交换机 1 出口" : "交换机 2 出口"}</h3>
      <div class="hop-rate">速率 R${idx} = ${fmt(h.rate_mbps)} Mbps</div>
      <div class="hop-times">
        <div class="time-cell"><div class="k">控制窗 [起, 止] µs</div>
          <div class="v">${fmt(h.window_start_us, 0)} – ${fmt(h.window_end_us, 0)}</div></div>
        <div class="time-cell ctrl"><div class="k">控制帧实发 [起, 完] µs</div>
          <div class="v ${h.sent ? "" : "v-blocked"}">${actual}</div></div>
      </div>
      <div class="slack-row">
        ${sentPill(h, idx)}
        <span class="pill info">帧时长 ${fmt(h.control_duration_us)} µs</span>
        <span class="pill ${slackOk ? "ok" : "bad"}">窗余量 ${fmt(h.window_slack_us)} µs</span>
        ${idx === 2 && h.sent ? `<span class="pill ${h.meets_deadline ? "ok" : "bad"}">${h.meets_deadline ? "满足时限 ✓" : "超时限 ✘"}</span>
          <span class="pill info">时限余量 ${fmt(h.deadline_slack_us)} µs</span>` : ""}
      </div>
    </div>`;
  };

  $("#chain-flow").innerHTML = `
    ${hopBlock(h1, 1)}
    <div class="chain-arrow">
      <div class="arrow-line"></div>
      <div class="arrow-label">${h1.sent
        ? "控制帧第一口发全 → 存储转发<br>"
        : "第一口未发出，控制帧未进入下一跳<br>"}
        固定转发/传播 <span class="arrow-delay">${fmt(b.fwd_delay_us)} µs</span><br>
        第二口就绪 <span class="arrow-delay">${fmt(b.port2_ready_us)} µs</span>
        ${b.received ? "" : "（未收到）"}</div>
    </div>
    ${hopBlock(h2, 2)}`;

  // 检查项（按实发规则）
  const labels = {
    hop1_sent: "第一口控制帧在窗内发出",
    hop2_received: "第二口收到该控制帧",
    hop2_sent: "第二口控制帧在窗内发出",
    e2e_deadline_met: "端到端时限满足",
  };
  const checks = {
    hop1_sent: h1.sent,
    hop2_received: h2.received,
    hop2_sent: h2.sent,
    e2e_deadline_met: h2.sent && h2.meets_deadline,
  };
  $("#chain-checks").innerHTML = Object.entries(labels).map(([k, label]) =>
    `<span class="check-item ${checks[k] ? "pass" : "fail"}">
       <span class="check-icon">${checks[k] ? "✓" : "✕"}</span>${label}</span>`).join("");

  renderTrialDetail(sim);
  renderChainStrip(c);
}

/* 同一轮试算的起止与超限量（默认折叠，供网管核对模型数值）。 */
function renderTrialDetail(sim) {
  const c = sim.chain;
  const h1 = c.hop1, h2 = c.hop2, f = sim.failure;
  const rows = [
    ["第一口试算发送", `${fmt(h1.control_tx_start_us)} – ${fmt(h1.control_tx_end_us)} µs`,
      `${h1.fits_window ? "窗内" : "超窗 " + fmt(h1.control_tx_end_us - h1.window_end_us) + " µs"}`],
    ["第二口试算发送", h2.received
      ? `${fmt(h2.control_tx_start_us)} – ${fmt(h2.control_tx_end_us)} µs`
      : "未收到该控制帧",
      h2.received
        ? `${h2.fits_window ? "窗内" : "超窗 " + fmt(h2.control_tx_end_us - h2.window_end_us) + " µs"}；` +
          `相对时限 ${h2.meets_deadline ? "余 " + fmt(h2.deadline_slack_us) : "超 " + fmt(-h2.deadline_slack_us)} µs`
        : "—"],
    ["试算端到端完成", h1.sent && h2.received
      ? `${fmt(c.e2e_completion_us)} µs / 时限 ${fmt(c.e2e_deadline_us)} µs`
      : "—（控制帧未进入下一跳）",
      h1.sent && h2.received
        ? `${c.e2e_slack_us >= 0 ? "余 " + fmt(c.e2e_slack_us) : "超 " + fmt(-c.e2e_slack_us)} µs`
        : "—"],
  ];
  if (f) {
    if (f.window_overrun_us) rows.push(["试算超窗量", `+${fmt(f.window_overrun_us)} µs`, ""]);
    if (f.deadline_overrun_us) rows.push(["试算超时限量", `+${fmt(f.deadline_overrun_us)} µs`, ""]);
  }
  $("#trial-detail-body").innerHTML = `
    <div class="table-wrap">
      <table class="data trial-table">
        <thead><tr><th>项目</th><th>试算区间 / 数值</th><th>判定</th></tr></thead>
        <tbody>${rows.map(([k, v, n]) => `<tr><td class="note-cell">${escapeHtml(k)}</td>
          <td>${escapeHtml(v)}</td><td class="note-cell">${escapeHtml(n)}</td></tr>`).join("")}</tbody>
      </table>
    </div>
    <p class="hint">试算值是模型按到达与窗沿求得的发送起止；实发时序中，赶不上本口窗尾的控制帧不发出。
    未发出/未收到不改变普通帧的原有排队规则（普通帧仍只在控制窗外发送）。</p>`;
}

/* 实发时序条：只绘制真正发出的控制帧；未发出/未收到只画控制窗与限位。 */
function renderChainStrip(c) {
  const rawMax = Math.max(c.period_us, c.e2e_deadline_us,
    c.hop1.window_end_us, c.hop2.window_end_us,
    ...(c.hop1.actual_tx_end_us != null ? [c.hop1.actual_tx_end_us] : []),
    ...(c.hop2.actual_tx_end_us != null ? [c.hop2.actual_tx_end_us] : []));
  const { max: axisMax, step } = niceAxisMax(rawMax);
  const pct = t => (Number(t) / axisMax) * 100;

  const lane = (h, idx, withDeadline) => {
    const label = idx === 2 && !h.received
      ? "未收到"
      : (h.sent ? "已发出" : "未发出");
    const marker = h.sent ? "" :
      `<span class="strip-blocked" style="left:${Math.min(pct(h.window_end_us), 99)}%">${label}</span>`;
    const bar = h.sent
      ? `<div class="strip-ctrl" style="left:${pct(h.actual_tx_start_us)}%;width:${Math.max(pct(h.actual_tx_end_us) - pct(h.actual_tx_start_us), 0.6)}%"
             title="实发 ${fmt(h.actual_tx_start_us)} → ${fmt(h.actual_tx_end_us)} µs"></div>`
      : "";
    return `
    <div class="strip-lane">
      <div class="strip-label">CTRL@P${idx}<br><span style="font-weight:400">${idx === 1 ? "第一口" : "第二口"}</span></div>
      <div class="strip-track ${h.sent ? "" : "strip-track-blocked"}">
        <div class="strip-window" style="left:${pct(h.window_start_us)}%;width:${Math.max(pct(h.window_end_us) - pct(h.window_start_us), 0.4)}%">
          ${pct(h.window_end_us) - pct(h.window_start_us) > 7 ? `窗 ${fmt(h.window_start_us, 0)}–${fmt(h.window_end_us, 0)}` : ""}
        </div>
        ${bar}${marker}
        ${withDeadline ? `<div class="gantt-deadline" style="left:${pct(c.e2e_deadline_us)}%"
             title="端到端时限 D=${fmt(c.e2e_deadline_us)} µs"><span class="gd-label">D=${fmt(c.e2e_deadline_us)}</span></div>` : ""}
      </div>
    </div>`;
  };

  const ticks = [];
  for (let t = 0; t <= axisMax + 1e-9; t += step) {
    ticks.push(`<span class="strip-tick" style="left:${pct(t)}%">${fmt(t, 0)}</span>`);
  }
  $("#chain-strip").innerHTML =
    lane(c.hop1, 1, false) + lane(c.hop2, 2, true) +
    `<div class="strip-axis">${ticks.join("")}</div>`;
}

/* ---------------- 渲染：甘特图 ---------------- */

function renderGantts(sim) {
  $("#gantt-card").hidden = false;
  const rawMax = Math.max(
    sim.chain.period_us, sim.chain.e2e_deadline_us,
    ...sim.ports.flatMap(p => [p.window.end_us, p.control.tx_end_us,
      ...p.ordinary.filter(o => o.end_us != null).map(o => o.end_us)]));
  const { max: axisMax, step } = niceAxisMax(rawMax);

  const wrap = $("#gantts");
  wrap.innerHTML = "";

  sim.ports.forEach((port, pi) => {
    const block = el("div", "gantt-port");
    block.innerHTML = `
      <div class="gantt-port-title">
        第${port.port === 1 ? "一" : "二"}口时序
        <span class="gp-rate">R=${fmt(port.rate_mbps)} Mbps ｜ 控制窗 [${port.window.start_us}, ${port.window.end_us}] µs（宽 ${port.window.width_us}）</span>
      </div>`;

    const axis = el("div", "gantt-axis");
    const ticks = [];
    for (let t = 0; t <= axisMax + 1e-9; t += step) {
      ticks.push(`<span class="gantt-tick" style="left:${(t / axisMax) * 100}%">${fmt(t, 0)}</span>`);
    }
    axis.innerHTML = ticks.join("");

    const trackWrap = el("div", "gantt-track-wrap");
    const label = el("div", "gantt-lane-label", `时间轴<br>µs`);
    const track = el("div", "gantt-track");
    track.style.setProperty("--tick-step", `${(step / axisMax) * 100}%`);

    // 网格线
    for (let t = 0; t <= axisMax + 1e-9; t += step) {
      const gl = el("div", "gantt-gridline");
      gl.style.left = `${(t / axisMax) * 100}%`;
      track.appendChild(gl);
    }

    // 控制窗底带
    const w = port.window;
    const wpct = ((w.end_us - w.start_us) / axisMax) * 100;
    const winBand = el("div", "gantt-window");
    winBand.style.left = `${(w.start_us / axisMax) * 100}%`;
    winBand.style.width = `${Math.max(wpct, 0.3)}%`;
    winBand.title = `控制窗 [${w.start_us}, ${w.end_us}] µs`;
    if (wpct > 7) winBand.innerHTML = `<span class="gw-label">控制窗 ${fmt(w.start_us, 0)}–${fmt(w.end_us, 0)}</span>`;
    track.appendChild(winBand);

    // 时限线（第二口）
    if (port.port === 2) {
      const d = sim.chain.e2e_deadline_us;
      const dl = el("div", "gantt-deadline");
      dl.style.left = `${(d / axisMax) * 100}%`;
      dl.title = `端到端时限 D = ${fmt(d)} µs`;
      dl.innerHTML = `<span class="gd-label">D=${fmt(d)}</span>`;
      track.appendChild(dl);
    }

    // 控制帧条：只画实发；未发出/未收到由底带上的标记说明。
    const ctrl = port.control;
    if (ctrl.sent) {
      const cb = el("div", "gantt-bar gantt-control-bar");
      cb.style.left = `${(ctrl.actual_tx_start_us / axisMax) * 100}%`;
      cb.style.width = `${Math.max(((ctrl.actual_tx_end_us - ctrl.actual_tx_start_us) / axisMax) * 100, 0.5)}%`;
      cb.title = `${ctrl.id} 控制帧 ${ctrl.length_bytes}B @ ${fmt(ctrl.rate_mbps)}Mbps\n` +
        `实发 ${ctrl.actual_tx_start_us} → ${ctrl.actual_tx_end_us} µs（时长 ${fmt(ctrl.duration_us)}）\n` +
        `窗内余量 ${fmt(ctrl.window_slack_us)} µs`;
      cb.innerHTML = `<span class="bar-text">CTRL</span>`;
      track.appendChild(cb);
    } else {
      const mark = el("div", "gantt-blocked-mark");
      mark.style.left = `${Math.min((ctrl.window_end_us / axisMax) * 100, 98)}%`;
      mark.textContent = ctrl.status === "not_received"
        ? `${ctrl.id} 未收到` : `${ctrl.id} 未发出`;
      mark.title = ctrl.status === "not_received"
        ? "第一口未发出控制帧，第二口未收到，本口没有控制帧实发区间"
        : `控制帧若照试算发出，到 ${ctrl.tx_end_us} µs 才发完，超过本口窗尾 ${ctrl.window_end_us} µs，按规则不发出`;
      track.appendChild(mark);
    }

    // 普通帧条
    port.ordinary.forEach((o, oi) => {
      if (o.status !== "sent") return;
      const bar = el("div", "gantt-bar gantt-ordinary-bar");
      const color = PALETTE[oi % PALETTE.length];
      bar.style.background = `linear-gradient(180deg, ${color}, ${color}cc)`;
      bar.style.left = `${(o.start_us / axisMax) * 100}%`;
      bar.style.width = `${Math.max(((o.end_us - o.start_us) / axisMax) * 100, 0.4)}%`;
      bar.title = `${o.id}（${o.length_bytes}B，${o.tag}）\n到达 ${o.arrival_us} → 发送 ${o.start_us} → 发完 ${o.end_us} µs\n等待 ${fmt(o.wait_us)} µs`;
      if ((o.end_us - o.start_us) / axisMax > 0.012)
        bar.innerHTML = `<span class="bar-text">${o.id}</span>`;
      track.appendChild(bar);
    });

    trackWrap.appendChild(label);
    trackWrap.appendChild(track);
    block.appendChild(axis);
    block.appendChild(trackWrap);

    const deferred = port.ordinary.filter(o => o.status === "deferred");
    if (deferred.length) {
      block.appendChild(el("div", "gantt-note",
        `⚠ ${deferred.length} 个普通帧本周期未能在窗外完整发送，顺延下一周期：${deferred.map(o => o.id).join("、")}（详见下表）。`));
    }
    wrap.appendChild(block);
  });
}

/* ---------------- 渲染：普通帧表 ---------------- */

function waitClass(w) {
  if (w === null || w === undefined) return "";
  if (w >= 100) return "wait-high";
  if (w >= 40) return "wait-mid";
  return "";
}

function renderTables(sim) {
  $("#tables-card").hidden = false;
  const host = $("#ordinary-tables");
  host.innerHTML = "";
  sim.ports.forEach(port => {
    const block = el("div", "port-table-block");
    const s = port.ordinary_stats;
    block.innerHTML = `
      <h3 class="port-table-title">第${port.port === 1 ? "一" : "二"}口普通帧等待
        <span class="badge" style="background:var(--panel-2);color:var(--ink);border-color:var(--line)">
          已发 ${s.sent}/${s.total} ｜ 顺延 ${s.deferred} ｜ 最大等待 ${fmt(s.max_wait_us)} µs ｜ 平均 ${fmt(s.avg_wait_us)} µs
        </span>
      </h3>
      <div class="table-wrap">
        <table class="data">
          <thead><tr>
            <th>帧</th><th>到达 (µs)</th><th>帧长 (B)</th><th>时长 (µs)</th>
            <th>开始发送 (µs)</th><th>发完 (µs)</th><th>等待时间 (µs)</th><th>状态 / 说明</th>
          </tr></thead>
          <tbody>
            ${port.ordinary.map(o => `
              <tr>
                <td><b>${escapeHtml(o.id)}</b><br><span style="color:var(--ink-soft);font-family:inherit;font-size:11px">${escapeHtml(o.tag || "")}</span></td>
                <td>${fmt(o.arrival_us, 0)}</td>
                <td>${o.length_bytes}</td>
                <td>${fmt(o.duration_us)}</td>
                <td>${o.start_us === null ? "—" : fmt(o.start_us)}</td>
                <td>${o.end_us === null ? "—" : fmt(o.end_us)}</td>
                <td class="${waitClass(o.wait_us)}">${o.wait_us === null ? "—" : fmt(o.wait_us)}</td>
                <td class="note-cell">
                  <span class="status-tag ${o.status === "sent" ? "status-sent" : "status-deferred"}">
                    ${o.status === "sent" ? "已发送" : "顺延"}</span>
                  ${escapeHtml(o.note || "")}
                </td>
              </tr>`).join("")}
          </tbody>
        </table>
      </div>
      <div class="stats-line">
        <span>等待时间 = 帧开始发送时刻 − 到达时刻（含排队与窗前保护带等待）。</span>
      </div>`;
    host.appendChild(block);
  });
}

/* ---------------- 渲染：内置流量 ---------------- */

function renderCatalog(traffic) {
  const host = $("#traffic-catalog");
  const portCols = Object.entries(traffic.ports).map(([port, frames]) => `
    <div class="catalog-col">
      <h3>第${port === "1" ? "一" : "二"}口内置普通帧（${frames.length} 帧，长短不一）</h3>
      <div class="table-wrap">
        <table class="catalog-table">
          <thead><tr><th>ID</th><th>到达 µs</th><th>帧长 B</th><th>类型</th></tr></thead>
          <tbody>${frames.map(f => `<tr><td>${f.id}</td><td>${f.arrival_us}</td><td>${f.length_bytes}</td><td style="font-family:inherit;text-align:left">${escapeHtml(f.tag)}</td></tr>`).join("")}</tbody>
        </table>
      </div>
    </div>`).join("");

  host.innerHTML = `
    <div style="grid-column:1/-1">
      <div class="catalog-control">
        内置周期控制帧 <b>${escapeHtml(traffic.control.id)}</b>：
        <b>${traffic.control.length_bytes} B</b>，每个共同周期一条；${escapeHtml(traffic.control.note)}
      </div>
    </div>
    ${portCols}
    <div class="catalog-col" style="grid-column:1/-1">
      <h3>调度规则（试配引擎严格执行）</h3>
      <ul class="catalog-rules">${traffic.rules.map(r => `<li>${escapeHtml(r)}</li>`).join("")}</ul>
    </div>`;
}

/* ---------------- 主流程 ---------------- */

function renderSimulation(sim, solveInfo) {
  selectedT2 = sim.t2_us;
  renderBanner(sim);
  renderDiagnosis(sim.failure);
  renderChain(sim);
  renderGantts(sim);
  renderTables(sim);
  markSelectedRange(sim.t2_us);
}

async function doSolve() {
  clearFormError();
  const btn = $("#btn-solve");
  setBusy(btn, true);
  btn.dataset.busy = "求解扫描中…";
  try {
    const body = collectConfig();
    const data = await postJSON("/api/solve", body);
    lastSolve = data.result;
    renderFeasible(lastSolve);
    const msgHost = $("#messages");
    msgHost.innerHTML = lastSolve.messages.map((m, i) =>
      `<div class="msg ${!lastSolve.feasible_count || !lastSolve.hop1_window_ok ? (i === lastSolve.messages.length - 1 ? "bad" : "warn") : ""}">${escapeHtml(m)}</div>`).join("");
    renderSimulation(lastSolve.rehearsal, lastSolve);
    if (lastSolve.feasible_count > 0) {
      $("#t2_us").value = lastSolve.recommended_t2_us;
      showToast(`求解完成：${lastSolve.feasible_count} 个可行时刻，推荐 t₂=${lastSolve.recommended_t2_us} µs`, false);
    } else {
      showToast("无可行开窗时刻，已定位超时控制帧", false);
    }
  } catch (e) {
    showFormError(e.message, e.field);
    showToast(e.message);
  } finally {
    setBusy(btn, false);
  }
}

async function runSimulation(t2) {
  clearFormError();
  const btn = $("#btn-simulate");
  setBusy(btn, true);
  btn.dataset.busy = "演练中…";
  try {
    const body = collectConfig();
    body.t2_us = t2;
    const data = await postJSON("/api/simulate", body);
    const sim = data.simulation;
    renderSimulation(sim, lastSolve);
    if (sim.feasible) showToast(`t₂=${t2} µs 演练通过：两跳控制帧均在窗内且满足时限`, false);
    else showToast(`t₂=${t2} µs 演练未通过：${sim.failure && sim.failure.frame_id} 超时`);
  } catch (e) {
    showFormError(e.message, e.field);
    showToast(e.message);
  } finally {
    setBusy(btn, false);
  }
}

async function doManualSimulate() {
  const raw = $("#t2_us").value.trim();
  if (raw === "") { doSolve(); return; }
  const t = Number(raw);
  if (!Number.isInteger(t) || t < 0) {
    showFormError("t₂ 必须是非负整数微秒", "t2_us");
    return;
  }
  await runSimulation(t);
}

/* ---------------- 初始化 ---------------- */

async function checkHealth() {
  try {
    const r = await fetch("/api/health");
    if (r.ok) {
      $("#health-dot").className = "dot dot-ok";
      $("#health-text").textContent = "服务正常";
    } else throw new Error();
  } catch (_) {
    $("#health-dot").className = "dot dot-bad";
    $("#health-text").textContent = "服务不可达";
  }
}

async function init() {
  $("#trial-form").addEventListener("submit", e => { e.preventDefault(); doSolve(); });
  $("#btn-simulate").addEventListener("click", doManualSimulate);
  $("#btn-reset").addEventListener("click", async () => {
    if (defaults) fillForm(defaults.config);
    $("#t2_us").value = "";
    clearFormError();
    await doSolve();
  });
  $("#t2_us").addEventListener("keydown", e => {
    if (e.key === "Enter") { e.preventDefault(); doManualSimulate(); }
  });

  checkHealth();
  try {
    const data = await fetch("/api/defaults").then(r => r.json());
    defaults = data;
    fillForm(data.config);
    renderCatalog(data.traffic);
  } catch (e) {
    $("#traffic-catalog").innerHTML = `<p class="hint">内置流量目录加载失败：${escapeHtml(e.message)}</p>`;
  }
  await doSolve();
}

document.addEventListener("DOMContentLoaded", init);
