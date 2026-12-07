/* 前端运行时冒烟测试（jsdom）：加载真实页面与 app.js，对接运行中的服务。
 *
 * 前置：服务已在 http://127.0.0.1:8000 运行（gunicorn/flask）。
 * 运行：node scripts/frontend_smoke.js
 * jsdom 安装在隔离目录 /tmp/jsdom-smoke，通过绝对路径 require。
 */
"use strict";

const fs = require("fs");
const path = require("path");
const http = require("http");

const { JSDOM } = require("/tmp/jsdom-smoke/node_modules/jsdom");

const BASE = process.env.BASE_URL || "http://127.0.0.1:8000";
const APP_JS = fs.readFileSync(
  path.join(__dirname, "..", "app", "static", "js", "app.js"), "utf8");

const failures = [];
function check(name, cond, detail = "") {
  console.log(`[${cond ? "PASS" : "FAIL"}] ${name} ${detail}`);
  if (!cond) failures.push(name);
}

function fetchText(url) {
  return new Promise((resolve, reject) => {
    http.get(url, res => {
      let data = "";
      res.on("data", c => (data += c));
      res.on("end", () => resolve(data));
    }).on("error", reject);
  });
}

const sleep = ms => new Promise(r => setTimeout(r, ms));
async function waitFor(fn, timeout = 20000, label = "condition") {
  const start = Date.now();
  while (Date.now() - start < timeout) {
    try { if (fn()) return true; } catch (_) {}
    await sleep(120);
  }
  throw new Error(`等待超时: ${label}`);
}

