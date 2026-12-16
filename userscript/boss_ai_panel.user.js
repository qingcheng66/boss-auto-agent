// ==UserScript==
// @name         BOSS AI 选岗工作台 v2.0（Prompt驱动 · 批量提速 · 本地免费模型）
// @namespace    boss-auto-agent-local
// @version      2.0.0
// @description  完整交互式 AI 选岗工作台：纯自然语言 Prompt 驱动大模型筛选、批量卡片预筛提速 5 倍、支持右侧可调宽抽屉 / 居中大屏双形态切换（Alt+B 快捷收起）。
// @author       Local
// @match        *://www.zhipin.com/web/geek/*
// @grant        GM_xmlhttpRequest
// @connect      127.0.0.1
// @connect      localhost
// @run-at       document-idle
// ==/UserScript==

(function () {
  "use strict";

  const API_BASE = "http://127.0.0.1:18765";
  let serverOnline = false;
  let serverInfo = null;
  let settingsLoaded = false;

  let isRunning = false;
  let isDryRun = false; // 由面板分段开关控制，首次连接读取用户上次偏好（默认 false 或记忆值）
  try {
    const savedMode = localStorage.getItem("bl2_dry_run");
    isDryRun = savedMode === null ? true : savedMode === "true";
  } catch (_) {
    isDryRun = true;
  }

  let layoutMode = "window"; // 'window' | 'pill'
  try {
    layoutMode = localStorage.getItem("bl2_layout_v2") || "window";
    if (!["window", "pill"].includes(layoutMode)) layoutMode = "window";
  } catch (_) {}

  let winBox = { left: null, top: 76, right: 24, width: 490, height: 600, expanded: false };
  try {
    const savedBox = JSON.parse(localStorage.getItem("bl2_win_box") || "null");
    if (savedBox && typeof savedBox === "object") {
      winBox = { ...winBox, ...savedBox };
    }
  } catch (_) {}

  let activeTab = "monitor"; // 'monitor' | 'prompt' | 'speed' | 'records'
  let logFilter = "all";     // 'all' | 'ok' | 'ai' | 'skip'
  let scannedCount = 0;
  let seenKeys = new Set();
  let nextBreakAt = 20;

  const CAPTCHA_KWS = ["安全验证", "滑动验证", "请完成验证", "异常访问", "操作过于频繁", "账号存在异常"];
  const LIMIT_KWS = ["今日沟通人数已达上限", "沟通人数已达上限", "今日打招呼已达上限", "已达今日上限"];

  const PROMPT_CHIPS = [
    { label: "+ 应届 / 1-3年", text: "\n- 经验要求：仅限在校/应届、经验不限或1-3年，拒绝死卡3年以上资深经验的岗位；" },
    { label: "+ 拒绝外包/驻场/OD", text: "\n- 明确拒绝：外包、驻场、劳务派遣、人力外包及华为OD性质岗位；" },
    { label: "+ 拒绝销售/主播/客服", text: "\n- 明确拒绝：销售、带货主播、客服、BD商务、运营投放、电销、招生顾问；" },
    { label: "+ Java/Python后端", text: "\n- 重点关注：Java后端、Python开发、SpringBoot微服务、全栈开发相关技术岗；" },
    { label: "+ 数据开发/ETL", text: "\n- 重点关注：数据开发、ETL工程师、数仓、SQL/Hive/Spark/Flink 数据工程岗；" },
    { label: "+ AI大模型应用", text: "\n- 重点关注：AI应用开发、Agent开发、RAG、大模型工程落地相关研发岗；" },
    { label: "+ 薪资 ≥ 10K", text: "\n- 薪资要求：月薪范围上限建议不低于 10K（日薪转正或极优质团队可酌情放宽）；" },
    { label: "+ 拒绝转行培训贷", text: "\n- 严厉排除：任何招收零基础学徒、收费实训、招转培性质的伪招聘岗位；" },
  ];

  function apiRequest(method, path, body = null, timeout = 65000) {
    return new Promise((resolve, reject) => {
      GM_xmlhttpRequest({
        method,
        url: API_BASE + path,
        headers: { "Content-Type": "application/json" },
        data: body ? JSON.stringify(body) : undefined,
        timeout,
        onload: (res) => {
          try {
            resolve(JSON.parse(res.responseText));
          } catch (_) {
            reject(new Error("Invalid JSON"));
          }
        },
        onerror: () => reject(new Error("offline")),
        ontimeout: () => reject(new Error("timeout")),
      });
    });
  }

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const randRange = (lo, hi) => lo + Math.random() * (hi - lo);

  // ==================== 样式系统 ====================
  function injectStyles() {
    if (document.getElementById("bl2-studio-style")) return;
    const style = document.createElement("style");
    style.id = "bl2-studio-style";
    style.textContent = `
      #bl2-root {
        position: fixed; z-index: 99999;
        background: rgba(255, 255, 255, 0.96);
        backdrop-filter: blur(20px); -webkit-backdrop-filter: blur(20px);
        color: #0f172a;
        font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
        display: none; flex-direction: column;
        border-radius: 18px;
        border: 1px solid rgba(15, 23, 42, 0.10);
        box-shadow: 0 22px 60px rgba(15, 23, 42, 0.18), 0 4px 16px rgba(15, 23, 42, 0.08);
        overflow: hidden;
      }
      #bl2-root * { box-sizing: border-box; }
      #bl2-root.is-dragging { transition: none !important; user-select: none; opacity: 0.96; }

      /* 右下角自由缩放手柄 */
      #bl2-resizer {
        position: absolute; right: 0; bottom: 0; width: 18px; height: 18px;
        cursor: nwse-resize; z-index: 20;
        background: linear-gradient(135deg, transparent 50%, rgba(0, 190, 189, 0.45) 50%);
        border-bottom-right-radius: 16px;
      }
      #bl2-resizer:hover {
        background: linear-gradient(135deg, transparent 45%, #00bebd 45%);
      }

      /* 可自由拖拽的迷你悬浮胶囊 */
      #bl2-pill {
        position: fixed; right: 22px; top: 82px; z-index: 99999;
        display: none; align-items: center; gap: 10px;
        padding: 9px 15px; border-radius: 999px;
        background: rgba(15, 23, 42, 0.92); color: #fff;
        box-shadow: 0 10px 28px rgba(15, 23, 42, 0.25);
        cursor: grab; user-select: none;
        font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif;
      }
      #bl2-pill:active { cursor: grabbing; }
      .bl2-pulse {
        width: 9px; height: 9px; border-radius: 50%; background: #10b981;
        box-shadow: 0 0 0 3px rgba(16, 185, 129, 0.28);
      }
      .bl2-pulse.running {
        background: #38bdf8;
        animation: bl2pulse 1.4s infinite;
      }
      @keyframes bl2pulse {
        0% { box-shadow: 0 0 0 0 rgba(56, 189, 248, 0.6); }
        70% { box-shadow: 0 0 0 8px rgba(56, 189, 248, 0); }
        100% { box-shadow: 0 0 0 0 rgba(56, 189, 248, 0); }
      }

      /* 顶栏（拖拽区） */
      .bl2-topbar {
        padding: 13px 16px;
        background: linear-gradient(135deg, #f0fdfa 0%, #f8fafc 100%);
        border-bottom: 1px solid #e2e8f0;
        display: flex; align-items: center; justify-content: space-between; gap: 10px;
        flex-shrink: 0; cursor: grab; user-select: none;
      }
      .bl2-topbar:active { cursor: grabbing; }
      .bl2-brand { display: flex; align-items: center; gap: 10px; }
      .bl2-logo {
        width: 32px; height: 32px; border-radius: 10px;
        background: linear-gradient(135deg, #00bebd, #059669);
        color: #fff; font-weight: 800; font-size: 14px;
        display: flex; align-items: center; justify-content: center;
        box-shadow: 0 4px 10px rgba(0, 190, 189, 0.25);
      }
      .bl2-brand-title { font-size: 15px; font-weight: 700; color: #0f172a; line-height: 1.2; }
      .bl2-brand-sub { font-size: 11px; color: #64748b; margin-top: 2px; }
      .bl2-top-actions { display: flex; align-items: center; gap: 6px; }
      .bl2-icon-btn {
        padding: 6px 10px; border-radius: 8px; border: 1px solid #e2e8f0;
        background: #fff; color: #475569; font-size: 12px; font-weight: 600;
        cursor: pointer; transition: all .15s ease;
      }
      .bl2-icon-btn:hover { background: #f1f5f9; color: #0f172a; border-color: #cbd5e1; }

      /* 导航 Tabs */
      .bl2-tabs {
        display: flex; gap: 4px; padding: 8px 16px;
        background: #f8fafc; border-bottom: 1px solid #e2e8f0; flex-shrink: 0;
      }
      .bl2-tab {
        flex: 1; padding: 8px 6px; border-radius: 9px; border: none;
        background: transparent; color: #64748b; font-size: 12.5px; font-weight: 600;
        cursor: pointer; transition: all .15s ease; text-align: center; white-space: nowrap;
      }
      .bl2-tab:hover { color: #0f172a; background: rgba(15, 23, 42, 0.04); }
      .bl2-tab.active {
        background: #fff; color: #008f8e;
        box-shadow: 0 1px 4px rgba(15, 23, 42, 0.08);
      }

      /* 内容区 */
      .bl2-content {
        flex: 1; overflow-y: auto; padding: 16px 18px;
        display: flex; flex-direction: column; gap: 14px; min-height: 0;
      }
      .bl2-pane { display: none; flex-direction: column; gap: 14px; flex: 1; min-height: 0; }
      .bl2-pane.active { display: flex; }

      /* 指标卡网格 */
      .bl2-stats-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; }
      .bl2-stat-card {
        background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 12px;
        padding: 10px 8px; text-align: center;
      }
      .bl2-stat-label { font-size: 11px; color: #64748b; margin-bottom: 3px; }
      .bl2-stat-num { font-size: 16px; font-weight: 800; color: #0f172a; font-variant-numeric: tabular-nums; }
      .bl2-stat-num small { font-size: 11px; font-weight: 500; color: #94a3b8; }

      .bl2-progress {
        height: 6px; background: #e2e8f0; border-radius: 999px; overflow: hidden;
      }
      .bl2-progress-bar {
        height: 100%; width: 0%; border-radius: 999px;
        background: linear-gradient(90deg, #00bebd, #10b981); transition: width .3s ease;
      }

      /* Prompt 预览卡片 */
      .bl2-prompt-preview {
        background: #f0fdfa; border: 1px solid #ccfbf1; border-radius: 12px;
        padding: 10px 12px; cursor: pointer; transition: border-color .15s;
      }
      .bl2-prompt-preview:hover { border-color: #5eead4; }
      .bl2-pp-head {
        display: flex; justify-content: space-between; align-items: center;
        font-size: 12px; font-weight: 700; color: #0f766e; margin-bottom: 4px;
      }
      .bl2-pp-body {
        font-size: 12px; color: #334155; line-height: 1.45;
        display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
      }

      /* 模式分段切换 + 主控按钮栏 */
      .bl2-seg {
        display: grid; grid-template-columns: 1fr 1fr; gap: 6px;
        background: #f1f5f9; padding: 4px; border-radius: 11px;
      }
      .bl2-seg-btn {
        padding: 7px 10px; border: none; border-radius: 8px;
        background: transparent; color: #64748b; font-size: 12.5px; font-weight: 600;
        cursor: pointer; transition: all .15s ease;
      }
      .bl2-seg-btn.active-dry { background: #fff; color: #b45309; box-shadow: 0 1px 3px rgba(0,0,0,.08); }
      .bl2-seg-btn.active-live { background: #fff; color: #047857; box-shadow: 0 1px 3px rgba(0,0,0,.08); }

      .bl2-ctrl-row { display: flex; gap: 10px; }
      #bl2-run-btn {
        flex: 1; padding: 11px 16px; border: none; border-radius: 12px;
        background: linear-gradient(135deg, #00bebd, #059669);
        color: #fff; font-size: 14px; font-weight: 700; cursor: pointer;
        box-shadow: 0 6px 16px rgba(0, 190, 189, 0.28);
        transition: transform .1s ease, filter .15s ease;
      }
      #bl2-run-btn:hover { filter: brightness(1.04); }
      #bl2-run-btn.running {
        background: linear-gradient(135deg, #f43f5e, #e11d48);
        box-shadow: 0 6px 16px rgba(244, 63, 94, 0.28);
      }
      #bl2-stop-srv {
        padding: 11px 14px; border-radius: 12px; border: 1px solid #e2e8f0;
        background: #fff; color: #475569; font-size: 12.5px; font-weight: 600; cursor: pointer;
      }
      #bl2-stop-srv:hover { background: #fef2f2; color: #dc2626; border-color: #fecaca; }

      /* 决策流日志区 */
      .bl2-log-header {
        display: flex; justify-content: space-between; align-items: center; gap: 8px;
      }
      .bl2-filter-pills { display: flex; gap: 4px; }
      .bl2-fpill {
        padding: 3px 9px; border-radius: 999px; border: 1px solid #e2e8f0;
        background: #fff; color: #64748b; font-size: 11.5px; font-weight: 600; cursor: pointer;
      }
      .bl2-fpill.active { background: #0f172a; color: #fff; border-color: #0f172a; }

      #bl2-log-list {
        flex: 1; min-height: 200px; overflow-y: auto;
        background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 12px;
        padding: 10px; display: flex; flex-direction: column; gap: 6px;
      }
      .bl2-log-card {
        background: #fff; border: 1px solid #e2e8f0; border-left: 3.5px solid #cbd5e1;
        border-radius: 9px; padding: 8px 10px; font-size: 12px; line-height: 1.45;
      }
      .bl2-log-card.cat-ok { border-left-color: #10b981; background: #f0fdf4; }
      .bl2-log-card.cat-ai { border-left-color: #3b82f6; background: #eff6ff; }
      .bl2-log-card.cat-warn { border-left-color: #f59e0b; background: #fffbeb; }
      .bl2-log-card.cat-err { border-left-color: #ef4444; background: #fef2f2; }
      .bl2-lc-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; margin-bottom: 2px; }
      .bl2-lc-title { font-weight: 700; color: #0f172a; }
      .bl2-lc-badge {
        font-size: 11px; font-weight: 700; padding: 1px 7px; border-radius: 999px;
        background: rgba(15, 23, 42, 0.07); color: #334155; flex-shrink: 0;
      }
      .bl2-lc-desc { color: #475569; font-size: 11.5px; }

      /* Prompt 编辑器页 */
      .bl2-textarea {
        width: 100%; min-height: 230px; resize: vertical;
        padding: 12px 14px; border-radius: 12px; border: 1.5px solid #cbd5e1;
        background: #fff; color: #0f172a; font-size: 13px; line-height: 1.6;
        font-family: inherit; outline: none; transition: border-color .15s;
      }
      .bl2-textarea:focus { border-color: #00bebd; box-shadow: 0 0 0 3px rgba(0, 190, 189, 0.14); }
      .bl2-chips { display: flex; flex-wrap: wrap; gap: 6px; }
      .bl2-chip {
        padding: 5px 10px; border-radius: 999px; border: 1px solid #cbd5e1;
        background: #f8fafc; color: #334155; font-size: 11.5px; font-weight: 600;
        cursor: pointer; transition: all .15s;
      }
      .bl2-chip:hover { background: #f0fdfa; border-color: #00bebd; color: #0f766e; }
      .bl2-chip.selected { background: #00bebd; border-color: #00a6a5; color: #fff; }
      .bl2-select {
        padding: 4px 8px; border-radius: 8px; border: 1px solid #cbd5e1;
        background: #fff; color: #0f172a; font-size: 11.5px; font-weight: 600;
        cursor: pointer; outline: none; max-width: 195px;
      }
      .bl2-select:focus { border-color: #00bebd; }
      .bl2-seg-3 {
        display: grid; grid-template-columns: repeat(3, 1fr); gap: 4px;
        background: #e2e8f0; padding: 3px; border-radius: 9px;
      }
      .bl2-seg3-btn {
        padding: 5px 6px; border: none; border-radius: 7px; background: transparent;
        color: #475569; font-size: 11.5px; font-weight: 600; cursor: pointer;
      }
      .bl2-seg3-btn.active { background: #fff; color: #008f8e; box-shadow: 0 1px 3px rgba(0,0,0,.08); }
      .bl2-p-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
      .bl2-p-label { font-size: 11px; font-weight: 600; color: #64748b; margin-bottom: 3px; }
      .bl2-dropzone {
        border: 1.5px dashed #5eead4; background: #f0fdfa; border-radius: 10px;
        padding: 10px 12px; text-align: center; cursor: pointer;
        font-size: 12px; font-weight: 600; color: #0f766e; transition: all .15s;
      }
      .bl2-dropzone:hover { background: #ccfbf1; border-color: #00bebd; }

      /* 表单控件与滑块卡片 */
      .bl2-group-card {
        background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 12px;
        padding: 12px 14px; display: flex; flex-direction: column; gap: 10px;
      }
      .bl2-field-row {
        display: flex; justify-content: space-between; align-items: center; gap: 12px;
      }
      .bl2-field-title { font-size: 13px; font-weight: 700; color: #0f172a; }
      .bl2-field-sub { font-size: 11.5px; color: #64748b; margin-top: 2px; }
      .bl2-range { width: 100%; accent-color: #00bebd; cursor: pointer; }
      .bl2-primary-btn {
        padding: 10px 16px; border: none; border-radius: 11px;
        background: linear-gradient(135deg, #00bebd, #059669);
        color: #fff; font-size: 13.5px; font-weight: 700; cursor: pointer;
        box-shadow: 0 4px 12px rgba(0, 190, 189, 0.24);
      }
      .bl2-primary-btn:hover { filter: brightness(1.04); }
      .bl2-preset-row { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }
      .bl2-preset-btn {
        padding: 9px 8px; border-radius: 10px; border: 1px solid #cbd5e1;
        background: #fff; color: #334155; font-size: 12px; font-weight: 600;
        cursor: pointer; text-align: center;
      }
      .bl2-preset-btn:hover { border-color: #00bebd; color: #008f8e; background: #f0fdfa; }

      /* 已投记录列表 */
      .bl2-search-row { display: flex; gap: 8px; }
      .bl2-input {
        flex: 1; padding: 8px 12px; border-radius: 10px; border: 1px solid #cbd5e1;
        font-size: 12.5px; outline: none; background: #fff; color: #0f172a;
      }
      .bl2-input:focus { border-color: #00bebd; }
      .bl2-rec-list {
        flex: 1; overflow-y: auto; display: flex; flex-direction: column; gap: 8px;
      }
      .bl2-rec-item {
        background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 10px 12px;
      }

      /* 轻提示 Toast */
      #bl2-toast {
        position: fixed; bottom: 26px; right: 26px; z-index: 100001;
        padding: 10px 16px; border-radius: 10px; background: #0f172a; color: #fff;
        font-size: 12.5px; font-weight: 600; box-shadow: 0 10px 25px rgba(0,0,0,.2);
        opacity: 0; pointer-events: none; transition: opacity .2s ease;
      }
      #bl2-toast.show { opacity: 1; }
    `;
    document.head.appendChild(style);
  }

  // ==================== UI 节点引用 ====================
  let rootEl = null;
  let pillEl = null;
  let toastEl = null;
  let logListEl = null;

  function showToast(text) {
    if (!toastEl) return;
    toastEl.textContent = text;
    toastEl.classList.add("show");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => toastEl.classList.remove("show"), 2400);
  }

  function saveWinBox() {
    try { localStorage.setItem("bl2_win_box", JSON.stringify(winBox)); } catch (_) {}
  }

  function syncWindowGeometry() {
    if (!rootEl) return;
    const w = Math.max(380, Math.min(window.innerWidth - 24, winBox.width || 490));
    const h = Math.max(430, Math.min(window.innerHeight - 24, winBox.height || 600));
    rootEl.style.width = `${w}px`;
    rootEl.style.height = `${h}px`;
    if (winBox.left !== null && winBox.left !== undefined) {
      const clampedL = Math.max(8, Math.min(window.innerWidth - 100, winBox.left));
      const clampedT = Math.max(8, Math.min(window.innerHeight - 70, winBox.top ?? 76));
      rootEl.style.right = "auto";
      rootEl.style.left = `${clampedL}px`;
      rootEl.style.top = `${clampedT}px`;
    } else {
      rootEl.style.left = "auto";
      rootEl.style.right = `${winBox.right ?? 24}px`;
      rootEl.style.top = `${winBox.top ?? 76}px`;
    }
    const sizeBtn = rootEl.querySelector("#bl2-layout-toggle");
    if (sizeBtn) {
      sizeBtn.textContent = winBox.expanded ? "⤡ 适中窗" : "⤢ 放大窗";
    }
  }

  function applyLayoutMode(mode) {
    layoutMode = mode;
    try { localStorage.setItem("bl2_layout_v2", mode); } catch (_) {}
    if (!rootEl || !pillEl) return;

    if (!serverOnline) {
      rootEl.style.display = "none";
      pillEl.style.display = "none";
      return;
    }

    if (mode === "pill") {
      rootEl.style.display = "none";
      pillEl.style.display = "flex";
    } else {
      pillEl.style.display = "none";
      syncWindowGeometry();
      rootEl.style.display = "flex";
    }
  }

  function switchTab(tabName) {
    activeTab = tabName;
    if (!rootEl) return;
    rootEl.querySelectorAll(".bl2-tab").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tabName);
    });
    rootEl.querySelectorAll(".bl2-pane").forEach((p) => {
      p.classList.toggle("active", p.id === `bl2-pane-${tabName}`);
    });
    if (tabName === "records") loadRecentRecords();
  }

  function addDecisionCard({ title, badge, desc, category = "skip" }) {
    if (!logListEl) return;
    const card = document.createElement("div");
    card.className = `bl2-log-card cat-${category}`;
    card.dataset.cat = category;
    const now = new Date().toTimeString().slice(0, 8);
    card.innerHTML = `
      <div class="bl2-lc-top">
        <span class="bl2-lc-title"></span>
        <span class="bl2-lc-badge"></span>
      </div>
      <div class="bl2-lc-desc"></div>
    `;
    card.querySelector(".bl2-lc-title").textContent = title;
    card.querySelector(".bl2-lc-badge").textContent = `${badge} · ${now}`;
    card.querySelector(".bl2-lc-desc").textContent = desc;

    if (logFilter !== "all" && logFilter !== category) {
      card.style.display = "none";
    }
    logListEl.prepend(card);
    while (logListEl.children.length > 120) logListEl.removeChild(logListEl.lastChild);
  }

  const BOSS_CITY_CODES = {
    "全国": "100010000", "北京": "101010100", "上海": "101020100", "天津": "101030100",
    "重庆": "101040100", "沈阳": "101070100", "大连": "101070200", "西安": "101110100",
    "济南": "101120100", "青岛": "101120200", "郑州": "101180100", "南京": "101190100",
    "无锡": "101190200", "苏州": "101190400", "武汉": "101200100", "杭州": "101210100",
    "宁波": "101210400", "合肥": "101220100", "福州": "101230100", "厦门": "101230200",
    "长沙": "101250100", "成都": "101270100", "广州": "101280100", "深圳": "101280600",
  };

  const BOSS_EXP_CODES = {
    "在校/应届": ["108", "102"],
    "经验不限": ["101"],
    "1年以内": ["103"],
    "1-3年": ["104"],
    "3-5年": ["105"],
  };

  function resolveBossCityCode(cities) {
    if (!cities || !cities.length) return null;
    for (const raw of cities) {
      for (const [cityName, code] of Object.entries(BOSS_CITY_CODES)) {
        if (raw.includes(cityName)) return { cityName, code };
      }
    }
    return null;
  }

  function syncBossNativeFilters(forceReload = false, roleOverride = null) {
    // 仅在职位列表页生效（/web/geek/jobs 或 /web/geek/job）
    if (!/\/web\/geek\/jobs?/.test(location.pathname)) return false;

    const url = new URL(location.href);
    let changed = false;

    // 0. 同步意向岗位到 BOSS 搜索词 (?query=...)，多选时优先保留当前已选中的岗位，否则跳第 1 个
    const rolesArr = [...selectedTargetRoles];
    const curQuery = url.searchParams.get("query") || "";
    const desiredRole = roleOverride !== null
      ? roleOverride
      : (rolesArr.includes(curQuery) ? curQuery : (rolesArr[0] || ""));
    if (desiredRole) {
      if (curQuery !== desiredRole) {
        url.searchParams.set("query", desiredRole);
        changed = true;
      }
    } else if (forceReload && curQuery) {
      url.searchParams.delete("query");
      changed = true;
    }

    // 1. 同步目标城市
    const cities = [...selectedCities];
    const matchedCity = resolveBossCityCode(cities);
    if (matchedCity) {
      if (url.searchParams.get("city") !== matchedCity.code) {
        url.searchParams.set("city", matchedCity.code);
        changed = true;
      }
    } else if (cities.length === 0 && forceReload && url.searchParams.get("city") !== "100010000") {
      url.searchParams.set("city", "100010000");
      changed = true;
    }

    // 2. 同步岗位性质（全职 / 实习 / 不限）
    if (selectedJobType === "fulltime") {
      if (url.searchParams.get("jobType") !== "1901") {
        url.searchParams.set("jobType", "1901");
        changed = true;
      }
    } else if (selectedJobType === "intern") {
      if (url.searchParams.has("jobType")) {
        url.searchParams.delete("jobType");
        changed = true;
      }
    } else {
      if (url.searchParams.has("jobType")) {
        url.searchParams.delete("jobType");
        changed = true;
      }
    }

    // 3. 同步工作经验（BOSS 原生支持逗号多选）
    const expCodes = [];
    if (selectedJobType === "intern") {
      expCodes.push("108"); // 在校生/实习
    } else if (!selectedExperiences.has("不限") && selectedExperiences.size > 0) {
      for (const expLabel of selectedExperiences) {
        const codes = BOSS_EXP_CODES[expLabel];
        if (codes) {
          for (const c of codes) if (!expCodes.includes(c)) expCodes.push(c);
        }
      }
    }

    const desiredExp = expCodes.join(",");
    const curExp = url.searchParams.get("experience") || "";
    if (desiredExp) {
      if (curExp !== desiredExp) {
        url.searchParams.set("experience", desiredExp);
        changed = true;
      }
    } else if (curExp) {
      url.searchParams.delete("experience");
      changed = true;
    }

    if (changed) {
      showToast("🔄 正在同步城市、全职/实习与经验到 BOSS 页面...");
      setTimeout(() => {
        location.href = url.toString();
      }, 350);
      return true;
    }
    return false;
  }

  const EXP_OPTIONS = ["不限", "在校/应届", "经验不限", "1年以内", "1-3年", "3-5年"];
  let selectedTargetRoles = new Set(); // 空集合表示不限关键词；支持多选自动轮换
  let rolePool = ["Java开发", "后端开发", "Python开发", "AI应用开发", "数据开发", "全栈开发", "测试开发"];
  let selectedJobType = "fulltime";
  let selectedExperiences = new Set(["在校/应届", "经验不限", "1年以内", "1-3年"]);
  let cityPool = ["上海", "杭州", "南京", "北京", "深圳", "广州", "苏州", "成都", "武汉", "西安"];
  let selectedCities = new Set(); // 空集合表示「不限地区」

  function renderRoleChips() {
    if (!rootEl) return;
    const box = rootEl.querySelector("#bl2-role-box");
    if (!box) return;
    box.innerHTML = "";

    const anyBtn = document.createElement("button");
    anyBtn.className = "bl2-chip" + (selectedTargetRoles.size === 0 ? " selected" : "");
    anyBtn.textContent = "不限关键词";
    anyBtn.onclick = () => {
      selectedTargetRoles.clear();
      renderRoleChips();
    };
    box.appendChild(anyBtn);

    for (const r of rolePool) {
      const b = document.createElement("button");
      b.className = "bl2-chip" + (selectedTargetRoles.has(r) ? " selected" : "");
      b.textContent = r;
      b.onclick = () => {
        if (selectedTargetRoles.has(r)) selectedTargetRoles.delete(r);
        else selectedTargetRoles.add(r);
        renderRoleChips();
      };
      box.appendChild(b);
    }
  }

  function renderCityChips() {
    if (!rootEl) return;
    const box = rootEl.querySelector("#bl2-city-box");
    if (!box) return;
    box.innerHTML = "";

    const anyBtn = document.createElement("button");
    anyBtn.className = "bl2-chip" + (selectedCities.size === 0 ? " selected" : "");
    anyBtn.textContent = "不限地区";
    anyBtn.onclick = () => {
      selectedCities.clear();
      renderCityChips();
    };
    box.appendChild(anyBtn);

    for (const c of cityPool) {
      const b = document.createElement("button");
      b.className = "bl2-chip" + (selectedCities.has(c) ? " selected" : "");
      b.textContent = c;
      b.onclick = () => {
        if (selectedCities.has(c)) selectedCities.delete(c);
        else selectedCities.add(c);
        renderCityChips();
      };
      box.appendChild(b);
    }
  }

  function refreshHardFilterUI() {
    if (!rootEl) return;
    rootEl.querySelectorAll(".bl2-seg3-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.jt === selectedJobType);
    });
    rootEl.querySelectorAll(".bl2-exp-chip").forEach((b) => {
      b.classList.toggle("selected", selectedExperiences.has(b.dataset.exp));
    });
    renderRoleChips();
    renderCityChips();
  }

  function populateSettingsForm(settings) {
    if (!rootEl || !settings) return;
    const ta = rootEl.querySelector("#bl2-prompt-input");
    const scoreRange = rootEl.querySelector("#bl2-min-score");
    const scoreVal = rootEl.querySelector("#bl2-min-score-val");
    const batchChk = rootEl.querySelector("#bl2-batch-chk");
    const batchSize = rootEl.querySelector("#bl2-batch-size");
    const batchSizeVal = rootEl.querySelector("#bl2-batch-size-val");
    const greetGap = rootEl.querySelector("#bl2-greet-gap");
    const greetGapVal = rootEl.querySelector("#bl2-greet-gap-val");
    const dailyLim = rootEl.querySelector("#bl2-daily-lim");
    const dailyLimVal = rootEl.querySelector("#bl2-daily-lim-val");
    const hourlyLim = rootEl.querySelector("#bl2-hourly-lim");
    const hourlyLimVal = rootEl.querySelector("#bl2-hourly-lim-val");
    const sessLim = rootEl.querySelector("#bl2-sess-lim");
    const sessLimVal = rootEl.querySelector("#bl2-sess-lim-val");
    const coCoolChk = rootEl.querySelector("#bl2-cool-chk");
    const citiesInput = rootEl.querySelector("#bl2-cities-input");
    const modelSel = rootEl.querySelector("#bl2-model-select");
    const effortSel = rootEl.querySelector("#bl2-effort-select");

    if (ta) ta.value = settings.user_prompt || "";
    if (scoreRange) {
      scoreRange.value = settings.min_ai_score ?? 70;
      scoreVal.textContent = `${scoreRange.value} 分`;
    }
    if (batchChk) batchChk.checked = settings.enable_batch_precheck !== false;
    if (batchSize) {
      batchSize.value = settings.batch_size ?? 10;
      batchSizeVal.textContent = `${batchSize.value} 个/批`;
    }
    if (greetGap) {
      const avg = ((settings.after_greet_delay?.[0] ?? 2.8) + (settings.after_greet_delay?.[1] ?? 5.2)) / 2;
      greetGap.value = avg.toFixed(1);
      greetGapVal.textContent = `约 ${avg.toFixed(1)} 秒`;
    }
    if (dailyLim) {
      dailyLim.value = settings.daily_limit ?? 80;
      dailyLimVal.textContent = `${dailyLim.value} 次/天`;
    }
    if (hourlyLim) {
      hourlyLim.value = settings.hourly_limit ?? 40;
      hourlyLimVal.textContent = `${hourlyLim.value} 次/小时`;
    }
    if (sessLim) {
      sessLim.value = settings.session_limit ?? 50;
      sessLimVal.textContent = `${sessLim.value} 次`;
    }
    if (coCoolChk) coCoolChk.checked = settings.enable_company_cooldown !== false;

    // 硬性门槛 & 意向岗位回填（多选）
    const rList = Array.isArray(settings.target_roles)
      ? settings.target_roles
      : (settings.target_role ? [settings.target_role] : []);
    if (Array.isArray(settings.role_pool) && settings.role_pool.length) {
      rolePool = [...settings.role_pool];
    }
    for (const r of rList) {
      if (r && !rolePool.includes(r)) rolePool.push(r);
    }
    selectedTargetRoles = new Set(rList.filter(Boolean));
    selectedJobType = settings.job_type || "all";
    const exps = Array.isArray(settings.allowed_experience) && settings.allowed_experience.length
      ? settings.allowed_experience
      : ["不限"];
    selectedExperiences = new Set(exps);
    if (Array.isArray(settings.city_pool) && settings.city_pool.length) {
      cityPool = [...settings.city_pool];
    }
    const allowedC = Array.isArray(settings.allowed_cities) ? settings.allowed_cities : [];
    for (const c of allowedC) {
      if (!cityPool.includes(c)) cityPool.push(c);
    }
    selectedCities = new Set(allowedC);
    refreshHardFilterUI();

    // 模型下拉框回填（兼容直连 API、Antigravity CLI、OpenCode Go 套餐与免费模式）
    if (modelSel) {
      const isApi = settings.llm_mode === "api";
      const isAgy = settings.llm_mode === "agy";
      const isGo = !isApi && !isAgy && String(settings.llm_provider_label || "").includes("Go");
      const prefix = isApi ? "⚡" : (isAgy ? "🛸" : (isGo ? "🚀" : "🆓"));
      const avail = settings.available_models || ["deepseek-v4.1-flash-free", "nemotron-3.5-lightning-free", "hy4-flash-free"];
      const primary = settings.primary_model || avail[0];
      modelSel.title = isApi
        ? `实时切换当前 API 平台模型（${settings.llm_provider_label || "直连 API"}）`
        : (isAgy ? "实时切换 Antigravity CLI (agy) 模型" : (isGo ? "实时切换 OpenCode Go 套餐极速模型" : "实时切换 OpenCode 免费模型（绝不消耗付费套餐）"));
      modelSel.innerHTML = avail
        .map((m) => `<option value="${m}" ${m === primary ? "selected" : ""}>${prefix} ${m}</option>`)
        .join("");
    }

    // 思考程度回填
    if (effortSel) {
      effortSel.value = settings.reasoning_effort || "off";
    }

    // 人物肖像回填
    const p = settings.persona || {};
    const setVal = (sel, v) => { const el = rootEl.querySelector(sel); if (el) el.value = v || ""; };
    setVal("#bl2-p-name", p.name);
    setVal("#bl2-p-age", p.age);
    setVal("#bl2-p-edu", p.education);
    setVal("#bl2-p-years", p.work_years);
    setVal("#bl2-p-school", p.school_major);
    setVal("#bl2-p-skills", p.skills);
    setVal("#bl2-p-intern", p.internships);
    setVal("#bl2-p-proj", p.work_projects);
    setVal("#bl2-p-summary", p.target_summary);

    const ppBody = rootEl.querySelector("#bl2-pp-text");
    if (ppBody) {
      const jtMap = { all: "全职/实习不限", fulltime: "仅全职", intern: "仅实习" };
      const expStr = [...selectedExperiences].join("/");
      const cityStr = (settings.allowed_cities || []).length ? (settings.allowed_cities || []).join("/") : "不限地区";
      const personaTag = settings.persona_active ? "👤肖像已生效 · " : "";
      const roleTag = selectedTargetRoles.size ? `🎯${[...selectedTargetRoles].join("/")} · ` : "";
      ppBody.textContent = `${personaTag}${roleTag}[硬门槛: ${jtMap[selectedJobType] || "不限"} · ${expStr} · ${cityStr}] ` +
        (settings.user_prompt || "未设置选岗要求").replace(/\s+/g, " ").trim();
    }
  }

  async function saveAllSettings(syncBoss = false) {
    if (!rootEl) return;
    const promptVal = rootEl.querySelector("#bl2-prompt-input").value.trim();
    const minScore = parseInt(rootEl.querySelector("#bl2-min-score").value, 10);
    const batchOn = rootEl.querySelector("#bl2-batch-chk").checked;
    const batchSz = parseInt(rootEl.querySelector("#bl2-batch-size").value, 10);
    const avgGap = parseFloat(rootEl.querySelector("#bl2-greet-gap").value);
    const dailyLim = parseInt(rootEl.querySelector("#bl2-daily-lim").value, 10);
    const hourlyLim = parseInt(rootEl.querySelector("#bl2-hourly-lim").value, 10);
    const sessLim = parseInt(rootEl.querySelector("#bl2-sess-lim").value, 10);
    const coolOn = rootEl.querySelector("#bl2-cool-chk").checked;
    const allowedCities = [...selectedCities];
    const primaryModel = rootEl.querySelector("#bl2-model-select")?.value || "";
    const reasoningEffort = rootEl.querySelector("#bl2-effort-select")?.value || "off";

    const lo = Math.max(1.2, +(avgGap * 0.75).toFixed(1));
    const hi = Math.max(lo + 1.0, +(avgGap * 1.25).toFixed(1));

    const getVal = (sel) => (rootEl.querySelector(sel)?.value || "").trim();
    const personaObj = {
      name: getVal("#bl2-p-name"),
      age: getVal("#bl2-p-age"),
      education: getVal("#bl2-p-edu"),
      work_years: getVal("#bl2-p-years"),
      school_major: getVal("#bl2-p-school"),
      skills: getVal("#bl2-p-skills"),
      internships: getVal("#bl2-p-intern"),
      work_projects: getVal("#bl2-p-proj"),
      target_summary: getVal("#bl2-p-summary"),
    };

    try {
      const res = await apiRequest("POST", "/api/settings", {
        user_prompt: promptVal,
        persona: personaObj,
        min_ai_score: minScore,
        enable_batch_precheck: batchOn,
        batch_size: batchSz,
        target_roles: [...selectedTargetRoles],
        role_pool: rolePool,
        job_type: selectedJobType,
        allowed_experience: [...selectedExperiences],
        allowed_cities: allowedCities,
        city_pool: cityPool,
        primary_model: primaryModel,
        reasoning_effort: reasoningEffort,
        after_greet_delay: [lo, hi],
        daily_limit: dailyLim,
        hourly_limit: hourlyLim,
        session_limit: sessLim,
        enable_company_cooldown: coolOn,
      });
      if (res && res.ok) {
        if (serverInfo) {
          serverInfo.settings = res.settings;
          if (res.settings.available_models) serverInfo.models = res.settings.available_models;
        }
        populateSettingsForm(res.settings);
        updateMetricsUI(serverInfo);
        if (syncBoss) {
          const navigated = syncBossNativeFilters(false);
          if (!navigated) showToast("✅ 设置已保存（BOSS 页面筛选已一致）");
        } else {
          showToast("✅ 硬门槛、提示词与模型已实时生效");
        }
      }
    } catch (e) {
      showToast("❌ 保存失败：本地服务未响应");
    }
  }

  async function loadCategoryStats() {
    if (!rootEl) return;
    const box = rootEl.querySelector("#bl2-cat-box");
    if (!box) return;
    box.innerHTML = `<div style="font-size:12px;color:#64748b;text-align:center;padding:20px;">加载分类统计中...</div>`;
    try {
      const res = await apiRequest("GET", "/api/category_stats", null, 6000);
      const cats = res.categories || [];
      const notes = res.category_notes || {};
      // 合并：已有统计的大类 + 用户已备注但暂未扫到的大类
      const mergedMap = new Map();
      for (const c of cats) mergedMap.set(c.category, c);
      for (const [k] of Object.entries(notes)) {
        if (!mergedMap.has(k)) {
          mergedMap.set(k, { category: k, total: 0, passed: 0, rejected: 0, batch_skip: 0, avg_score: 0, sub_categories: [] });
        }
      }
      const list = [...mergedMap.values()];
      if (!list.length) {
        box.innerHTML = `<div style="font-size:12px;color:#64748b;text-align:center;padding:24px;">暂无分类数据：运行筛选后，大模型会自动把扫描过的岗位归类为「大类 → 细类」展示在这里，你也可以先在上方手动预设分类备注。</div>`;
        return;
      }
      box.innerHTML = "";
      for (const c of list) {
        const card = document.createElement("div");
        card.className = "bl2-rec-item";
        const rejTotal = c.rejected ?? Math.max(0, (c.total || 0) - (c.passed || 0));
        const bsTotal = c.batch_skip || 0;
        const subHtml = (c.sub_categories || [])
          .map((s) => {
            const sRej = s.rejected ?? Math.max(0, (s.total || 0) - (s.passed || 0));
            return `<button type="button" class="bl2-subcat-btn" data-sub="${s.name.replace(/"/g, "&quot;")}" title="点击展开「${s.name}」下全部扫描过的岗位（含淘汰/预筛）" style="cursor:pointer;font-size:11px;padding:3px 9px;border-radius:999px;background:#f1f5f9;color:#334155;border:1px solid #e2e8f0;display:inline-flex;align-items:center;gap:4px;"><span>${s.name}</span><b>${s.total}</b><span style="color:#059669;">✓${s.passed}</span><span style="color:#dc2626;">✕${sRej}</span></button>`;
          })
          .join(" ");
        const curNote = notes[c.category] || "";
        card.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:6px;flex-wrap:wrap;">
            <b class="bl2-cat-title" style="font-size:13.5px;color:#0f172a;cursor:pointer;" title="点击展开/收起该大类全部岗位明细">📂 ${c.category} <span class="bl2-cat-arrow" style="font-size:11px;color:#64748b;font-weight:500;">▾ 查看明细</span></b>
            <div style="display:flex;gap:5px;align-items:center;flex-wrap:wrap;font-size:11px;font-weight:700;">
              <span style="padding:1px 7px;border-radius:999px;background:#f1f5f9;color:#334155;">扫 ${c.total}</span>
              <span style="padding:1px 7px;border-radius:999px;background:#ecfdf5;color:#047857;">✅ 命中 ${c.passed}</span>
              <span style="padding:1px 7px;border-radius:999px;background:#fef2f2;color:#b91c1c;">🚫 淘汰 ${rejTotal}${bsTotal ? ` (预筛${bsTotal})` : ""}</span>
            </div>
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:5px;margin-bottom:8px;">${subHtml || '<span style="font-size:11px;color:#94a3b8;">暂无细类记录</span>'}</div>
          <div class="bl2-cat-drawer" style="display:none;margin-bottom:8px;padding:8px;border-radius:10px;background:#f8fafc;border:1px solid #e2e8f0;">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:6px;flex-wrap:wrap;">
              <span class="bl2-drawer-label" style="font-size:11.5px;font-weight:700;color:#0f172a;"></span>
              <div style="display:flex;gap:4px;">
                <button type="button" class="bl2-fpill bl2-dw-filter active" data-out="all">全部</button>
                <button type="button" class="bl2-fpill bl2-dw-filter" data-out="rejected">仅看淘汰/预筛</button>
                <button type="button" class="bl2-fpill bl2-dw-filter" data-out="passed">仅看命中</button>
              </div>
            </div>
            <div class="bl2-drawer-list" style="max-height:220px;overflow-y:auto;display:flex;flex-direction:column;gap:5px;"></div>
          </div>
          <div style="display:flex;gap:6px;">
            <input class="bl2-input bl2-cat-note-input" style="font-size:11.5px;padding:5px 9px;" placeholder="给「${c.category}」写专属筛选备注（如：只投研发，或：U3D实习可放行）" />
            <button class="bl2-icon-btn bl2-cat-note-save" style="background:#f0fdfa;color:#008f8e;border-color:#99f6e4;white-space:nowrap;">保存备注</button>
          </div>
        `;

        const drawer = card.querySelector(".bl2-cat-drawer");
        const drawerLabel = card.querySelector(".bl2-drawer-label");
        const drawerList = card.querySelector(".bl2-drawer-list");
        const arrowEl = card.querySelector(".bl2-cat-arrow");
        let activeSub = "";
        let activeOut = "all";

        async function openDrawer(subName, outcome = "all") {
          activeSub = subName;
          activeOut = outcome;
          drawer.style.display = "block";
          arrowEl.textContent = "▴ 收起明细";
          drawerLabel.textContent = subName ? `细类：${c.category} / ${subName}` : `大类全部：${c.category}`;
          card.querySelectorAll(".bl2-dw-filter").forEach((b) => b.classList.toggle("active", b.dataset.out === outcome));
          card.querySelectorAll(".bl2-subcat-btn").forEach((b) => {
            const isSel = b.dataset.sub === subName;
            b.style.background = isSel ? "#0f766e" : "#f1f5f9";
            b.style.color = isSel ? "#fff" : "#334155";
            b.style.borderColor = isSel ? "#0f766e" : "#e2e8f0";
          });
          drawerList.innerHTML = `<div style="font-size:11.5px;color:#64748b;text-align:center;padding:10px;">加载岗位明细中...</div>`;
          try {
            const qUrl = `/api/category_jobs?category=${encodeURIComponent(c.category)}&sub_category=${encodeURIComponent(subName)}&outcome=${encodeURIComponent(outcome)}&limit=80`;
            const jr = await apiRequest("GET", qUrl, null, 6000);
            const jobs = jr.jobs || [];
            if (!jobs.length) {
              drawerList.innerHTML = `<div style="font-size:11.5px;color:#94a3b8;text-align:center;padding:10px;">当前筛选下暂无岗位</div>`;
              return;
            }
            drawerList.innerHTML = "";
            for (const j of jobs) {
              const row = document.createElement("div");
              const isPass = !!j.passed;
              const isBatch = j.stage === "BATCH_SKIP";
              const badgeText = isPass
                ? (j.ai_score != null ? `✅ 命中 ${j.ai_score}分` : "✅ 已沟通")
                : (isBatch ? "⚡ 预筛跳过" : `🚫 淘汰 ${j.ai_score ?? 0}分`);
              const badgeBg = isPass ? "#ecfdf5" : (isBatch ? "#fffbeb" : "#fef2f2");
              const badgeCol = isPass ? "#047857" : (isBatch ? "#b45309" : "#b91c1c");
              row.style.cssText = "background:#fff;border:1px solid #e2e8f0;border-radius:8px;padding:6px 8px;font-size:11.5px;";
              row.innerHTML = `
                <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:2px;">
                  <b class="j-title" style="color:#0f172a;"></b>
                  <span style="font-size:10.5px;font-weight:700;padding:1px 6px;border-radius:999px;background:${badgeBg};color:${badgeCol};white-space:nowrap;">${badgeText}</span>
                </div>
                <div class="j-meta" style="color:#64748b;font-size:11px;line-height:1.4;"></div>
              `;
              row.querySelector(".j-title").textContent = `${j.company_name || ""} · ${j.job_name || ""}`;
              const subPrefix = (!subName && j.sub_category) ? `[${j.sub_category}] ` : "";
              row.querySelector(".j-meta").textContent = `${subPrefix}${j.reason || "—"}${j.sort_time ? " · " + String(j.sort_time).slice(5, 16) : ""}`;
              drawerList.appendChild(row);
            }
          } catch (_) {
            drawerList.innerHTML = `<div style="font-size:11.5px;color:#ef4444;text-align:center;padding:10px;">加载明细失败</div>`;
          }
        }

        function closeDrawer() {
          drawer.style.display = "none";
          arrowEl.textContent = "▾ 查看明细";
          activeSub = "";
          card.querySelectorAll(".bl2-subcat-btn").forEach((b) => {
            b.style.background = "#f1f5f9";
            b.style.color = "#334155";
            b.style.borderColor = "#e2e8f0";
          });
        }

        card.querySelector(".bl2-cat-title").onclick = () => {
          if (drawer.style.display === "block" && activeSub === "") {
            closeDrawer();
          } else {
            openDrawer("", activeOut);
          }
        };
        card.querySelectorAll(".bl2-subcat-btn").forEach((btn) => {
          btn.onclick = () => {
            const subName = btn.dataset.sub || "";
            if (drawer.style.display === "block" && activeSub === subName) {
              closeDrawer();
            } else {
              openDrawer(subName, activeOut);
            }
          };
        });
        card.querySelectorAll(".bl2-dw-filter").forEach((btn) => {
          btn.onclick = () => openDrawer(activeSub, btn.dataset.out || "all");
        });

        const inp = card.querySelector(".bl2-cat-note-input");
        inp.value = curNote;
        card.querySelector(".bl2-cat-note-save").onclick = async () => {
          try {
            const r = await apiRequest("POST", "/api/category_notes", { category: c.category, note: inp.value.trim() });
            if (r && r.ok) showToast(`📝 已保存「${c.category}」专属要求，后续 AI 筛选立即生效`);
          } catch (_) {
            showToast("❌ 保存分类备注失败");
          }
        };
        box.appendChild(card);
      }
    } catch (_) {
      box.innerHTML = `<div style="font-size:12px;color:#ef4444;text-align:center;padding:20px;">加载分类统计失败</div>`;
    }
  }

  async function loadRecentRecords(q = "") {
    if (!rootEl) return;
    const box = rootEl.querySelector("#bl2-rec-box");
    if (!box) return;
    box.innerHTML = `<div style="font-size:12px;color:#64748b;text-align:center;padding:20px;">加载中...</div>`;
    try {
      const res = await apiRequest("GET", `/api/recent_records?limit=50&q=${encodeURIComponent(q)}`, null, 6000);
      const list = res.records || [];
      if (!list.length) {
        box.innerHTML = `<div style="font-size:12px;color:#64748b;text-align:center;padding:24px;">暂无匹配记录</div>`;
        return;
      }
      box.innerHTML = "";
      for (const r of list) {
        const el = document.createElement("div");
        el.className = "bl2-rec-item";
        const dt = r.apply_time_ms ? new Date(r.apply_time_ms).toLocaleString("zh-CN", { hour12: false }) : r.apply_date;
        const scoreTag = r.ai_score != null ? `AI ${r.ai_score}分` : "历史导入";
        el.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:3px;">
            <b style="font-size:13px;color:#0f172a;"></b>
            <span style="font-size:11px;padding:1px 7px;border-radius:999px;background:#ecfdf5;color:#047857;font-weight:700;">${scoreTag}</span>
          </div>
          <div style="font-size:12px;color:#334155;margin-bottom:2px;" class="r-sub"></div>
          <div style="font-size:11px;color:#94a3b8;" class="r-meta"></div>
        `;
        el.querySelector("b").textContent = `${r.company_name} · ${r.job_name}`;
        el.querySelector(".r-sub").textContent = [r.salary, r.location, r.experience, r.education].filter(Boolean).join(" | ") || "—";
        el.querySelector(".r-meta").textContent = `${dt}${r.ai_reason ? " · " + r.ai_reason : ""}`;
        box.appendChild(el);
      }
    } catch (_) {
      box.innerHTML = `<div style="font-size:12px;color:#ef4444;text-align:center;padding:20px;">读取记录失败</div>`;
    }
  }

  function updateMetricsUI(info) {
    if (!rootEl || !info) return;
    const st = info.stats || {};
    const lim = info.limits || {};
    const today = st.today_greetings ?? 0;
    const daily = lim.daily ?? 80;
    const sess = lim.session_greeted ?? 0;
    const sessLim = lim.session ?? 50;
    const total = st.total_applications ?? 0;
    const pct = Math.min(100, Math.round((today / Math.max(1, daily)) * 100));

    rootEl.querySelector("#bl2-s-today").innerHTML = `${today}<small>/${daily}</small>`;
    rootEl.querySelector("#bl2-s-sess").innerHTML = `${sess}<small>/${sessLim}</small>`;
    rootEl.querySelector("#bl2-s-scan").textContent = String(scannedCount);
    rootEl.querySelector("#bl2-s-total").textContent = String(total);
    rootEl.querySelector("#bl2-prog").style.width = `${pct}%`;

    const sub = rootEl.querySelector("#bl2-model-sub");
    if (sub) {
      if (!info.llm_enabled) {
        sub.textContent = "未启用 AI（仅历史去重模式）";
      } else if (info.llm_mode === "api" || info.llm_mode === "agy" || String(info.llm_provider_label || "").includes("Go")) {
        sub.textContent = `${info.llm_provider_label || "极速模型"} · ${(info.models || [])[0] || ""}`;
      } else {
        sub.textContent = `本地 Agent 免费模型 (${(info.models || [])[0] || "free"}) · 零套餐消耗`;
      }
    }
    if (pillEl) {
      pillEl.querySelector("#bl2-pill-text").textContent =
        `${isRunning ? "筛选中" : "AI 就绪"} · 今日 ${today}/${daily}`;
      pillEl.querySelector(".bl2-pulse").classList.toggle("running", isRunning);
    }
  }

  function bindDragMove(targetEl, handleEl, onEnd) {
    let dragging = false, moved = false, sx = 0, sy = 0, ol = 0, ot = 0;
    handleEl.addEventListener("mousedown", (e) => {
      if (e.button !== 0 || e.target.closest("button, input, textarea, select, option")) return;
      dragging = true;
      moved = false;
      const rect = targetEl.getBoundingClientRect();
      sx = e.clientX; sy = e.clientY;
      ol = rect.left; ot = rect.top;
      targetEl.classList.add("is-dragging");
      targetEl.style.right = "auto";
      targetEl.style.left = `${ol}px`;
      targetEl.style.top = `${ot}px`;
      e.preventDefault();
    });
    window.addEventListener("mousemove", (e) => {
      if (!dragging) return;
      const dx = e.clientX - sx, dy = e.clientY - sy;
      if (Math.abs(dx) > 3 || Math.abs(dy) > 3) moved = true;
      const nl = Math.max(6, Math.min(window.innerWidth - 90, ol + dx));
      const nt = Math.max(6, Math.min(window.innerHeight - 60, ot + dy));
      targetEl.style.left = `${nl}px`;
      targetEl.style.top = `${nt}px`;
    });
    window.addEventListener("mouseup", () => {
      if (!dragging) return;
      dragging = false;
      targetEl.classList.remove("is-dragging");
      if (onEnd) onEnd(parseFloat(targetEl.style.left), parseFloat(targetEl.style.top), moved);
    });
  }

  function buildStudioUI() {
    injectStyles();
    if (rootEl) return;

    pillEl = document.createElement("div");
    pillEl.id = "bl2-pill";
    pillEl.title = "可任意拖拽移动 · 点击展开工作台 (Alt+B)";
    pillEl.innerHTML = `<span class="bl2-pulse"></span><span id="bl2-pill-text" style="font-size:12.5px;font-weight:700;">AI 就绪</span>`;
    document.body.appendChild(pillEl);
    try {
      const pPos = JSON.parse(localStorage.getItem("bl2_pill_pos") || "null");
      if (pPos && pPos.left != null) {
        pillEl.style.right = "auto";
        pillEl.style.left = `${pPos.left}px`;
        pillEl.style.top = `${pPos.top}px`;
      }
    } catch (_) {}
    let pillJustDragged = false;
    bindDragMove(pillEl, pillEl, (l, t, moved) => {
      pillJustDragged = moved;
      if (moved) {
        try { localStorage.setItem("bl2_pill_pos", JSON.stringify({ left: l, top: t })); } catch (_) {}
      }
    });
    pillEl.addEventListener("click", () => {
      if (pillJustDragged) { pillJustDragged = false; return; }
      applyLayoutMode("window");
    });

    toastEl = document.createElement("div");
    toastEl.id = "bl2-toast";
    document.body.appendChild(toastEl);

    rootEl = document.createElement("div");
    rootEl.id = "bl2-root";
    rootEl.innerHTML = `
      <div id="bl2-resizer" title="拖拽右下角可自由调整窗口宽高"></div>
      <div class="bl2-topbar" id="bl2-drag-header" title="按住顶栏可任意拖拽移动窗口">
        <div class="bl2-brand">
          <div class="bl2-logo">AI</div>
          <div>
            <div class="bl2-brand-title">BOSS 智能选岗工作台 <span style="font-size:11px;color:#008f8e;font-weight:600;">v2.0</span></div>
            <div id="bl2-model-sub" class="bl2-brand-sub">正在连接本地 AI 选岗服务...</div>
          </div>
        </div>
        <div class="bl2-top-actions">
          <select id="bl2-model-select" class="bl2-select" style="max-width:170px;" title="实时切换当前账号支持的模型">
            <option value="deepseek-v4.1-flash-free">🆓 deepseek-v4.1-flash-free</option>
          </select>
          <button id="bl2-refresh-models" class="bl2-icon-btn" style="padding:5px 7px;" title="刷新当前账号支持的全部可用模型列表">🔄</button>
          <select id="bl2-effort-select" class="bl2-select" style="max-width:86px;" title="调整模型思考程度（关=最快，高=更深度推理）">
            <option value="off">🧠 关</option>
            <option value="low">🧠 低</option>
            <option value="medium">🧠 中</option>
            <option value="high">🧠 高</option>
          </select>
          <button id="bl2-layout-toggle" class="bl2-icon-btn" title="一键放大/还原悬浮窗尺寸">⤢ 放大窗</button>
          <button id="bl2-collapse-btn" class="bl2-icon-btn" title="最小化为可拖拽悬浮胶囊 (Alt+B)">—</button>
        </div>
      </div>

      <div class="bl2-tabs">
        <button class="bl2-tab active" data-tab="monitor">🎯 监控</button>
        <button class="bl2-tab" data-tab="persona">👤 肖像</button>
        <button class="bl2-tab" data-tab="prompt">✍️ 选岗</button>
        <button class="bl2-tab" data-tab="speed">⚡ 风控</button>
        <button class="bl2-tab" data-tab="records">📋 记录</button>
      </div>

      <div class="bl2-content">
        <!-- Tab 1: 运行监控 -->
        <div id="bl2-pane-monitor" class="bl2-pane active">
          <div class="bl2-stats-grid">
            <div class="bl2-stat-card"><div class="bl2-stat-label">今日已沟通</div><div id="bl2-s-today" class="bl2-stat-num">--</div></div>
            <div class="bl2-stat-card"><div class="bl2-stat-label">本次沟通</div><div id="bl2-s-sess" class="bl2-stat-num">--</div></div>
            <div class="bl2-stat-card"><div class="bl2-stat-label">已扫岗位</div><div id="bl2-s-scan" class="bl2-stat-num">0</div></div>
            <div class="bl2-stat-card"><div class="bl2-stat-label">去重总库</div><div id="bl2-s-total" class="bl2-stat-num">--</div></div>
          </div>
          <div class="bl2-progress"><div id="bl2-prog" class="bl2-progress-bar"></div></div>

          <div id="bl2-pp-box" class="bl2-prompt-preview" title="点击修改大模型选岗提示词">
            <div class="bl2-pp-head">
              <span>🤖 当前大模型选岗标准（纯自然语言驱动，无死板规则）</span>
              <span style="text-decoration:underline;">点击随时修改 →</span>
            </div>
            <div id="bl2-pp-text" class="bl2-pp-body">加载中...</div>
          </div>

          <div class="bl2-seg">
            <button id="bl2-seg-dry" class="bl2-seg-btn">🧪 试运行（只看AI打分不点沟通）</button>
            <button id="bl2-seg-live" class="bl2-seg-btn">🚀 正式模式（达标自动打招呼）</button>
          </div>

          <div class="bl2-ctrl-row">
            <button id="bl2-run-btn">▶ 开始智能筛选</button>
            <button id="bl2-stop-srv">⏻ 收工关服务</button>
          </div>

          <div class="bl2-log-header">
            <div class="bl2-filter-pills">
              <button class="bl2-fpill active" data-f="all">全部动态</button>
              <button class="bl2-fpill" data-f="ok">✅ 已沟通/命中</button>
              <button class="bl2-fpill" data-f="ai">🎯 JD终审</button>
              <button class="bl2-fpill" data-f="skip">⚡ 预筛淘汰</button>
            </div>
            <button id="bl2-clear-log" style="background:none;border:none;color:#94a3b8;font-size:11.5px;cursor:pointer;">清空</button>
          </div>

          <div id="bl2-log-list"></div>
        </div>

        <!-- Tab 2: 人物肖像（支持 PDF / 文字 AI 解析，全局生效） -->
        <div id="bl2-pane-persona" class="bl2-pane">
          <div class="bl2-group-card">
            <div style="font-size:13px;font-weight:700;color:#0f172a;">📄 一键导入简历 / 简介（AI 自动提取结构化肖像）</div>
            <label class="bl2-dropzone" for="bl2-pdf-file">
              <span id="bl2-pdf-label">点击上传 PDF 简历（本地解析，不上传第三方）</span>
              <input id="bl2-pdf-file" type="file" accept=".pdf,application/pdf" style="display:none;" />
            </label>
            <div style="display:flex;gap:6px;">
              <input id="bl2-persona-raw" class="bl2-input" style="font-size:12px;padding:6px 10px;" placeholder="或直接粘贴一段个人简历/自我介绍文字，点右侧解析..." />
              <button id="bl2-persona-ai-btn" class="bl2-icon-btn" style="background:#f0fdfa;color:#008f8e;border-color:#99f6e4;white-space:nowrap;">✨ AI解析</button>
            </div>
          </div>

          <div class="bl2-group-card">
            <div style="font-size:12.5px;font-weight:700;color:#0f172a;">候选人结构化肖像（AI 填充后可随时微调）</div>
            <div class="bl2-p-grid">
              <div><div class="bl2-p-label">姓名 / 称呼</div><input id="bl2-p-name" class="bl2-input" style="width:100%;" placeholder="如：小刘" /></div>
              <div><div class="bl2-p-label">年龄</div><input id="bl2-p-age" class="bl2-input" style="width:100%;" placeholder="如：22岁" /></div>
              <div><div class="bl2-p-label">学历 / 届别</div><input id="bl2-p-edu" class="bl2-input" style="width:100%;" placeholder="如：本科·2026届" /></div>
              <div><div class="bl2-p-label">工作经验</div><input id="bl2-p-years" class="bl2-input" style="width:100%;" placeholder="如：在校/应届" /></div>
            </div>
            <div><div class="bl2-p-label">毕业院校与专业</div><input id="bl2-p-school" class="bl2-input" style="width:100%;" placeholder="如：XX大学 · 计算机科学与技术" /></div>
            <div><div class="bl2-p-label">核心技能栈</div><input id="bl2-p-skills" class="bl2-input" style="width:100%;" placeholder="如：Java, SpringBoot, Python, SQL, AI Agent..." /></div>
            <div><div class="bl2-p-label">实习经历摘要</div><textarea id="bl2-p-intern" class="bl2-textarea" style="min-height:68px;padding:8px 10px;font-size:12px;" placeholder="简述实习公司、岗位和核心产出..."></textarea></div>
            <div><div class="bl2-p-label">工作 / 核心项目经历</div><textarea id="bl2-p-proj" class="bl2-textarea" style="min-height:76px;padding:8px 10px;font-size:12px;" placeholder="简述代表性项目、技术架构与亮点成果..."></textarea></div>
            <div><div class="bl2-p-label">求职目标与个人优势</div><input id="bl2-p-summary" class="bl2-input" style="width:100%;" placeholder="一句话总结你的核心竞争力与求职方向" /></div>
          </div>

          <button id="bl2-save-persona" class="bl2-primary-btn">💾 保存人物肖像并应用到全局筛选</button>
        </div>

        <!-- Tab 3: 选岗要求 (硬性门槛 + AI Prompt) -->
        <div id="bl2-pane-prompt" class="bl2-pane">
          <div class="bl2-group-card">
            <div style="font-size:13px;font-weight:700;color:#0f172a;">① 意向岗位 & 硬性门槛（同步 BOSS 搜索 + 0ms 拦截）</div>
            <div>
              <div style="font-size:12px;font-weight:600;color:#475569;margin-bottom:5px;">🎯 意向岗位（支持多选！刷完当前岗位到底部后将自动轮换到下一个意向岗位）：</div>
              <div id="bl2-role-box" class="bl2-chips" style="margin-bottom:6px;"></div>
              <div style="display:flex;gap:6px;">
                <input id="bl2-role-add-input" class="bl2-input" style="font-size:12px;padding:5px 9px;" placeholder="自定义添加意向岗位（如：Golang开发 / 大模型算法）" />
                <button id="bl2-role-add-btn" class="bl2-icon-btn" style="white-space:nowrap;">+ 添加</button>
              </div>
            </div>
            <div class="bl2-field-row">
              <span style="font-size:12px;font-weight:600;color:#475569;flex-shrink:0;">岗位性质</span>
              <div class="bl2-seg-3" style="flex:1;">
                <button class="bl2-seg3-btn" data-jt="all">全部不限</button>
                <button class="bl2-seg3-btn active" data-jt="fulltime">只要全职</button>
                <button class="bl2-seg3-btn" data-jt="intern">只要实习</button>
              </div>
            </div>
            <div>
              <div style="font-size:12px;font-weight:600;color:#475569;margin-bottom:5px;">工作经验（可多选，选「不限」则全部放行）：</div>
              <div id="bl2-exp-box" class="bl2-chips"></div>
            </div>
            <div>
              <div style="font-size:12px;font-weight:600;color:#475569;margin-bottom:5px;">📍 目标地区（直接点选，或下方用大白话让 AI 解析生成）：</div>
              <div id="bl2-city-box" class="bl2-chips" style="margin-bottom:7px;"></div>
              <div style="display:flex;gap:6px;">
                <input id="bl2-region-ai-input" class="bl2-input" style="font-size:12px;padding:6px 10px;" placeholder="随便写：如「江浙沪排除苏州」或「杭州滨江和西湖区」" />
                <button id="bl2-region-ai-btn" class="bl2-icon-btn" style="background:#f0fdfa;color:#008f8e;border-color:#99f6e4;white-space:nowrap;">✨ AI解析</button>
              </div>
            </div>
          </div>

          <div>
            <div style="font-size:13px;font-weight:700;color:#0f172a;margin-bottom:3px;">② 大模型自然语言选岗要求（软性语义筛选）</div>
            <div style="font-size:11.5px;color:#64748b;">通过硬门槛的岗位会交给免费大模型按你的大白话要求批量预筛 + 完整 JD 打分。</div>
          </div>

          <textarea id="bl2-prompt-input" class="bl2-textarea" style="min-height:155px;" placeholder="例如：我是计算机本科应届生，想找杭州/上海的 Java、Python、数据开发或 AI 应用开发岗，拒绝外包/OD、销售、主播、客服..."></textarea>

          <div>
            <div style="font-size:11.5px;font-weight:600;color:#475569;margin-bottom:5px;">快捷追加常用要求：</div>
            <div id="bl2-chip-box" class="bl2-chips"></div>
          </div>

          <div class="bl2-group-card">
            <div class="bl2-field-row">
              <div>
                <div class="bl2-field-title">完整 JD 终审通过分数线</div>
                <div class="bl2-field-sub">60分宽松海投 ｜ 70分均衡推荐 ｜ 85分高匹配精品</div>
              </div>
              <b id="bl2-min-score-val" style="font-size:15px;color:#008f8e;">70 分</b>
            </div>
            <input id="bl2-min-score" type="range" min="50" max="95" step="5" value="70" class="bl2-range" />
          </div>

          <button id="bl2-save-prompt" class="bl2-primary-btn">💾 保存并同步更新 BOSS 页面筛选</button>
        </div>

        <!-- Tab 3: 效率与风控 -->
        <div id="bl2-pane-speed" class="bl2-pane">
          <div>
            <div style="font-size:13px;font-weight:700;color:#0f172a;margin-bottom:6px;">一键切换速度 / 防风控档位</div>
            <div class="bl2-preset-row">
              <button class="bl2-preset-btn" data-preset="safe">🐢 极稳保守<br/><span style="font-size:10.5px;color:#64748b;font-weight:400;">间隔 6s · 日限60</span></button>
              <button class="bl2-preset-btn" data-preset="balanced">⚡ 均衡高效(荐)<br/><span style="font-size:10.5px;color:#64748b;font-weight:400;">批量10 · 间隔3.8s</span></button>
              <button class="bl2-preset-btn" data-preset="fast">🚀 快速冲刺<br/><span style="font-size:10.5px;color:#64748b;font-weight:400;">批量14 · 间隔2.4s</span></button>
            </div>
          </div>

          <div class="bl2-group-card">
            <label class="bl2-field-row" style="cursor:pointer;">
              <div>
                <div class="bl2-field-title">⚡ 开启列表卡片批量 AI 预筛加速（强烈推荐）</div>
                <div class="bl2-field-sub">一次请求同时预筛 10 张卡片（~2秒），不匹配的废卡根本不去点击网页 DOM，速度提升 4~5 倍且点击率更低更防风控</div>
              </div>
              <input id="bl2-batch-chk" type="checkbox" checked style="width:18px;height:18px;accent-color:#00bebd;" />
            </label>
            <div class="bl2-field-row">
              <span style="font-size:12.5px;color:#334155;font-weight:600;">单批预筛卡片数</span>
              <b id="bl2-batch-size-val" style="font-size:13px;color:#008f8e;">10 个/批</b>
            </div>
            <input id="bl2-batch-size" type="range" min="5" max="15" step="1" value="10" class="bl2-range" />
          </div>

          <div class="bl2-group-card">
            <div class="bl2-field-row">
              <div>
                <div class="bl2-field-title">成功打招呼后的平均随机停顿</div>
                <div class="bl2-field-sub">系统会自动在此均值上下 ±25% 随机抖动，且 AI 读 JD 耗时自动抵扣阅读等待</div>
              </div>
              <b id="bl2-greet-gap-val" style="font-size:13px;color:#008f8e;">约 4.0 秒</b>
            </div>
            <input id="bl2-greet-gap" type="range" min="2.0" max="8.0" step="0.4" value="4.0" class="bl2-range" />

            <div class="bl2-field-row">
              <span style="font-size:12.5px;color:#334155;font-weight:600;">每日打招呼安全上限</span>
              <b id="bl2-daily-lim-val" style="font-size:13px;color:#008f8e;">80 次/天</b>
            </div>
            <input id="bl2-daily-lim" type="range" min="20" max="300" step="5" value="80" class="bl2-range" />

            <div class="bl2-field-row">
              <span style="font-size:12.5px;color:#334155;font-weight:600;">每小时打招呼上限</span>
              <b id="bl2-hourly-lim-val" style="font-size:13px;color:#008f8e;">40 次/小时</b>
            </div>
            <input id="bl2-hourly-lim" type="range" min="10" max="300" step="5" value="40" class="bl2-range" />

            <div class="bl2-field-row">
              <span style="font-size:12.5px;color:#334155;font-weight:600;">单次启动打招呼上限</span>
              <b id="bl2-sess-lim-val" style="font-size:13px;color:#008f8e;">50 次</b>
            </div>
            <input id="bl2-sess-lim" type="range" min="10" max="300" step="5" value="50" class="bl2-range" />

            <label class="bl2-field-row" style="cursor:pointer;">
              <div>
                <div class="bl2-field-title">同公司 14 天冷却保护</div>
                <div class="bl2-field-sub">同一家公司（含华为/德科别名归并）近 14 天最多打招呼 2 次，防止外包刷屏</div>
              </div>
              <input id="bl2-cool-chk" type="checkbox" checked style="width:18px;height:18px;accent-color:#00bebd;" />
            </label>
          </div>

          <button id="bl2-save-speed" class="bl2-primary-btn">💾 保存效率与风控设置</button>
        </div>

        <!-- Tab 4: 已投记录 & 大模型岗位分类统计 -->
        <div id="bl2-pane-records" class="bl2-pane">
          <div class="bl2-seg" style="margin-bottom:2px;">
            <button id="bl2-subtab-list" class="bl2-seg-btn active-live">📋 已投明细记录</button>
            <button id="bl2-subtab-cats" class="bl2-seg-btn">📊 岗位分类统计 & 备注</button>
          </div>
          <div id="bl2-rec-view" style="display:flex;flex-direction:column;gap:10px;flex:1;min-height:0;">
            <div class="bl2-search-row">
              <input id="bl2-rec-q" class="bl2-input" placeholder="搜索已沟通的公司名 / 岗位 / 城市..." />
              <button id="bl2-rec-btn" class="bl2-icon-btn">搜索</button>
              <button id="bl2-export-csv" class="bl2-icon-btn" style="color:#008f8e;border-color:#99f6e4;background:#f0fdfa;" title="导出全部历史记录为 Excel 可打开的 CSV">⬇ 导出CSV</button>
            </div>
            <div id="bl2-rec-box" class="bl2-rec-list"></div>
          </div>
          <div id="bl2-cat-view" style="display:none;flex-direction:column;gap:10px;flex:1;min-height:0;">
            <div style="display:flex;gap:6px;align-items:center;">
              <button id="bl2-backfill-cat" class="bl2-primary-btn" style="flex:1;padding:7px 10px;font-size:12px;">✨ 一键 AI 归类历史岗位（每次100条）</button>
              <button id="bl2-cat-refresh" class="bl2-icon-btn" style="white-space:nowrap;">刷新</button>
            </div>
            <div style="display:flex;gap:6px;">
              <input id="bl2-new-cat-name" class="bl2-input" style="max-width:125px;font-size:12px;" placeholder="大类(如 AI工程)" />
              <input id="bl2-new-cat-note" class="bl2-input" style="font-size:12px;" placeholder="该类专属要求（如：只要研发岗，拒数据标注）" />
              <button id="bl2-new-cat-btn" class="bl2-icon-btn" style="background:#f0fdfa;color:#008f8e;border-color:#99f6e4;white-space:nowrap;">+ 预设</button>
            </div>
            <div id="bl2-cat-box" class="bl2-rec-list"></div>
          </div>
        </div>
      </div>
    `;
    document.body.appendChild(rootEl);
    logListEl = rootEl.querySelector("#bl2-log-list");

    // 绑定顶栏自由拖拽移动 + 记忆坐标
    bindDragMove(rootEl, rootEl.querySelector("#bl2-drag-header"), (l, t) => {
      winBox.left = l;
      winBox.top = t;
      saveWinBox();
    });

    // 绑定右下角自由缩放宽高 + 记忆尺寸
    const resizer = rootEl.querySelector("#bl2-resizer");
    let resizing = false, rsX = 0, rsY = 0, startW = 0, startH = 0;
    resizer.addEventListener("mousedown", (e) => {
      resizing = true;
      const rect = rootEl.getBoundingClientRect();
      rsX = e.clientX; rsY = e.clientY;
      startW = rect.width; startH = rect.height;
      e.preventDefault();
      e.stopPropagation();
    });
    window.addEventListener("mousemove", (e) => {
      if (!resizing) return;
      winBox.width = Math.max(380, Math.min(920, Math.round(startW + (e.clientX - rsX))));
      winBox.height = Math.max(440, Math.min(window.innerHeight - 24, Math.round(startH + (e.clientY - rsY))));
      rootEl.style.width = `${winBox.width}px`;
      rootEl.style.height = `${winBox.height}px`;
    });
    window.addEventListener("mouseup", () => {
      if (!resizing) return;
      resizing = false;
      saveWinBox();
    });

    // 顶部一键放大/适中尺寸切换 & 最小化胶囊
    rootEl.querySelector("#bl2-layout-toggle").onclick = () => {
      winBox.expanded = !winBox.expanded;
      if (winBox.expanded) {
        winBox.width = Math.min(760, window.innerWidth - 40);
        winBox.height = Math.min(720, window.innerHeight - 40);
      } else {
        winBox.width = 490;
        winBox.height = 600;
      }
      syncWindowGeometry();
      saveWinBox();
    };
    rootEl.querySelector("#bl2-collapse-btn").onclick = () => applyLayoutMode("pill");

    // 快捷键 Alt+B 展开/收起
    window.addEventListener("keydown", (e) => {
      if (e.altKey && (e.key === "b" || e.key === "B")) {
        if (!serverOnline) return;
        e.preventDefault();
        applyLayoutMode(layoutMode === "pill" ? "window" : "pill");
      }
    });

    // Tabs 切换
    rootEl.querySelectorAll(".bl2-tab").forEach((btn) => {
      btn.onclick = () => switchTab(btn.dataset.tab);
    });
    rootEl.querySelector("#bl2-pp-box").onclick = () => switchTab("prompt");

    // 试运行 / 正式模式分段按钮
    const segDry = rootEl.querySelector("#bl2-seg-dry");
    const segLive = rootEl.querySelector("#bl2-seg-live");
    function refreshSegUI() {
      segDry.className = "bl2-seg-btn" + (isDryRun ? " active-dry" : "");
      segLive.className = "bl2-seg-btn" + (!isDryRun ? " active-live" : "");
    }
    refreshSegUI();
    segDry.onclick = () => {
      isDryRun = true;
      try { localStorage.setItem("bl2_dry_run", "true"); } catch (_) {}
      refreshSegUI();
      showToast("🧪 已切换为【试运行】模式（不点立即沟通）");
    };
    segLive.onclick = () => {
      isDryRun = false;
      try { localStorage.setItem("bl2_dry_run", "false"); } catch (_) {}
      refreshSegUI();
      showToast("🚀 已切换为【正式自动打招呼】模式");
    };

    // 顶栏模型 & 思考程度快捷切换（立即热生效）
    rootEl.querySelector("#bl2-model-select").onchange = () => {
      saveAllSettings();
    };
    rootEl.querySelector("#bl2-effort-select").onchange = () => {
      saveAllSettings();
    };
    rootEl.querySelector("#bl2-refresh-models").onclick = async () => {
      const btn = rootEl.querySelector("#bl2-refresh-models");
      btn.disabled = true;
      btn.textContent = "⏳";
      try {
        const res = await apiRequest("GET", "/api/models?refresh=1", null, 20000);
        if (res && res.ok && Array.isArray(res.models)) {
          if (serverInfo?.settings) {
            serverInfo.settings.available_models = res.models;
            serverInfo.settings.primary_model = res.primary_model || res.models[0];
            serverInfo.settings.reasoning_effort = res.reasoning_effort || "off";
            serverInfo.settings.llm_mode = res.llm_mode || serverInfo.settings.llm_mode;
            serverInfo.settings.llm_provider_label = res.llm_provider_label || serverInfo.settings.llm_provider_label;
            populateSettingsForm(serverInfo.settings);
          }
          showToast(`✅ 已拉取当前账号全部可用模型：共 ${res.models.length} 个`);
        }
      } catch (e) {
        showToast(`⚠️ 刷新模型列表失败: ${e?.message || e}`);
      } finally {
        btn.disabled = false;
        btn.textContent = "🔄";
      }
    };

    // 自定义添加意向岗位
    const roleAddInp = rootEl.querySelector("#bl2-role-add-input");
    const roleAddBtn = rootEl.querySelector("#bl2-role-add-btn");
    const addCustomRole = () => {
      const val = (roleAddInp.value || "").trim();
      if (!val) return;
      if (!rolePool.includes(val)) rolePool.push(val);
      selectedTargetRoles.add(val);
      roleAddInp.value = "";
      renderRoleChips();
      showToast(`🎯 已添加并勾选意向岗位：${val}（点底部保存即可同步 BOSS 搜索）`);
    };
    roleAddBtn.onclick = addCustomRole;
    roleAddInp.addEventListener("keydown", (e) => { if (e.key === "Enter") addCustomRole(); });

    // 硬性门槛：岗位性质三选一
    rootEl.querySelectorAll(".bl2-seg3-btn").forEach((b) => {
      b.onclick = () => {
        selectedJobType = b.dataset.jt;
        refreshHardFilterUI();
      };
    });

    // 硬性门槛：工作经验多选胶囊
    const expBox = rootEl.querySelector("#bl2-exp-box");
    for (const expOpt of EXP_OPTIONS) {
      const b = document.createElement("button");
      b.className = "bl2-chip bl2-exp-chip";
      b.dataset.exp = expOpt;
      b.textContent = expOpt;
      b.onclick = () => {
        if (expOpt === "不限") {
          selectedExperiences = new Set(["不限"]);
        } else {
          selectedExperiences.delete("不限");
          if (selectedExperiences.has(expOpt)) {
            selectedExperiences.delete(expOpt);
            if (selectedExperiences.size === 0) selectedExperiences.add("不限");
          } else {
            selectedExperiences.add(expOpt);
          }
        }
        refreshHardFilterUI();
      };
      expBox.appendChild(b);
    }
    refreshHardFilterUI();

    // AI 自然语言地区解析
    const regionAiInput = rootEl.querySelector("#bl2-region-ai-input");
    const regionAiBtn = rootEl.querySelector("#bl2-region-ai-btn");
    async function triggerRegionParse() {
      const txt = (regionAiInput.value || "").trim();
      if (!txt) {
        showToast("请先输入想筛选的地区描述，例如：江浙沪排除苏州");
        return;
      }
      regionAiBtn.disabled = true;
      regionAiBtn.textContent = "解析中...";
      try {
        const res = await apiRequest("POST", "/api/parse_regions", { text: txt }, 30000);
        if (res && res.ok) {
          if (serverInfo) serverInfo.settings = res.settings;
          populateSettingsForm(res.settings);
          regionAiInput.value = "";
          showToast(`✨ AI 已解析并勾选 ${(res.regions || []).length} 个地区：${(res.regions || []).join("、")}`);
          syncBossNativeFilters(false);
        } else {
          showToast(`❌ 解析失败：${res?.error || "未知错误"}`);
        }
      } catch (_) {
        showToast("❌ 请求失败：请确认本地服务在线");
      } finally {
        regionAiBtn.disabled = false;
        regionAiBtn.textContent = "✨ AI解析";
      }
    }
    regionAiBtn.onclick = triggerRegionParse;
    regionAiInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") triggerRegionParse();
    });

    // Prompt 快捷芯片
    const chipBox = rootEl.querySelector("#bl2-chip-box");
    const promptInput = rootEl.querySelector("#bl2-prompt-input");
    for (const c of PROMPT_CHIPS) {
      const b = document.createElement("button");
      b.className = "bl2-chip";
      b.textContent = c.label;
      b.onclick = () => {
        promptInput.value = promptInput.value.trimEnd() + c.text;
        promptInput.focus();
      };
      chipBox.appendChild(b);
    }

    // 滑块数值实时联动
    const bindRange = (id, valId, fmt) => {
      const el = rootEl.querySelector(id);
      const vEl = rootEl.querySelector(valId);
      el.oninput = () => { vEl.textContent = fmt(el.value); };
    };
    bindRange("#bl2-min-score", "#bl2-min-score-val", (v) => `${v} 分`);
    bindRange("#bl2-batch-size", "#bl2-batch-size-val", (v) => `${v} 个/批`);
    bindRange("#bl2-greet-gap", "#bl2-greet-gap-val", (v) => `约 ${parseFloat(v).toFixed(1)} 秒`);
    bindRange("#bl2-daily-lim", "#bl2-daily-lim-val", (v) => `${v} 次/天`);
    bindRange("#bl2-hourly-lim", "#bl2-hourly-lim-val", (v) => `${v} 次/小时`);
    bindRange("#bl2-sess-lim", "#bl2-sess-lim-val", (v) => `${v} 次`);

    // 速度预设档位
    rootEl.querySelectorAll(".bl2-preset-btn").forEach((btn) => {
      btn.onclick = () => {
        const p = btn.dataset.preset;
        if (p === "safe") {
          rootEl.querySelector("#bl2-batch-chk").checked = true;
          rootEl.querySelector("#bl2-batch-size").value = 8;
          rootEl.querySelector("#bl2-greet-gap").value = 6.0;
          rootEl.querySelector("#bl2-daily-lim").value = 60;
        } else if (p === "balanced") {
          rootEl.querySelector("#bl2-batch-chk").checked = true;
          rootEl.querySelector("#bl2-batch-size").value = 10;
          rootEl.querySelector("#bl2-greet-gap").value = 3.8;
          rootEl.querySelector("#bl2-daily-lim").value = 85;
        } else if (p === "fast") {
          rootEl.querySelector("#bl2-batch-chk").checked = true;
          rootEl.querySelector("#bl2-batch-size").value = 14;
          rootEl.querySelector("#bl2-greet-gap").value = 2.4;
          rootEl.querySelector("#bl2-daily-lim").value = 110;
        }
        rootEl.querySelector("#bl2-batch-size").oninput();
        rootEl.querySelector("#bl2-greet-gap").oninput();
        rootEl.querySelector("#bl2-daily-lim").oninput();
        saveAllSettings();
      };
    });

    rootEl.querySelector("#bl2-save-prompt").onclick = () => saveAllSettings(true);
    rootEl.querySelector("#bl2-save-speed").onclick = () => saveAllSettings(false);
    rootEl.querySelector("#bl2-save-persona").onclick = () => saveAllSettings(false);

    // 人物肖像：PDF 上传解析 & 文字 AI 解析
    const pdfInput = rootEl.querySelector("#bl2-pdf-file");
    const pdfLabel = rootEl.querySelector("#bl2-pdf-label");
    const personaRaw = rootEl.querySelector("#bl2-persona-raw");
    const personaBtn = rootEl.querySelector("#bl2-persona-ai-btn");

    async function runPersonaParse(payload) {
      personaBtn.disabled = true;
      personaBtn.textContent = "解析中...";
      pdfLabel.textContent = "⏳ 正在用本地免费大模型提取简历肖像，请稍候...";
      try {
        const res = await apiRequest("POST", "/api/parse_persona", payload, 45000);
        if (res && res.ok && res.persona) {
          const p = res.persona;
          const setV = (sel, v) => { const el = rootEl.querySelector(sel); if (el && v) el.value = v; };
          setV("#bl2-p-name", p.name);
          setV("#bl2-p-age", p.age);
          setV("#bl2-p-edu", p.education);
          setV("#bl2-p-years", p.work_years);
          setV("#bl2-p-school", p.school_major);
          setV("#bl2-p-skills", p.skills);
          setV("#bl2-p-intern", p.internships);
          setV("#bl2-p-proj", p.work_projects);
          setV("#bl2-p-summary", p.target_summary);
          showToast(`✨ 肖像提取完成（${res.elapsed_sec}s）！请核对微调后点底部「保存」生效`);
        } else {
          showToast(`❌ 提取失败：${res?.error || "未知错误"}`);
        }
      } catch (_) {
        showToast("❌ 请求失败：请确认本地服务已启动");
      } finally {
        personaBtn.disabled = false;
        personaBtn.textContent = "✨ AI解析";
        pdfLabel.textContent = "点击上传 PDF 简历（本地解析，不上传第三方）";
        pdfInput.value = "";
      }
    }

    pdfInput.onchange = () => {
      const file = pdfInput.files && pdfInput.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = () => {
        runPersonaParse({ pdf_base64: String(reader.result || ""), filename: file.name });
      };
      reader.readAsDataURL(file);
    };

    personaBtn.onclick = () => {
      const txt = (personaRaw.value || "").trim();
      if (!txt) {
        showToast("请先粘贴简历或自我介绍文字，或直接上传 PDF");
        return;
      }
      runPersonaParse({ text: txt });
    };

    // 日志过滤 & 清空
    rootEl.querySelectorAll(".bl2-fpill").forEach((fp) => {
      fp.onclick = () => {
        logFilter = fp.dataset.f;
        rootEl.querySelectorAll(".bl2-fpill").forEach((x) => x.classList.toggle("active", x === fp));
        logListEl.querySelectorAll(".bl2-log-card").forEach((c) => {
          c.style.display = logFilter === "all" || c.dataset.cat === logFilter ? "" : "none";
        });
      };
    });
    rootEl.querySelector("#bl2-clear-log").onclick = () => { logListEl.innerHTML = ""; };

    // 历史记录搜索 & 导出 CSV
    const recQ = rootEl.querySelector("#bl2-rec-q");
    rootEl.querySelector("#bl2-rec-btn").onclick = () => loadRecentRecords(recQ.value);
    recQ.addEventListener("keydown", (e) => {
      if (e.key === "Enter") loadRecentRecords(recQ.value);
    });
    rootEl.querySelector("#bl2-export-csv").onclick = () => {
      window.open(`${API_BASE}/api/export_csv`, "_blank");
      showToast("⬇ 正在下载全部打招呼记录 CSV...");
    };

    // 记录页子视图切换：明细 ⇄ 岗位分类统计 & 备注
    const stList = rootEl.querySelector("#bl2-subtab-list");
    const stCats = rootEl.querySelector("#bl2-subtab-cats");
    const vRec = rootEl.querySelector("#bl2-rec-view");
    const vCat = rootEl.querySelector("#bl2-cat-view");
    stList.onclick = () => {
      stList.className = "bl2-seg-btn active-live";
      stCats.className = "bl2-seg-btn";
      vRec.style.display = "flex";
      vCat.style.display = "none";
      loadRecentRecords(recQ.value);
    };
    stCats.onclick = () => {
      stCats.className = "bl2-seg-btn active-live";
      stList.className = "bl2-seg-btn";
      vRec.style.display = "none";
      vCat.style.display = "flex";
      loadCategoryStats();
    };
    rootEl.querySelector("#bl2-cat-refresh").onclick = loadCategoryStats;
    const backfillBtn = rootEl.querySelector("#bl2-backfill-cat");
    backfillBtn.onclick = async () => {
      backfillBtn.disabled = true;
      backfillBtn.textContent = "⏳ 正在调用免费 AI 批量归类历史记录（约10秒）...";
      try {
        const res = await apiRequest("POST", "/api/backfill_categories", { limit: 100 }, 120000);
        if (res && res.ok) {
          showToast(`✅ 已归类 ${res.classified} 条历史岗位（剩余未归类 ${res.remaining} 条）`);
          loadCategoryStats();
        } else {
          showToast(`❌ 归类失败：${res?.error || "未知错误"}`);
        }
      } catch (_) {
        showToast("❌ 请求超时或本地服务未响应");
      } finally {
        backfillBtn.disabled = false;
        backfillBtn.textContent = "✨ 一键 AI 归类历史岗位（每次100条）";
      }
    };
    rootEl.querySelector("#bl2-new-cat-btn").onclick = async () => {
      const cName = (rootEl.querySelector("#bl2-new-cat-name").value || "").trim();
      const cNote = (rootEl.querySelector("#bl2-new-cat-note").value || "").trim();
      if (!cName || !cNote) {
        showToast("请填写大类名称和对应的筛选备注");
        return;
      }
      try {
        const r = await apiRequest("POST", "/api/category_notes", { category: cName, note: cNote });
        if (r && r.ok) {
          rootEl.querySelector("#bl2-new-cat-name").value = "";
          rootEl.querySelector("#bl2-new-cat-note").value = "";
          showToast(`✅ 已添加「${cName}」分类备注`);
          loadCategoryStats();
        }
      } catch (_) {
        showToast("❌ 添加分类备注失败");
      }
    };

    // 开始 / 暂停 / 关停服务
    const runBtn = rootEl.querySelector("#bl2-run-btn");
    runBtn.onclick = () => {
      if (isRunning) {
        isRunning = false;
        runBtn.textContent = "▶ 继续智能筛选";
        runBtn.classList.remove("running");
        updateMetricsUI(serverInfo);
        showToast("⏸ 已暂停筛选");
      } else {
        isRunning = true;
        runBtn.textContent = "⏸ 暂停运行";
        runBtn.classList.add("running");
        updateMetricsUI(serverInfo);
        runFastPipeline();
      }
    };

    rootEl.querySelector("#bl2-stop-srv").onclick = async () => {
      isRunning = false;
      try {
        await apiRequest("POST", "/api/shutdown", { reason: "工作台点击收工关服务" }, 5000);
      } catch (_) {}
      serverOnline = false;
      applyLayoutMode(layoutMode);
    };
  }

  // ==================== BOSS 页面 DOM 操作 & 弹窗处理 ====================
  function checkPageRisk() {
    const url = location.href;
    if (url.includes("verify-slider") || url.includes("safe/verify")) return "触发 BOSS 安全滑块验证页";
    const sels = [".dialog-wrap", ".boss-popup__wrapper", ".geetest_panel", ".verify-slider", ".toast"];
    const text = sels.map((s) => [...document.querySelectorAll(s)].map((e) => e.innerText || "").join(" ")).join(" ");
    for (const kw of LIMIT_KWS) if (text.includes(kw)) return `触发官方上限：${kw}`;
    for (const kw of CAPTCHA_KWS) if (text.includes(kw)) return `触发风控验证弹窗：${kw}`;
    return null;
  }

  function findStayButton() {
    const candidates = document.querySelectorAll(
      ".greet-boss-dialog a, .greet-boss-dialog button, .dialog-wrap a, .dialog-wrap button, .default-btn.cancel-btn, .cancel-btn, .boss-popup__wrapper a, .boss-popup__wrapper button"
    );
    for (const el of candidates) {
      if ((el.textContent || "").trim() === "留在此页" && el.offsetParent !== null) return el;
    }
    for (const el of document.querySelectorAll("a, button, span")) {
      if ((el.textContent || "").trim() === "留在此页" && el.offsetParent !== null) return el;
    }
    return null;
  }

  async function dismissModal() {
    const deadline = Date.now() + 2600;
    while (Date.now() < deadline) {
      const stayBtn = findStayButton();
      if (stayBtn) {
        await sleep(randRange(160, 320));
        stayBtn.click();
        await sleep(randRange(180, 300));
        if (!findStayButton()) return;
        const closeIcon = document.querySelector(".greet-boss-dialog .icon-close, .dialog-wrap .icon-close, .boss-popup__close");
        if (closeIcon) closeIcon.click();
        await sleep(200);
        return;
      }
      await sleep(120);
    }
  }

  async function waitForDetailReady(prevJd, maxWaitMs = 1250) {
    const deadline = Date.now() + maxWaitMs;
    await sleep(220);
    while (Date.now() < deadline) {
      const cur = extractDetail();
      if (cur.jd_text && cur.jd_text !== prevJd && cur.chat_btn_text) {
        return cur;
      }
      await sleep(100);
    }
    return extractDetail();
  }

  function decodeBossSalary(str) {
    if (!str) return "";
    // BOSS 直聘薪资字体私有区字符 U+E031~U+E03A 对应数字 0~9
    return str.replace(/[\uE031-\uE03A]/g, (ch) => String(ch.charCodeAt(0) - 0xE031));
  }

  function extractCard(card) {
    const pick = (sels) => {
      for (const s of sels) {
        const n = card.querySelector(s);
        if (n && n.textContent && n.textContent.trim()) return n.textContent.trim();
      }
      return "";
    };
    const tags = [...card.querySelectorAll(".tag-list li, .job-tag, .tag")]
      .map((n) => (n.textContent || "").trim())
      .filter(Boolean);
    const exp = tags.find((t) => /(应届|不限|年|在校)/.test(t)) || "";
    const edu = tags.find((t) => /(本科|硕士|博士|大专|学历)/.test(t)) || "";
    const imgAlt = card.querySelector(".job-tag-icon")?.getAttribute("alt") || "";
    return {
      job_name: pick([".job-name", ".job-title"]),
      salary: decodeBossSalary(pick([".salary", ".job-salary"])),
      company_name: pick([".company-name", ".boss-name"]),
      location: pick([".job-area", ".company-location", ".job-address-desc"]),
      experience: exp,
      education: edu,
      tags_text: [imgAlt, ...tags].filter(Boolean).join(" "),
    };
  }

  function extractDetail() {
    const online = document.querySelector(".boss-online-tag");
    let active = "未知";
    if (online && online.textContent.trim()) {
      active = online.textContent.trim();
    } else {
      const actEl = document.querySelector(".boss-active-time");
      if (actEl && actEl.textContent.trim()) active = actEl.textContent.trim();
    }
    const jdEl = document.querySelector(".job-detail-body .desc, .job-sec-text, .job-detail-body");
    const hrEl = document.querySelector(".boss-info-attr, .job-boss-info .name");
    const btn = document.querySelector("a.op-btn-chat");
    return {
      active_status: active,
      jd_text: jdEl ? (jdEl.innerText || "").trim() : "",
      hr_info: hrEl ? (hrEl.innerText || "").replace(/\s+/g, " ").trim() : "",
      chat_btn_text: btn ? (btn.textContent || "").trim() : "",
    };
  }

  function setLiveStatus(text) {
    if (!rootEl) return;
    const sub = rootEl.querySelector("#bl2-model-sub");
    if (sub) sub.textContent = text;
  }

  function scrollJobList() {
    const cards = document.querySelectorAll("li.job-card-box");
    const lastCard = cards.length ? cards[cards.length - 1] : null;
    if (lastCard) {
      // 1. 直接将最后一张卡片滚入视口底部，强制触发 BOSS 的懒加载监听
      lastCard.scrollIntoView({ behavior: "smooth", block: "end" });
      // 2. 向上寻找真正可滚动的父容器并向下滚动
      let p = lastCard.parentElement;
      while (p && p !== document.body) {
        const st = window.getComputedStyle(p);
        if (/(auto|scroll)/.test(st.overflowY) && p.scrollHeight > p.clientHeight + 20) {
          p.scrollBy({ top: 900, behavior: "smooth" });
          break;
        }
        p = p.parentElement;
      }
    }
    // 3. 兜底：若页面本身是 window 滚动，同步滚 window
    window.scrollBy({ top: 900, behavior: "smooth" });
  }

  async function stopPipeline(reason, autoShutdown = false) {
    isRunning = false;
    if (rootEl) {
      const runBtn = rootEl.querySelector("#bl2-run-btn");
      if (runBtn) {
        runBtn.textContent = "▶ 开始智能筛选";
        runBtn.classList.remove("running");
      }
    }
    updateMetricsUI(serverInfo);
    addDecisionCard({ title: "已停止运行", badge: "系统通知", desc: reason, category: "err" });
    showToast(`🛑 ${reason}`);
    if (autoShutdown) {
      try {
        await apiRequest("POST", "/api/shutdown", { reason }, 5000);
        setTimeout(() => {
          serverOnline = false;
          applyLayoutMode(layoutMode);
        }, 2400);
      } catch (_) {}
    }
  }

  // ==================== 两级 AI 高效流水线（批量预筛 + 完整 JD 终审） ====================
  async function runFastPipeline() {
    let emptyScrolls = 0;
    const cfg = serverInfo?.settings || {};
    let sessionCount = serverInfo?.limits?.session_greeted || 0;
    const brkEvery = cfg.break_every_n || [18, 25];
    nextBreakAt = sessionCount + Math.floor(randRange(brkEvery[0], brkEvery[1]));

    while (isRunning) {
      const risk = checkPageRisk();
      if (risk) {
        await stopPipeline(risk, false);
        return;
      }

      const allDomCards = [...document.querySelectorAll("li.job-card-box")];
      if (!allDomCards.length) {
        await stopPipeline("当前页面未找到职位列表卡片，请先进入「职位」搜索或推荐页", false);
        return;
      }

      // 收集本轮尚未扫描的新卡片
      const freshItems = [];
      for (const domCard of allDomCards) {
        const info = extractCard(domCard);
        const key = `${info.company_name}|${info.job_name}|${info.location}`;
        if (!info.job_name || seenKeys.has(key)) continue;
        seenKeys.add(key);
        freshItems.push({ domCard, info });
      }

      if (!freshItems.length) {
        emptyScrolls++;
        if (emptyScrolls >= 5) {
          // 如果勾选了多个意向岗位，自动轮换到下一个意向岗位并续跑
          const rolesArr = [...selectedTargetRoles];
          if (rolesArr.length > 1) {
            const curQ = new URL(location.href).searchParams.get("query") || "";
            const curIdx = rolesArr.indexOf(curQ);
            const nextIdx = curIdx >= 0 ? curIdx + 1 : 1;
            if (nextIdx < rolesArr.length) {
              const nextRole = rolesArr[nextIdx];
              sessionStorage.setItem("bl2_auto_resume", "1");
              addDecisionCard({
                title: `🔄 自动轮换下一个意向岗位：${nextRole}`,
                badge: `${nextIdx + 1}/${rolesArr.length}`,
                desc: `当前岗位列表已到底部，正在自动切换 BOSS 搜索词为「${nextRole}」并继续运行...`,
                category: "warn",
              });
              syncBossNativeFilters(true, nextRole);
              return;
            }
          }
          await stopPipeline("当前所有意向岗位列表均已到底部，本次任务完成", false);
          return;
        }
        setLiveStatus(`📜 正在向下滚动加载更多职位（第 ${emptyScrolls}/5 次）...`);
        scrollJobList();
        await sleep(randRange(1800, 2800));
        continue;
      }
      emptyScrolls = 0;

      const curSettings = serverInfo?.settings || {};
      const batchSize = Math.max(4, parseInt(curSettings.batch_size || 8, 10));

      // 按 batchSize 切片执行【第一级：批量卡片预筛（零 DOM 点击！）】
      for (let offset = 0; offset < freshItems.length; offset += batchSize) {
        if (!isRunning) return;
        const slice = freshItems.slice(offset, offset + batchSize);
        scannedCount += slice.length;
        updateMetricsUI(serverInfo);
        setLiveStatus(`⏳ 正在批量 AI 预筛本批 ${slice.length} 张岗位卡片...`);

        let preRes;
        try {
          preRes = await apiRequest("POST", "/api/batch_precheck", {
            cards: slice.map((x) => x.info),
          }, 65000);
        } catch (err) {
          const msg = err?.message || "unknown";
          if (msg === "timeout") {
            addDecisionCard({
              title: "⚠️ 本批 AI 预筛超时，已自动跳过预筛继续运行",
              badge: "自动恢复",
              desc: `本批 ${slice.length} 张卡预筛超时（建议在「⚡风控」把单批数调为 6~8），不影响继续运行`,
              category: "warn",
            });
            preRes = { results: slice.map((_, idx) => ({ index: idx, keep: true, stage: "TIMEOUT_PASS", reason: "预筛超时降级终审" })), elapsed_sec: 0 };
          } else {
            await stopPipeline(`本地服务连接异常 (${msg})`, false);
            return;
          }
        }

        if (preRes.should_stop) {
          await stopPipeline(preRes.reason || "已达配额上限", true);
          return;
        }

        const decisions = preRes.results || [];
        const survivors = [];
        let batchSkipCount = 0;

        for (let i = 0; i < slice.length; i++) {
          const item = slice[i];
          const dec = decisions[i] || { keep: true, stage: "PASS", reason: "" };
          item.job_uid = dec.job_uid;
          item.company_norm = dec.company_norm;
          if (dec.keep) {
            survivors.push(item);
          } else {
            batchSkipCount++;
            const badgeMap = {
              L0_DEDUP: "历史去重",
              HARD_FILTER: "硬筛跳过",
              BATCH_SKIP: "AI预筛跳过",
            };
            addDecisionCard({
              title: `${item.info.company_name} · ${item.info.job_name}`,
              badge: badgeMap[dec.stage] || "预筛跳过",
              desc: `${item.info.salary || ""} ${item.info.experience || ""} ｜ ${dec.reason}`,
              category: "skip",
            });
          }
        }

        if (preRes.elapsed_sec > 0) {
          addDecisionCard({
            title: `⚡ 批量预筛完成（${slice.length} 张卡 → 保留 ${survivors.length} 张）`,
            badge: `${preRes.elapsed_sec}s`,
            desc: `零点击快速跳过了 ${batchSkipCount} 个不符/重复岗位，正在对 ${survivors.length} 个候选岗位做完整 JD 终审`,
            category: "ai",
          });
        }

        // 【第二级：仅对预筛幸存卡片点开详情做完整 JD 终审】
        for (const cand of survivors) {
          if (!isRunning) return;
          const riskNow = checkPageRisk();
          if (riskNow) {
            await stopPipeline(riskNow, false);
            return;
          }

          // 确保无残留弹窗遮挡
          const leftover = findStayButton();
          if (leftover) {
            leftover.click();
            await sleep(400);
          }

          const prevJd = extractDetail().jd_text;
          cand.domCard.scrollIntoView({ behavior: "smooth", block: "center" });
          await sleep(randRange(140, 260));
          cand.domCard.click();
          const detail = await waitForDetailReady(prevJd, 1250);
          if (detail.chat_btn_text !== "立即沟通") {
            addDecisionCard({
              title: `${cand.info.company_name} · ${cand.info.job_name}`,
              badge: "已沟通过",
              desc: `按钮状态为「${detail.chat_btn_text || "不可沟通"}」，自动跳过`,
              category: "skip",
            });
            continue;
          }

          let evalRes;
          setLiveStatus(`🎯 正在 AI 终审完整 JD：${cand.info.company_name} · ${cand.info.job_name}`);
          try {
            evalRes = await apiRequest("POST", "/api/evaluate", {
              ...cand.info,
              ...detail,
              job_uid: cand.job_uid,
              company_norm: cand.company_norm,
            }, 55000);
          } catch (err) {
            const msg = err?.message || "unknown";
            if (msg === "timeout") {
              addDecisionCard({
                title: `${cand.info.company_name} · ${cand.info.job_name}`,
                badge: "终审超时跳过",
                desc: "免费模型单次响应超时，已自动跳过本岗位继续下一个",
                category: "warn",
              });
              continue;
            }
            await stopPipeline(`JD 终审请求失败或服务断开 (${msg})`, false);
            return;
          }

          if (evalRes.should_stop) {
            await stopPipeline(evalRes.reason || "已达配额上限", true);
            return;
          }

          const catTag = evalRes.category ? `[${evalRes.category}${evalRes.sub_category ? "/" + evalRes.sub_category : ""}] ` : "";
          if (!evalRes.passed) {
            addDecisionCard({
              title: `${cand.info.company_name} · ${cand.info.job_name}`,
              badge: `终审淘汰 ${evalRes.score}分`,
              desc: `${catTag}${cand.info.salary} ｜ ${evalRes.reason} (${evalRes.elapsed_sec}s)`,
              category: "ai",
            });
            await sleep(randRange(140, 280));
            continue;
          }

          // AI 推理本身耗时已充当阅读时间，仅在推理极快时补足最低阅读停顿
          const readDelay = (serverInfo?.settings?.read_jd_delay) || [1.0, 1.8];
          const minReadMs = randRange(readDelay[0] * 1000, readDelay[1] * 1000);
          const spentMs = (evalRes.elapsed_sec || 0) * 1000;
          if (minReadMs - spentMs > 200) {
            await sleep(minReadMs - spentMs);
          }

          if (isDryRun) {
            addDecisionCard({
              title: `🧪 [试运行命中] ${cand.info.company_name} · ${cand.info.job_name}`,
              badge: `AI ${evalRes.score}分`,
              desc: `${cand.info.salary} · ${cand.info.location} ｜ ${evalRes.reason}`,
              category: "warn",
            });
            continue;
          }

          const chatBtn = document.querySelector("a.op-btn-chat");
          if (!chatBtn || chatBtn.textContent.trim() !== "立即沟通") continue;
          chatBtn.click();
          await dismissModal();

          const recRes = await apiRequest("POST", "/api/record", {
            ...cand.info,
            ...detail,
            job_uid: cand.job_uid,
            company_norm: cand.company_norm,
            ai_score: evalRes.score,
            ai_reason: evalRes.reason,
            category: evalRes.category || "",
            sub_category: evalRes.sub_category || "",
          });

          if (recRes.stats && serverInfo) {
            serverInfo.stats = recRes.stats;
            serverInfo.limits.session_greeted = recRes.session_greeted;
            updateMetricsUI(serverInfo);
          }
          sessionCount = recRes.session_greeted || sessionCount + 1;

          addDecisionCard({
            title: `✅ ${cand.info.company_name} · ${cand.info.job_name}`,
            badge: `已沟通 · ${evalRes.score}分`,
            desc: `${cand.info.salary} · ${cand.info.location} ｜ ${evalRes.reason}`,
            category: "ok",
          });

          if (recRes.should_stop) {
            await stopPipeline(recRes.stop_reason || "已达今日/本次安全上限，自动收工", true);
            return;
          }

          const greetGap = (serverInfo?.settings?.after_greet_delay) || [2.8, 5.2];
          const brkDur = (serverInfo?.settings?.break_duration_sec) || [30, 60];
          if (sessionCount >= nextBreakAt) {
            const sec = Math.floor(randRange(brkDur[0], brkDur[1]));
            addDecisionCard({
              title: `☕ 防风控阶段休息 ${sec} 秒`,
              badge: `已沟通 ${sessionCount} 个`,
              desc: "模拟真人浏览停顿，降低连续打招呼行为特征...",
              category: "warn",
            });
            await sleep(sec * 1000);
            nextBreakAt = sessionCount + Math.floor(randRange(brkEvery[0], brkEvery[1]));
          } else {
            await sleep(randRange(greetGap[0] * 1000, greetGap[1] * 1000));
          }
        }
      }

      scrollJobList();
      await sleep(randRange(850, 1350));
    }
  }

  // ==================== 心跳检测 ====================
  async function heartbeat() {
    try {
      const res = await apiRequest("GET", "/api/health", null, 2200);
      if (res && res.ok) {
        const firstConnect = !serverOnline;
        serverOnline = true;
        serverInfo = res;
        buildStudioUI();
        updateMetricsUI(res);
        if (firstConnect || !settingsLoaded) {
          settingsLoaded = true;
          populateSettingsForm(res.settings);
          applyLayoutMode(layoutMode);
          addDecisionCard({
            title: "已连接本地免费 AI 选岗服务",
            badge: "v2.0 就绪",
            desc: "可在「✍️ 选岗要求」随时用自然语言修改筛选标准，按 Alt+B 一键收起/展开面板。",
            category: "ok",
          });
          // 若是刚自动轮换了下一个意向岗位，页面加载后自动续跑
          if (sessionStorage.getItem("bl2_auto_resume") === "1") {
            sessionStorage.removeItem("bl2_auto_resume");
            setTimeout(() => {
              if (!isRunning && rootEl) {
                const runBtn = rootEl.querySelector("#bl2-run-btn");
                if (runBtn) runBtn.click();
              }
            }, 1500);
          }
        }
        return;
      }
    } catch (_) {}

    if (serverOnline) {
      serverOnline = false;
      isRunning = false;
      applyLayoutMode(layoutMode);
    }
  }

  heartbeat();
  setInterval(heartbeat, 4000);
})();