async function main() {
  const html = await fetchText(BASE + "/");
  // 把外部 app.js 换成内联，避免 jsdom 资源加载差异。
  // 注意：必须用替换函数，否则 APP_JS 里的 $$ / ${} 会被 replace 当作特殊模式。
  const inlined = html.replace(
    /<script src="[^"]*app\.js"><\/script>/,
    () => `<script>${APP_JS}<\/script>`);
  if (inlined === html) throw new Error("未在页面中找到 app.js 引用");

  const dom = new JSDOM(inlined, {
    runScripts: "dangerously",
    pretendToBeVisual: true,
    beforeParse(window) {
      // app.js 里用相对路径 fetch；jsdom 窗口没有可用的网络实现，
      // 这里把 window.fetch 接到 Node 全局 fetch 并补成绝对 URL。
      window.fetch = (url, opts) =>
        globalThis.fetch(new URL(url, BASE).href, opts);
      window.scrollTo = () => {};
    },
  });
  const { window } = dom;
  const document = window.document;

  // 1) 初始自动求解完成
  await waitFor(() => {
    const b = document.querySelector("#verdict-banner");
    return b && b.classList.contains("banner-ok");
  }, 25000, "默认求解横幅变绿");
  await sleep(300);

  const bannerText = document.querySelector("#verdict-banner").textContent;
  check("初始自动求解成功横幅含 t₂=190", bannerText.includes("190"),
        bannerText.replace(/\s+/g, " ").slice(0, 160));
  check("表单已回填默认周期 1000",
        document.querySelector("#period_us").value === "1000");
  check("求解后 t2 输入框回填推荐 190",
        document.querySelector("#t2_us").value === "190");
  check("可行区间卡片显示 [143, 239]",
        document.querySelector("#feasible-ranges").textContent.includes("[143, 239]"));
  check("区间按钮 3 个（起点/推荐/终点）",
        document.querySelectorAll("#feasible-ranges .mini-btn").length === 3,
        `actual=${document.querySelectorAll("#feasible-ranges .mini-btn").length}`);
  check("链路 4 项检查全部 PASS",
        document.querySelectorAll("#chain-checks .check-item.pass").length === 4,
        `pass=${document.querySelectorAll("#chain-checks .check-item.pass").length}`);
  check("甘特图控制条 2 条",
        document.querySelectorAll(".gantt-control-bar").length === 2);
  check("甘特图普通帧条 25 条（12+13）",
        document.querySelectorAll(".gantt-ordinary-bar").length === 25,
        `actual=${document.querySelectorAll(".gantt-ordinary-bar").length}`);
  check("普通帧明细表 25 行",
        document.querySelectorAll("table.data:not(.trial-table) tbody tr").length === 25,
        `actual=${document.querySelectorAll("table.data:not(.trial-table) tbody tr").length}`);
  check("内置流量目录 25 帧",
        document.querySelectorAll(".catalog-table tbody tr").length === 25);
  check("保护带事件已渲染（O1-04 等待 90）",
        document.querySelector("#ordinary-tables").textContent.includes("O1-04")
        && document.querySelector("#ordinary-tables").textContent.includes("90"));
  check("健康状态灯正常",
        document.querySelector("#health-text").textContent === "服务正常",
        document.querySelector("#health-text").textContent);

  // 2) 手动演练边界时刻 t2=142 → 诊断卡点名 CTRL@P2 / 0.48us
  document.querySelector("#t2_us").value = "142";
  document.querySelector("#btn-simulate").click();
  await waitFor(() => {
    const card = document.querySelector("#diagnosis-card");
    return card && !card.hidden && card.textContent.includes("CTRL@P2");
  }, 15000, "t2=142 诊断卡出现");
  await sleep(200);
  const diag = document.querySelector("#diagnosis-card").textContent
    .replace(/\s+/g, " ");
  check("t2=142 诊断点名 CTRL@P2", diag.includes("CTRL@P2"));
  check("t2=142 诊断给出超窗 0.48 µs", diag.includes("0.48"),
        diag.slice(0, 220));
  check("失败横幅变红",
        document.querySelector("#verdict-banner").classList.contains("banner-bad"));
  check("t2=142 横幅说明第二口未发出",
        document.querySelector("#verdict-banner").textContent.includes("未发出"),
        document.querySelector("#verdict-banner").textContent
          .replace(/\s+/g, " ").slice(0, 160));
  check("t2=142 两跳条未画第二口控制帧实发条",
        document.querySelectorAll(".strip-ctrl").length === 1,
        `strip-ctrl=${document.querySelectorAll(".strip-ctrl").length}`);
  check("t2=142 实发序条标出第二口未发出",
        document.querySelector("#chain-strip").textContent.includes("未发出"),
        document.querySelector("#chain-strip").textContent
          .replace(/\s+/g, " ").slice(0, 160));
  check("t2=142 甘特图仅 1 条控制帧实发条",
        document.querySelectorAll(".gantt-control-bar").length === 1,
        `gantt-control-bar=${document.querySelectorAll(".gantt-control-bar").length}`);
  check("t2=142 甘特图标出 CTRL@P2 未发出",
        document.querySelector("#gantts").textContent.includes("未发出"));
  check("试算明细折叠区已渲染",
        !!document.querySelector("#trial-detail")
        && document.querySelector("#trial-detail-body").textContent.includes("试算"));
  check("试算明细默认折叠",
        !document.querySelector("#trial-detail").open);

  // 3) 点击区间终点按钮 t=239 → 恢复成功
  const endBtn = document.querySelector('#feasible-ranges .mini-btn[data-t="239"]');
  check("存在终点按钮 data-t=239", !!endBtn);
  endBtn.click();
  await waitFor(() =>
    document.querySelector("#verdict-banner").classList.contains("banner-ok")
    && document.querySelector("#verdict-banner").textContent.includes("239"),
    15000, "点击 239 后成功");
  check("点击区间终点后横幅显示 t₂=239",
        document.querySelector("#verdict-banner").textContent.includes("239"));
  check("选中按钮高亮",
        !!document.querySelector('.range-actions .mini-btn.active[data-t="239"]'));

  // 4) 帧已发完但迟到：t2=240 → 黄色横幅、两跳实发条都在
  document.querySelector("#t2_us").value = "240";
  document.querySelector("#btn-simulate").click();
  await waitFor(() =>
    document.querySelector("#verdict-banner").classList.contains("banner-warn")
    && document.querySelector("#verdict-banner").textContent.includes("迟到"),
    15000, "t2=240 迟到横幅");
  await sleep(150);
  check("t2=240 横幅为黄色“迟到”态",
        document.querySelector("#verdict-banner").classList.contains("banner-warn"),
        document.querySelector("#verdict-banner").textContent
          .replace(/\s+/g, " ").slice(0, 160));
  check("t2=240 两跳控制帧实发条都在（strip=2）",
        document.querySelectorAll(".strip-ctrl").length === 2,
        `strip-ctrl=${document.querySelectorAll(".strip-ctrl").length}`);
  check("t2=240 甘特图控制帧实发条 2 条",
        document.querySelectorAll(".gantt-control-bar").length === 2);
  check("t2=240 诊断卡报端到端超时",
        document.querySelector("#diagnosis-card").textContent.includes("超过端到端时限")
        || document.querySelector("#diagnosis-card").textContent.includes("超时限"));

  // 5) 第一口拦帧：W₁=8 → 第二口标为未收到、无实发条
  document.querySelector("#w1_width_us").value = "8";
  document.querySelector("#t2_us").value = "190";
  document.querySelector("#btn-simulate").click();
  await waitFor(() => {
    const d = document.querySelector("#diagnosis-card");
    return d && !d.hidden && d.textContent.includes("CTRL@P1");
  }, 15000, "第一口拦帧诊断");
  await sleep(150);
  check("第一口拦帧诊断点名 CTRL@P1",
        document.querySelector("#diagnosis-card").textContent.includes("CTRL@P1"));
  check("第一口拦帧横幅说明第二口未收到",
        document.querySelector("#verdict-banner").textContent.includes("未收到"),
        document.querySelector("#verdict-banner").textContent
          .replace(/\s+/g, " ").slice(0, 160));
  check("第一口拦帧无任何控制帧实发条",
        document.querySelectorAll(".strip-ctrl").length === 0
        && document.querySelectorAll(".gantt-control-bar").length === 0,
        `strip=${document.querySelectorAll(".strip-ctrl").length} `
        + `gantt=${document.querySelectorAll(".gantt-control-bar").length}`);
  check("第一口拦帧实发条标出第二口未收到",
        document.querySelector("#chain-strip").textContent.includes("未收到"));
  document.querySelector("#w1_width_us").value = "40";

  // 6) 提交越界参数（period=0）→ 表单错误提示。
  //    注：type=number 输入在 jsdom/浏览器中赋 "abc" 会被值清洗为空串，
  //    非整数解析路径已由 tests/test_engine.py 与 HTTP 测试覆盖。
  document.querySelector("#period_us").value = "0";
  document.querySelector("#btn-solve").click();
  await waitFor(() => {
    const box = document.querySelector("#form-error");
    return box && !box.hidden && box.textContent.length > 0;
  }, 8000, "表单错误提示出现");
  check("越界周期显示表单错误",
        document.querySelector("#form-error").textContent.includes("周期"),
        document.querySelector("#form-error").textContent);

  console.log("=" .repeat(78));
  if (failures.length) {
    console.log(`FRONTEND_SMOKE_FAIL：${failures.length} 项失败：${failures.join("；")}`);
    process.exit(1);
  }
  console.log("FRONTEND_SMOKE_OK：jsdom 前端运行时冒烟全部通过。");
  window.close();
  process.exit(0);
}

main().catch(e => { console.error("SMOKE_ERROR", e); process.exit(2); });
