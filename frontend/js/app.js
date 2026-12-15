import { api } from "./api.js?v=20261213v5";
import {
  attachTooltipListeners,
  getCompareColor,
  renderFinancialChart,
  renderRadarChart,
  renderScoreRing,
  renderValuationBandChart,
} from "./charts.js?v=20261213v5";
import {
  DQ_STATUS_META,
  PILLAR_META,
  escapeHtml,
  fmtLargeUSD,
  fmtPct,
  fmtPrice,
  fmtRatio,
  fmtTimestamp,
  gradeClass,
  scoreColor,
  sectorLabel,
  valStatusClass,
} from "./formatters.js?v=20261213v5";

const state = {
  view: "screener", // screener | detail | industry | compare | quality | biweekly | watchlist
  presets: [],
  sectors: [],
  savedFilters: [],
  activePreset: "all",
  filters: {
    query: "",
    sector: "ALL",
    max_pe: "",
    min_roe: "",
    min_roic: "",
    min_f_score: "",
    min_revenue_growth: "",
    min_gross_margin: "",
    max_debt_to_equity: "",
    min_dividend_yield: "",
    min_score: "",
    min_lawrence_score: "",
    lawrence_eligible_only: false,
    valuation_status: "ALL",
    sort_by: "score",
    sort_dir: "desc",
  },
  screenerData: null,
  selectedTicker: "AAPL",
  detailStock: null,
  detailChartTab: "rev_ni",
  detailPeriodTab: "annual", // annual | quarterly | ttm
  revisionWindow: "30d",
  dcfParams: null,
  industryData: null,
  selectedIndustry: "Information Technology",
  compareTickers: ["AAPL", "MSFT", "NVDA"],
  compareItems: [],
  qualityData: null,
  biweeklyData: null,
  watchlistItems: [],
  watchlistSet: new Set(),
  storageInfo: null,
  syncing: false,
};

let dcfTimer = null;

function toast(message, type = "info") {
  const container = document.getElementById("toast-container");
  if (!container) return;
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 0.25s ease";
    setTimeout(() => el.remove(), 260);
  }, 3400);
}

function openInspectorModal(title, subtitle, bodyHtml) {
  const modal = document.getElementById("inspector-modal");
  if (!modal) return;
  document.getElementById("inspector-modal-title").textContent = title;
  document.getElementById("inspector-modal-sub").textContent = subtitle || "";
  document.getElementById("inspector-modal-body").innerHTML = bodyHtml;
  modal.hidden = false;
}

function closeInspectorModal() {
  const modal = document.getElementById("inspector-modal");
  if (modal) modal.hidden = true;
}

function updateNavBadges() {
  const cb = document.getElementById("compare-count-badge");
  const wb = document.getElementById("watchlist-count-badge");
  if (cb) cb.textContent = String(state.compareTickers.length);
  if (wb) wb.textContent = String(state.watchlistItems.length);
}

function setActiveNav(view) {
  state.view = view;
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === view);
  });
}

function updateSyncIndicator(syncState, secCount = null, totalCount = null) {
  const dot = document.getElementById("conn-dot");
  const lbl = document.getElementById("conn-label");
  if (!lbl) return;
  if (dot) dot.style.background = syncState?.in_progress ? "var(--amber)" : "var(--green)";
  const ver = syncState?.data_version ? `v${syncState.data_version}` : "";
  if (syncState?.in_progress) {
    lbl.textContent = `同步中 ${syncState.completed ?? 0}/${syncState.total ?? 0}${ver ? ` · ${ver}` : ""}`;
    return;
  }
  const secPart = secCount !== null && totalCount !== null ? `SEC ${secCount}/${totalCount}` : "已連線";
  const lastDone = syncState?.last_completed_at ? ` · ${fmtTimestamp(syncState.last_completed_at)}` : "";
  lbl.textContent = `${secPart}${ver ? ` · ${ver}` : ""}${lastDone}`;
}

function fmtScoreOrUnrated(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) {
    return `<span class="muted">未評</span>`;
  }
  return Number(val).toFixed(1);
}

function marketCapMethodTag(method, label, compact = false) {
  if (!method || method === "direct") return "";
  if (method === "derived") {
    return `<span class="val-tag val-fair" style="font-size:10px;padding:1px 5px" title="有效報價 × SEC 核實在外普通股數">${compact ? "推算" : "推算市值"}</span>`;
  }
  if (method === "stale") {
    return `<span class="val-tag val-expensive" style="font-size:10px;padding:1px 5px" title="最近抓取失敗，保留上次有效實盤舊值供查閱（不計入正式初篩）">${compact ? "舊值待覆核" : "保留舊值（待覆核）"}</span>`;
  }
  if (method === "seed_template") {
    return `<span class="val-tag val-muted" style="font-size:10px;padding:1px 5px" title="預載樣板市值，待同步實盤前不通過初篩">${compact ? "樣板" : "預載樣板"}</span>`;
  }
  return `<span class="val-tag val-muted" style="font-size:10px;padding:1px 5px">${escapeHtml(label || "未知")}</span>`;
}

function renderUnlockImpactBanner(unlockImpact, btnIdPrefix) {
  if (!unlockImpact || !unlockImpact.length) return "";
  const top = unlockImpact[0];
  const allTickers = [...new Set(unlockImpact.flatMap((u) => u.tickers || []))];
  return `
    <div class="warn-banner" style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:16px">
      <div>
        <strong>差 1 項即可完成 8/8 初篩影響分析：</strong>
        ${unlockImpact
          .map(
            (u) =>
              `若補齊「<strong>${escapeHtml(u.label)}</strong>」，<strong class="mono">${u.count}</strong> 檔可完成 8/8 初篩（${escapeHtml((u.tickers || []).join(", "))}）`
          )
          .join(" ｜ ")}
      </div>
      <button class="btn btn-primary btn-sm" id="${btnIdPrefix}-retry-unlock-btn" data-retry-tickers="${escapeHtml(allTickers.join(","))}">↻ 一鍵重試缺失欄位 (${allTickers.length})</button>
    </div>
  `;
}

async function checkBackendConnection() {
  const dot = document.getElementById("conn-dot");
  const lbl = document.getElementById("conn-label");
  try {
    const h = await api.health();
    state.storageInfo = h.storage || null;
    updateSyncIndicator(h.sync_state, h.sec_verified_count, h.universe_size);
  } catch {
    if (dot) dot.style.background = "var(--red)";
    if (lbl) lbl.textContent = "後端未連線";
  }
}

function cleanFilterPayload(raw) {
  const payload = {
    sort_by: raw.sort_by || "score",
    sort_dir: raw.sort_dir || "desc",
    lawrence_eligible_only: Boolean(raw.lawrence_eligible_only),
  };
  if (raw.query && raw.query.trim()) payload.query = raw.query.trim();
  if (raw.sector && raw.sector !== "ALL") payload.sector = raw.sector;
  if (raw.valuation_status && raw.valuation_status !== "ALL") payload.valuation_status = raw.valuation_status;

  const numKeys = [
    "max_pe",
    "min_roe",
    "min_roic",
    "min_f_score",
    "min_revenue_growth",
    "min_gross_margin",
    "max_debt_to_equity",
    "min_dividend_yield",
    "min_score",
    "min_lawrence_score",
  ];
  numKeys.forEach((k) => {
    if (raw[k] !== "" && raw[k] !== null && raw[k] !== undefined && !Number.isNaN(Number(raw[k]))) {
      payload[k] = Number(raw[k]);
    }
  });
  return payload;
}

async function loadWatchlistState() {
  try {
    const res = await api.getWatchlist();
    state.watchlistItems = res.items || [];
    state.watchlistSet = new Set(state.watchlistItems.map((i) => i.ticker));
    updateNavBadges();
  } catch (err) {
    console.error(err);
  }
}

async function loadSavedFilters() {
  try {
    state.savedFilters = await api.getSavedFilters();
  } catch {
    state.savedFilters = [];
  }
}

async function toggleWatchlist(ticker) {
  const sym = ticker.toUpperCase();
  try {
    if (state.watchlistSet.has(sym)) {
      await api.removeWatchlist(sym);
      toast(`已將 ${sym} 從自選股清單移除`, "info");
    } else {
      await api.addWatchlist(sym, null, "");
      toast(`已加入自選股清單：${sym}`, "success");
    }
    await loadWatchlistState();
    renderCurrentView();
  } catch (err) {
    toast(err.message, "error");
  }
}

function toggleCompareTicker(ticker) {
  const sym = ticker.toUpperCase();
  const idx = state.compareTickers.indexOf(sym);
  if (idx >= 0) {
    state.compareTickers.splice(idx, 1);
    toast(`已移出比較清單：${sym}`, "info");
  } else {
    if (state.compareTickers.length >= 4) {
      toast("最多同時並排比較 4 檔美股，請先移除一檔", "error");
      return;
    }
    state.compareTickers.push(sym);
    toast(`已加入比較清單：${sym}`, "success");
  }
  updateNavBadges();
  renderCurrentView();
}

async function openStockDetail(ticker, forceRefresh = false) {
  const sym = ticker.toUpperCase().trim().replace(/^\$/, "");
  if (!sym) return;
  state.selectedTicker = sym;
  setActiveNav("detail");

  const main = document.getElementById("main-content");
  main.innerHTML = `
    <div class="loading-shell">
      <div class="spinner"></div>
      <p>正在載入 <strong>${escapeHtml(sym)}</strong> ${forceRefresh ? "SEC EDGAR 官方財報、分析員共識與 Yahoo 市場數據" : "基本面深度分析"}...</p>
    </div>
  `;

  try {
    const data = await api.getStock(sym, forceRefresh, state.revisionWindow);
    state.detailStock = data;
    state.dcfParams = {
      model_type: data.valuation.assumptions?.model_type || "FCFF",
      fcf_growth_rate: data.valuation.assumptions?.fcf_growth_rate ?? 10,
      terminal_growth_rate: data.valuation.assumptions?.terminal_growth_rate ?? 3,
      discount_rate: data.valuation.assumptions?.discount_rate ?? 9.0,
      projection_years: Math.round(data.valuation.assumptions?.projection_years ?? 5),
      target_pe: data.valuation.assumptions?.target_pe ?? 22,
    };
    if (forceRefresh) {
      toast(`已更新 ${sym}（資料完整度 ${data.data_quality?.completeness_pct ?? "—"}%）`, "success");
      checkBackendConnection();
    }
    renderDetailView();
  } catch (err) {
    toast(err.message, "error");
    main.innerHTML = `
      <div class="card empty-state">
        <h3>無法載入 ${escapeHtml(sym)}</h3>
        <p>${escapeHtml(err.message)}</p>
        <button class="btn btn-primary" id="back-to-screener-btn">返回選股篩選器</button>
      </div>
    `;
    document.getElementById("back-to-screener-btn")?.addEventListener("click", () => switchView("screener"));
  }
}

async function fetchScreenerAndRender() {
  try {
    state.screenerData = await api.runScreener(cleanFilterPayload(state.filters));
    renderScreenerView();
  } catch (err) {
    toast(`篩選失敗：${err.message}`, "error");
  }
}

async function fetchIndustryAndRender() {
  const main = document.getElementById("main-content");
  main.innerHTML = `<div class="loading-shell"><div class="spinner"></div><p>正在計算 GICS 11 大產業 Lawrence Top 10 排名...</p></div>`;
  try {
    state.industryData = await api.getIndustryRankings(state.revisionWindow);
    renderIndustryView();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function fetchCompareAndRender() {
  const main = document.getElementById("main-content");
  if (state.compareTickers.length === 0) {
    state.compareItems = [];
    renderCompareView();
    return;
  }
  main.innerHTML = `<div class="loading-shell"><div class="spinner"></div><p>正在載入多股基本面比較...</p></div>`;
  try {
    const res = await api.compareStocks(state.compareTickers);
    state.compareItems = res.items || [];
    if (res.errors && res.errors.length > 0) {
      res.errors.forEach((er) => {
        toast(`無法載入 ${er.ticker}：${er.error}`, "error");
        state.compareTickers = state.compareTickers.filter((t) => t !== er.ticker);
      });
      updateNavBadges();
    }
    renderCompareView();
  } catch (err) {
    toast(err.message, "error");
    renderCompareView();
  }
}

async function fetchQualityAndRender() {
  const main = document.getElementById("main-content");
  main.innerHTML = `<div class="loading-shell"><div class="spinner"></div><p>正在檢查所有研究標的之數據來源與品質狀態...</p></div>`;
  try {
    state.qualityData = await api.getDataQuality();
    renderQualityCenterView();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function fetchBiweeklyAndRender() {
  const main = document.getElementById("main-content");
  main.innerHTML = `<div class="loading-shell"><div class="spinner"></div><p>正在載入雙週基本面研究管理儀表板...</p></div>`;
  try {
    state.biweeklyData = await api.getBiweekly();
    renderBiweeklyView();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function switchView(view) {
  setActiveNav(view);
  if (view === "screener") {
    await Promise.all([loadSavedFilters(), fetchScreenerAndRender()]);
  } else if (view === "detail") {
    if (state.detailStock && state.detailStock.ticker === state.selectedTicker) {
      renderDetailView();
    } else {
      await openStockDetail(state.selectedTicker, false);
    }
  } else if (view === "industry") {
    await fetchIndustryAndRender();
  } else if (view === "compare") {
    await fetchCompareAndRender();
  } else if (view === "quality") {
    await fetchQualityAndRender();
  } else if (view === "biweekly") {
    await fetchBiweeklyAndRender();
  } else if (view === "watchlist") {
    await loadWatchlistState();
    renderWatchlistView();
  }
}

function renderCurrentView() {
  if (state.view === "screener") renderScreenerView();
  else if (state.view === "detail") renderDetailView();
  else if (state.view === "industry") renderIndustryView();
  else if (state.view === "compare") renderCompareView();
  else if (state.view === "quality") renderQualityCenterView();
  else if (state.view === "biweekly") renderBiweeklyView();
  else if (state.view === "watchlist") renderWatchlistView();
}

function dqBadgeHTML(status) {
  const m = DQ_STATUS_META[status] || DQ_STATUS_META.insufficient;
  return `<span class="dq-badge ${m.cls}">${m.label}</span>`;
}

/* =========================================================
   VIEW 1: SCREENER (DUAL ALPHALENS + LAWRENCE)
   ========================================================= */
function renderScreenerView() {
  const main = document.getElementById("main-content");
  const data = state.screenerData;
  if (!data) {
    main.innerHTML = `<div class="loading-shell"><div class="spinner"></div><p>載入選股器...</p></div>`;
    return;
  }

  const items = data.items || [];
  if (data.sync_state) {
    updateSyncIndicator(data.sync_state, data.sec_count, data.total_universe);
  }
  const avgAlpha = items.length ? items.reduce((s, x) => s + x.score.total, 0) / items.length : 0;
  const lawElig = items.filter((x) => x.lawrence.eligible).length;
  const pendingOneCnt = items.filter((x) => x.lawrence.status_bucket === "待核實 1 項").length;
  const sortArrow = (key) => (state.filters.sort_by === key ? (state.filters.sort_dir === "desc" ? " ↓" : " ↑") : "");

  main.innerHTML = `
    <div class="section-header">
      <div>
        <h1 class="section-title">美股基本面選股篩選器（純基本面研究）</h1>
        <p class="section-sub">整合 AlphaLens 五力模型與 Lawrence 雙週基本面選股模型，所有指標均追溯至 SEC EDGAR 官方財報與 Yahoo 市場報價／分析員共識</p>
      </div>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
        <form id="screener-add-form" style="display:flex;gap:6px;align-items:center">
          <input type="text" id="screener-add-input" placeholder="新增單股代號 (如 CRWD)" style="padding:7px 11px;border-radius:9px;border:1px solid var(--border);background:var(--bg-input);color:var(--text-primary);font-size:12px;width:170px" />
          <button type="submit" class="btn btn-primary btn-sm" id="screener-add-btn">+ 抓取加入</button>
        </form>
        <button class="btn btn-outline btn-sm" id="open-batch-add-btn">批量匯入代號</button>
      </div>
    </div>

    ${
      state.storageInfo?.warning
        ? `<div class="warn-banner" style="margin-bottom:14px"><strong>⚠ 儲存持久性提醒：</strong>${escapeHtml(state.storageInfo.warning)}</div>`
        : ""
    }
    ${
      data.total_universe === 0
        ? `<div class="warn-banner" style="margin-bottom:14px"><strong>資料庫目前尚無股票（正式模式）：</strong>系統不自動灌入 FY2024 樣板數據；請點擊右上角「批量匯入代號」或使用指令匯入您的研究股池。</div>`
        : ""
    }

    <div class="kpi-strip">
      <div class="kpi-card">
        <span class="kpi-label">符合條件 / 目前研究股池</span>
        <span class="kpi-value mono">${data.matched} <span style="font-size:13px;font-weight:500;color:var(--text-muted)">/ ${data.total_universe} 檔</span></span>
        <span class="kpi-note">此為您的個人研究股票池（非全美股市場）</span>
      </div>
      <div class="kpi-card">
        <span class="kpi-label">Lawrence 8/8 正式合資格</span>
        <span class="kpi-value mono pos">${lawElig} 檔</span>
        <span class="kpi-note">全池合資格 ${data.lawrence_eligible_count || 0} 檔${pendingOneCnt ? ` · 待核實 1 項 ${pendingOneCnt} 檔` : ""}</span>
      </div>
      <div class="kpi-card">
        <span class="kpi-label">SEC EDGAR 官方財報驗證</span>
        <span class="kpi-value mono" style="color:var(--accent)">${data.sec_count} <span style="font-size:13px;color:var(--text-muted)">/ ${data.total_universe}</span></span>
        <span class="kpi-note">10-K / 10-Q / 20-F 官方一手數據</span>
      </div>
      <div class="kpi-card">
        <span class="kpi-label">篩選名單平均五力評分</span>
        <span class="kpi-value mono" style="color:${scoreColor(avgAlpha)}">${avgAlpha.toFixed(1)}</span>
        <span class="kpi-note">點任一標的檢視評分明細與公式</span>
      </div>
    </div>

    <div class="preset-grid">
      ${state.presets
        .map(
          (p) => `
          <button class="preset-card ${state.activePreset === p.id ? "active" : ""}" data-preset="${p.id}">
            <div class="preset-name">${escapeHtml(p.name)}</div>
            <div class="preset-desc">${escapeHtml(p.subtitle)}</div>
          </button>
        `
        )
        .join("")}
    </div>

    ${
      state.savedFilters.length > 0
        ? `
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:14px">
          <span style="font-size:12px;color:var(--text-secondary);font-weight:600">已儲存篩選條件：</span>
          ${state.savedFilters
            .map(
              (sf) => `
              <span class="compare-chip" style="padding:4px 9px;font-size:12px">
                <span style="cursor:pointer" data-load-sf="${sf.id}">${escapeHtml(sf.name)}</span>
                <button class="chip-remove" data-del-sf="${sf.id}" title="刪除">×</button>
              </span>
            `
            )
            .join("")}
        </div>
      `
        : ""
    }

    <div class="card filter-panel">
      <div class="card-header" style="margin-bottom:12px">
        <div class="card-title">多條件基本面自訂篩選（GICS 產業 · 雙模型 · 統一倍數口徑）</div>
        <div style="display:flex;gap:8px;align-items:center">
          <label style="display:inline-flex;align-items:center;gap:6px;font-size:12px;font-weight:600;color:var(--accent);cursor:pointer">
            <input type="checkbox" id="f-law-elig" ${state.filters.lawrence_eligible_only ? "checked" : ""} />
            只顯示 Lawrence 8/8 合資格
          </label>
        </div>
      </div>
      <div class="filter-grid">
        <div class="field">
          <label>關鍵字 / 代號</label>
          <input type="text" id="f-query" placeholder="如 AAPL, 科技, Cloud..." value="${escapeHtml(state.filters.query)}" />
        </div>
        <div class="field">
          <label>GICS 產業板塊</label>
          <select id="f-sector">
            <option value="ALL">全部 11 大 GICS 產業</option>
            ${state.sectors
              .map(
                (s) =>
                  `<option value="${escapeHtml(s.id)}" ${state.filters.sector === s.id ? "selected" : ""}>${escapeHtml(s.label)} (${escapeHtml(s.id)})</option>`
              )
              .join("")}
          </select>
        </div>
        <div class="field">
          <label>最高本益比 (P/E ≤)</label>
          <input type="number" step="1" id="f-max-pe" placeholder="例如 35" value="${escapeHtml(state.filters.max_pe)}" />
        </div>
        <div class="field">
          <label>最低 ROIC (% ≥)</label>
          <input type="number" step="1" id="f-min-roic" placeholder="例如 10" value="${escapeHtml(state.filters.min_roic)}" />
        </div>
        <div class="field">
          <label>最低年度營收增長 (% ≥)</label>
          <input type="number" step="1" id="f-min-revg" placeholder="例如 15" value="${escapeHtml(state.filters.min_revenue_growth)}" />
        </div>
        <div class="field">
          <label>最低 ROE (% ≥)</label>
          <input type="number" step="1" id="f-min-roe" placeholder="例如 15" value="${escapeHtml(state.filters.min_roe)}" />
        </div>
        <div class="field">
          <label>最高負債權益比 (D/E 倍數 ≤)</label>
          <input type="number" step="0.1" id="f-max-de" placeholder="例如 1.5 (代表 1.5x)" value="${escapeHtml(state.filters.max_debt_to_equity)}" />
        </div>
        <div class="field">
          <label>最低 F-Score (≥)</label>
          <input type="number" step="1" min="0" max="9" id="f-min-fscore" placeholder="例如 6" value="${escapeHtml(state.filters.min_f_score)}" />
        </div>
        <div class="field">
          <label>最低 Lawrence 分數 (≥)</label>
          <input type="number" step="1" id="f-min-law" placeholder="例如 50" value="${escapeHtml(state.filters.min_lawrence_score)}" />
        </div>
        <div class="field">
          <label>估值狀態</label>
          <select id="f-val-status">
            <option value="ALL" ${state.filters.valuation_status === "ALL" ? "selected" : ""}>全部狀態</option>
            <option value="低估" ${state.filters.valuation_status === "低估" ? "selected" : ""}>低估</option>
            <option value="合理" ${state.filters.valuation_status === "合理" ? "selected" : ""}>合理</option>
            <option value="偏貴" ${state.filters.valuation_status === "偏貴" ? "selected" : ""}>偏貴</option>
          </select>
        </div>
      </div>
      <div class="filter-actions">
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
          <input type="text" id="save-filter-name" placeholder="輸入名稱儲存此組條件..." style="padding:6px 10px;border-radius:8px;border:1px solid var(--border);background:var(--bg-input);color:var(--text-primary);font-size:12px;width:190px" />
          <button class="btn btn-outline btn-sm" id="save-filter-btn">儲存條件</button>
        </div>
        <div style="display:flex;gap:8px">
          <button class="btn btn-outline btn-sm" id="reset-filters-btn">重設條件</button>
          <button class="btn btn-primary btn-sm" id="apply-filters-btn">套用篩選</button>
        </div>
      </div>
    </div>

    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th class="sortable" data-sort="ticker">標的 / GICS 產業${sortArrow("ticker")}</th>
            <th class="right sortable" data-sort="price">股價${sortArrow("price")}</th>
            <th class="center sortable" data-sort="score">AlphaLens 五力${sortArrow("score")}</th>
            <th class="center sortable" data-sort="lawrence_score">Lawrence 雙週${sortArrow("lawrence_score")}</th>
            <th class="right sortable" data-sort="revenue_growth">營收 1Y${sortArrow("revenue_growth")}</th>
            <th class="right sortable" data-sort="roic">ROIC 3Y${sortArrow("roic")}</th>
            <th class="right sortable" data-sort="debt_to_equity">D/E${sortArrow("debt_to_equity")}</th>
            <th class="right sortable" data-sort="eps_rev_30d">EPS 30日修正${sortArrow("eps_rev_30d")}</th>
            <th class="right sortable" data-sort="upside_pct">合理價 / 空間${sortArrow("upside_pct")}</th>
            <th class="center">資料完整度 / 初篩覆蓋</th>
            <th class="center">自選</th>
            <th class="center">比較</th>
          </tr>
        </thead>
        <tbody>
          ${
            items.length === 0
              ? `<tr><td colspan="12"><div class="empty-state" style="padding:36px">
                  <p>目前股池中沒有符合條件的美股。</p>
                  ${
                    state.filters.query && /^[A-Za-z0-9.\-$]{1,10}$/.test(state.filters.query.trim())
                      ? `<button class="btn btn-primary btn-sm" id="fetch-missing-ticker-btn" data-missing="${escapeHtml(state.filters.query.trim().toUpperCase().replace(/^\$/, ""))}">↻ 即時抓取並分析「${escapeHtml(state.filters.query.trim().toUpperCase().replace(/^\$/, ""))}」</button>`
                      : ""
                  }
                </div></td></tr>`
              : items
                  .map((s) => {
                    const isWatched = state.watchlistSet.has(s.ticker);
                    const isCompared = state.compareTickers.includes(s.ticker);
                    const up = s.valuation.upside_pct;
                    const upClass = up === null ? "muted" : up >= 0 ? "pos" : "neg";
                    const lw = s.lawrence;
                    const rev30 = s.analyst_revisions?.rev_30d_pct;
                    const roic3y = s.roic_detail?.avg_3y ?? s.roic;
                    return `
                      <tr>
                        <td>
                          <div class="stock-cell" data-open="${escapeHtml(s.ticker)}">
                            <span class="ticker-pill mono">${escapeHtml(s.ticker)}</span>
                            <div class="stock-meta">
                              <span class="stock-name-main">${escapeHtml(s.zh_name || s.name)}</span>
                              <span class="stock-name-sub">${escapeHtml(sectorLabel(s.gics_sector))} · ${fmtLargeUSD(s.market_cap, "資料不足")} ${marketCapMethodTag(s.market_cap_detail?.method, s.market_cap_detail?.label, true)}</span>
                            </div>
                          </div>
                        </td>
                        <td class="right mono">
                          <div style="font-weight:700">${fmtPrice(s.price)}</div>
                          <div style="font-size:11px" class="${(s.change_pct || 0) >= 0 ? "pos" : "neg"}">${fmtPct(s.change_pct, true, 2, "—")}</div>
                        </td>
                        <td class="center">
                          <div style="display:inline-flex;align-items:center;gap:5px">
                            <span class="mono" style="font-weight:800;color:${scoreColor(s.score.total)}">${s.score.total.toFixed(1)}</span>
                            <span class="grade-badge ${gradeClass(s.score.grade)}">${escapeHtml(s.score.grade)}</span>
                          </div>
                        </td>
                        <td class="center">
                          <div class="mono" style="font-weight:800">${lw.total_score.toFixed(1)}<span style="font-size:10px;color:var(--text-muted)">/${lw.max_available_score.toFixed(0)}</span></div>
                          <div style="font-size:10px;color:var(--text-muted)">權重覆蓋 ${lw.covered_weight_pct ?? lw.max_available_score}%</div>
                          <span class="val-tag ${lw.eligible ? "val-cheap" : lw.is_turnaround || lw.status_bucket === "待核實 1 項" || lw.status_bucket === "候選觀察名單" ? "val-fair" : "val-muted"}" style="font-size:10px" title="通過 ${lw.passed_count} · 虧轉盈 ${lw.turnaround_count || 0} · 未達 ${lw.failed_count} · 缺 ${lw.insufficient_count}">${lw.passed_count}通${lw.turnaround_count ? `/${lw.turnaround_count}轉盈` : ""}/${lw.failed_count}未達/${lw.insufficient_count}缺 · ${escapeHtml(lw.status_bucket)}</span>
                          ${s.red_flag_count > 0 ? `<div style="margin-top:2px"><span class="val-tag val-expensive" style="font-size:10px" title="${escapeHtml((s.red_flags || []).map((f) => f.label).join("、"))}">🚩 ${s.red_flag_count} 警報</span></div>` : ""}
                        </td>
                        <td class="right mono ${(s.revenue_growth || 0) > 15 ? "pos" : (s.revenue_growth || 0) < 0 ? "neg" : ""}">${fmtPct(s.revenue_growth, true, 2, "資料不足")}</td>
                        <td class="right mono ${(roic3y || 0) >= 15 ? "pos" : ""}">${fmtPct(roic3y, false, 1, "資料不足")}</td>
                        <td class="right mono">${fmtRatio(s.debt_to_equity, "x", 2, "資料不足")}</td>
                        <td class="right mono ${(rev30 || 0) > 0 ? "pos" : (rev30 || 0) < 0 ? "neg" : "muted"}">${fmtPct(rev30, true, 2, "資料不足")}</td>
                        <td class="right">
                          <div class="mono" style="font-weight:700">${fmtPrice(s.valuation.blended_fair_value, "不適用")}</div>
                          <div style="display:inline-flex;align-items:center;gap:4px">
                            <span class="mono ${upClass}" style="font-size:11px;font-weight:700">${fmtPct(up, true, 1, "—")}</span>
                            <span class="val-tag ${valStatusClass(s.valuation.status)}">${escapeHtml(s.valuation.status)}</span>
                          </div>
                        </td>
                        <td class="center mono">
                          <div>資料 ${s.data_quality?.completeness_pct?.toFixed(0) ?? "—"}%</div>
                          <div style="font-size:10px;color:${(s.data_quality?.screen_coverage_pct ?? lw.screen_coverage_pct ?? 0) >= 100 ? "var(--green)" : "var(--amber)"}">初篩 ${lw.screen_covered_count ?? (8 - lw.insufficient_count)}/8 (${(s.data_quality?.screen_coverage_pct ?? lw.screen_coverage_pct ?? 0).toFixed(0)}%)</div>
                        </td>
                        <td class="center">
                          <button class="icon-action ${isWatched ? "starred" : ""}" data-watch="${escapeHtml(s.ticker)}">${isWatched ? "★" : "☆"}</button>
                        </td>
                        <td class="center">
                          <input type="checkbox" class="compare-check" data-compare="${escapeHtml(s.ticker)}" ${isCompared ? "checked" : ""} />
                        </td>
                      </tr>
                    `;
                  })
                  .join("")
          }
        </tbody>
      </table>
    </div>
  `;

  // Bindings
  document.getElementById("screener-add-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const inp = document.getElementById("screener-add-input");
    const btn = document.getElementById("screener-add-btn");
    const sym = (inp?.value || "").trim().toUpperCase().replace(/^\$/, "");
    if (!sym) return;
    if (btn) { btn.disabled = true; btn.textContent = `抓取 ${sym}...`; }
    try {
      const added = await api.getStock(sym, true);
      toast(`已抓取 ${added.ticker}（SEC ${added.quality.sec_verified ? "已驗證" : "無 10-K"} · 完整度 ${added.data_quality.completeness_pct}%）`, "success");
      inp.value = "";
      checkBackendConnection();
      await fetchScreenerAndRender();
    } catch (err) {
      toast(err.message, "error");
      if (btn) { btn.disabled = false; btn.textContent = "+ 抓取加入"; }
    }
  });

  document.getElementById("open-batch-add-btn")?.addEventListener("click", () => {
    openInspectorModal(
      "批量匯入美股代號 / CSV（自動分批）",
      "支援逗號／空白／換行代號、板塊清單（Sector | T1 T2...）或 CSV；後端自動每 20 檔分批抓取、去重並支援失敗重試，不覆蓋手動研究筆記",
      `
        <textarea id="batch-tickers-textarea" rows="6" placeholder="例如：\nTechnology | NVDA AVGO TSM MSFT\n或直接貼上 CSV / 代號清單..." style="width:100%;padding:10px;border-radius:10px;border:1px solid var(--border);background:var(--bg-input);color:var(--text-primary);font-family:JetBrains Mono, monospace;font-size:13px"></textarea>
        <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:10px">
          <button class="btn btn-primary btn-sm" id="run-batch-add-btn">開始自動分批匯入</button>
        </div>
      `
    );
    document.getElementById("run-batch-add-btn")?.addEventListener("click", async () => {
      const txt = document.getElementById("batch-tickers-textarea")?.value || "";
      const btn = document.getElementById("run-batch-add-btn");
      if (!txt.trim()) return;
      btn.disabled = true;
      btn.textContent = "批量抓取中，請稍候...";
      try {
        const res = await api.batchAddStocks(txt);
        toast(`批量完成！成功 ${res.succeeded_count} 檔，失敗 ${res.failed_count} 檔`, res.failed_count ? "info" : "success");
        closeInspectorModal();
        checkBackendConnection();
        await fetchScreenerAndRender();
      } catch (err) {
        toast(err.message, "error");
        btn.disabled = false;
        btn.textContent = "開始批量抓取";
      }
    });
  });

  document.getElementById("fetch-missing-ticker-btn")?.addEventListener("click", (e) => {
    openStockDetail(e.currentTarget.dataset.missing, true);
  });

  main.querySelectorAll("[data-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = state.presets.find((x) => x.id === btn.dataset.preset);
      if (!p) return;
      state.activePreset = p.id;
      state.filters = {
        query: "", sector: "ALL", max_pe: "", min_roe: "", min_roic: "", min_f_score: "",
        min_revenue_growth: "", min_gross_margin: "", max_debt_to_equity: "", min_dividend_yield: "",
        min_score: "", min_lawrence_score: "", lawrence_eligible_only: false, valuation_status: "ALL",
        sort_by: "score", sort_dir: "desc", ...p.filters,
      };
      fetchScreenerAndRender();
    });
  });

  main.querySelectorAll("[data-load-sf]").forEach((el) => {
    el.addEventListener("click", () => {
      const sf = state.savedFilters.find((x) => String(x.id) === el.dataset.loadSf);
      if (!sf) return;
      state.activePreset = "";
      state.filters = {
        query: "", sector: "ALL", max_pe: "", min_roe: "", min_roic: "", min_f_score: "",
        min_revenue_growth: "", min_gross_margin: "", max_debt_to_equity: "", min_dividend_yield: "",
        min_score: "", min_lawrence_score: "", lawrence_eligible_only: false, valuation_status: "ALL",
        sort_by: "score", sort_dir: "desc", ...sf.filters,
      };
      fetchScreenerAndRender();
    });
  });

  main.querySelectorAll("[data-del-sf]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api.deleteSavedFilter(Number(btn.dataset.delSf));
      await loadSavedFilters();
      renderScreenerView();
    });
  });

  const readFiltersFromDOM = () => {
    state.activePreset = "";
    state.filters.query = document.getElementById("f-query")?.value || "";
    state.filters.sector = document.getElementById("f-sector")?.value || "ALL";
    state.filters.max_pe = document.getElementById("f-max-pe")?.value || "";
    state.filters.min_roe = document.getElementById("f-min-roe")?.value || "";
    state.filters.min_roic = document.getElementById("f-min-roic")?.value || "";
    state.filters.min_f_score = document.getElementById("f-min-fscore")?.value || "";
    state.filters.min_revenue_growth = document.getElementById("f-min-revg")?.value || "";
    state.filters.max_debt_to_equity = document.getElementById("f-max-de")?.value || "";
    state.filters.min_lawrence_score = document.getElementById("f-min-law")?.value || "";
    state.filters.lawrence_eligible_only = Boolean(document.getElementById("f-law-elig")?.checked);
    state.filters.valuation_status = document.getElementById("f-val-status")?.value || "ALL";
  };

  document.getElementById("apply-filters-btn")?.addEventListener("click", () => {
    readFiltersFromDOM();
    fetchScreenerAndRender();
  });
  document.getElementById("f-law-elig")?.addEventListener("change", () => {
    readFiltersFromDOM();
    fetchScreenerAndRender();
  });
  document.getElementById("save-filter-btn")?.addEventListener("click", async () => {
    readFiltersFromDOM();
    const name = (document.getElementById("save-filter-name")?.value || "").trim();
    if (!name) { toast("請輸入篩選條件名稱", "error"); return; }
    try {
      await api.saveFilter(name, cleanFilterPayload(state.filters));
      toast(`已儲存篩選條件：${name}`, "success");
      await loadSavedFilters();
      renderScreenerView();
    } catch (err) {
      toast(err.message, "error");
    }
  });
  document.getElementById("reset-filters-btn")?.addEventListener("click", () => {
    state.activePreset = "all";
    state.filters = {
      query: "", sector: "ALL", max_pe: "", min_roe: "", min_roic: "", min_f_score: "",
      min_revenue_growth: "", min_gross_margin: "", max_debt_to_equity: "", min_dividend_yield: "",
      min_score: "", min_lawrence_score: "", lawrence_eligible_only: false, valuation_status: "ALL",
      sort_by: "score", sort_dir: "desc",
    };
    fetchScreenerAndRender();
  });

  main.querySelectorAll("th.sortable").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      if (state.filters.sort_by === key) {
        state.filters.sort_dir = state.filters.sort_dir === "desc" ? "asc" : "desc";
      } else {
        state.filters.sort_by = key;
        state.filters.sort_dir = key === "ticker" || key === "pe_ratio" ? "asc" : "desc";
      }
      fetchScreenerAndRender();
    });
  });

  main.querySelectorAll("[data-open]").forEach((el) => el.addEventListener("click", () => openStockDetail(el.dataset.open, false)));
  main.querySelectorAll("[data-watch]").forEach((btn) => btn.addEventListener("click", (e) => { e.stopPropagation(); toggleWatchlist(btn.dataset.watch); }));
  main.querySelectorAll("[data-compare]").forEach((chk) => chk.addEventListener("change", (e) => { e.stopPropagation(); toggleCompareTicker(chk.dataset.compare); }));
  attachTooltipListeners(main);
}

/* =========================================================
   VIEW 2: STOCK DEEP DIVE DETAIL (FULL AUDITABLE V2)
   ========================================================= */
function renderDetailView() {
  const main = document.getElementById("main-content");
  const s = state.detailStock;
  if (!s) { openStockDetail(state.selectedTicker, false); return; }

  const isWatched = state.watchlistSet.has(s.ticker);
  const isCompared = state.compareTickers.includes(s.ticker);
  const q = s.quality || {};
  const dq = s.data_quality || {};
  const rg = s.revenue_growth_detail || {};
  const eg = s.eps_growth_detail || {};
  const cf = s.cash_flow_detail || {};
  const rc = s.roic_detail || {};
  const pg = s.peg_detail || {};
  const sh = s.shareholder_detail || {};
  const ar = s.analyst_revisions;
  const lw = s.lawrence;
  const med = s.sector_medians || {};
  const rn = s.research_note || {};

  const gfTicker = encodeURIComponent(s.ticker.replace("-", "."));
  const saTicker = encodeURIComponent(s.ticker.toLowerCase());
  const secUrl = q.sec_cik
    ? `https://www.sec.gov/edgar/browse/?CIK=${encodeURIComponent(q.sec_cik)}`
    : `https://www.sec.gov/edgar/searchedgar/companysearch`;

  const quickTickers = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "AVGO", "UNH", "TSM", "JPM", "COST"];
  if (!quickTickers.includes(s.ticker)) quickTickers.unshift(s.ticker);

  let pct52 = 50;
  if (s.week_52_high && s.week_52_low && s.week_52_high > s.week_52_low) {
    pct52 = Math.max(0, Math.min(100, ((s.price - s.week_52_low) / (s.week_52_high - s.week_52_low)) * 100));
  }

  const dcf = state.dcfParams || {
    model_type: "FCFF",
    fcf_growth_rate: 10,
    terminal_growth_rate: 3,
    discount_rate: 9.0,
    projection_years: 5,
    target_pe: 22,
  };

  main.innerHTML = `
    <!-- Quick Switcher -->
    <div class="quick-pills">
      <button class="quick-pill" id="detail-back-btn">← 返回選股器</button>
      ${quickTickers.map((t) => `<button class="quick-pill mono ${t === s.ticker ? "active" : ""}" data-quick-ticker="${t}">${t}</button>`).join("")}
    </div>

    <!-- Sticky Summary Bar (Part 11 #1) -->
    <div class="sticky-stock-bar">
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
        <strong class="mono" style="font-size:17px;color:var(--accent)">${escapeHtml(s.ticker)}</strong>
        <span style="font-weight:700;font-size:13px">${escapeHtml(s.zh_name || s.name)}</span>
        <span class="mono" style="font-weight:800;font-size:15px">${fmtPrice(s.price)}</span>
        <span class="mono ${(s.change_pct || 0) >= 0 ? "pos" : "neg"}" style="font-size:12px;font-weight:700">${fmtPct(s.change_pct, true, 2, "—")}</span>
        <span class="grade-badge ${gradeClass(s.score.grade)}">五力 ${s.score.total} (${escapeHtml(s.score.grade)})</span>
        <span class="val-tag ${lw.eligible ? "val-cheap" : "val-fair"}">Lawrence ${lw.total_score}/${lw.max_available_score}（覆蓋 ${lw.covered_weight_pct ?? lw.max_available_score}% · ${lw.passed_count}通/${lw.failed_count}未達/${lw.insufficient_count}缺）</span>
        <span class="val-tag ${valStatusClass(s.valuation.status)}">合理價 ${fmtPrice(s.valuation.blended_fair_value, "不適用")} (${escapeHtml(s.valuation.status)})</span>
      </div>
      <div style="display:flex;gap:6px;align-items:center">
        ${dqBadgeHTML(dq.overall_status)}
        <button class="btn btn-outline btn-sm" id="open-provenance-btn">全部欄位溯源 (${dq.completeness_pct ?? 0}%)</button>
      </div>
    </div>

    <!-- Hero Header -->
    <div class="card detail-hero">
      <div class="detail-hero-left">
        <div class="detail-title-row">
          <span class="detail-ticker mono">${escapeHtml(s.ticker)}</span>
          <span class="detail-name">${escapeHtml(s.zh_name ? `${s.zh_name} · ${s.name}` : s.name)}</span>
        </div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
          <span class="source-pill">${escapeHtml(sectorLabel(s.gics_sector))} · ${escapeHtml(s.industry)}</span>
          <span class="source-pill ${q.sec_verified ? "live" : ""}">
            ${q.sec_verified ? "✓" : "○"} ${escapeHtml(s.data_source)}${q.sec_latest_fy_end ? ` (FY End ${escapeHtml(q.sec_latest_fy_end)})` : ""}
          </span>
          <span class="source-pill">交易幣別 ${escapeHtml(s.trading_currency)}${s.financial_currency !== s.trading_currency ? ` · 報表 ${escapeHtml(s.financial_currency)} (FX ${s.fx_rate_to_usd})` : ""}${s.is_adr ? " · ADR" : ""}${s.is_multi_class ? " · 多股類" : ""}</span>
        </div>
        <div style="font-size:11px;color:var(--text-muted);line-height:1.5">
          實際交易日：<strong class="mono">${escapeHtml(s.trade_date || "—")}</strong>
          · 報價時間：<span class="mono">${fmtTimestamp(s.market_data_timestamp)}</span>（${escapeHtml(s.market_data_delayed_note || "Yahoo 市場報價，約延遲 15 分鐘／休市採最後收盤")}）<br/>
          抓取時間：<span class="mono">${fmtTimestamp(s.updated_at)}</span>
          · 財報基準日：<span class="mono">${escapeHtml(q.sec_latest_fy_end || "—")}</span>
        </div>
        <p class="detail-desc">${escapeHtml(s.description || "美股上市企業基本面分析標的。")}</p>
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:4px">
          <button class="btn btn-primary btn-sm" id="refresh-single-btn">↻ 重新抓取 SEC + Yahoo 最新數據</button>
          <button class="btn btn-outline btn-sm" id="detail-watch-btn">${isWatched ? "★ 已在自選股" : "☆ 加入自選股"}</button>
          <button class="btn btn-outline btn-sm" id="detail-compare-btn">${isCompared ? "✓ 已加入多股比較" : "+ 加入多股比較"}</button>
        </div>
        <!-- 6 External Cross-Check Links (Part 2D) -->
        <div class="ext-links-row">
          <a class="ext-link-pill" href="https://www.gurufocus.com/stock/${gfTicker}/summary" target="_blank" rel="noopener noreferrer">↗ GuruFocus</a>
          <a class="ext-link-pill" href="https://www.morningstar.com/search?query=${gfTicker}" target="_blank" rel="noopener noreferrer">↗ Morningstar</a>
          <a class="ext-link-pill" href="https://stockanalysis.com/stocks/${saTicker}/financials/" target="_blank" rel="noopener noreferrer">↗ Stock Analysis</a>
          <a class="ext-link-pill" href="https://finance.yahoo.com/quote/${encodeURIComponent(s.ticker)}" target="_blank" rel="noopener noreferrer">↗ Yahoo Finance</a>
          <a class="ext-link-pill" href="${secUrl}" target="_blank" rel="noopener noreferrer">↗ SEC EDGAR${q.sec_cik ? ` (${escapeHtml(q.sec_cik)})` : ""}</a>
          ${s.ir_url ? `<a class="ext-link-pill" href="${escapeHtml(s.ir_url)}" target="_blank" rel="noopener noreferrer">↗ 公司 Investor Relations</a>` : ""}
        </div>
        <div style="font-size:11px;color:var(--text-muted)">外部連結僅供人工交叉核對參考，連結本身不代表系統已完成第三方網站數據驗證。</div>
      </div>

      <div class="detail-price-box">
        <div class="detail-price-row">
          <span class="detail-price mono">${fmtPrice(s.price)}</span>
          <span class="detail-change mono ${(s.change_pct || 0) >= 0 ? "pos" : "neg"}">${fmtPct(s.change_pct, true, 2, "—")}</span>
        </div>
        <div style="font-size:12px;color:var(--text-secondary);display:flex;align-items:center;justify-content:flex-end;gap:6px;flex-wrap:wrap">
          <span class="clickable-row" data-prov="market_cap" style="cursor:pointer;text-decoration:underline dotted" title="點擊查看總市值來源、公式與股數基準日">
            市值 <strong class="mono" style="color:var(--text-primary)">${fmtLargeUSD(s.market_cap)}</strong>
          </span>
          ${marketCapMethodTag(s.market_cap_detail?.method, s.market_cap_detail?.label, false)}
          <span>· Beta <strong class="mono">${s.beta ?? "資料不足"}</strong></span>
        </div>
        ${
          s.market_cap_detail && s.market_cap_detail.method !== "direct"
            ? `<div style="font-size:10.5px;color:var(--text-muted);text-align:right;margin-top:2px" class="mono">
                ${
                  s.market_cap_detail.method === "derived"
                    ? `${escapeHtml(s.market_cap_detail.shares_tag || "SEC")} 股數基準 ${escapeHtml(s.market_cap_detail.shares_as_of_date || "—")}`
                    : escapeHtml(s.market_cap_detail.failure_reason || s.market_cap_detail.label)
                }
               </div>`
            : ""
        }
        ${
          s.week_52_low && s.week_52_high
            ? `
            <div class="range-52w">
              <div class="range-52w-labels mono"><span>52W 低 ${fmtPrice(s.week_52_low)}</span><span>52W 高 ${fmtPrice(s.week_52_high)}</span></div>
              <div class="range-52w-track">
                <div class="range-52w-fill" style="width:${pct52.toFixed(1)}%"></div>
                <div class="range-52w-dot" style="left:${pct52.toFixed(1)}%"></div>
              </div>
            </div>`
            : ""
        }
      </div>
    </div>

    ${
      dq.discrepancies && dq.discrepancies.length > 0
        ? `<div class="warn-banner"><strong>來源口徑差異提醒：</strong>${dq.discrepancies.map((d) => escapeHtml(d)).join(" ｜ ")}</div>`
        : ""
    }

    <!-- DUAL SCORING: AlphaLens 5-Pillar + Lawrence Fundamental Score -->
    <div class="grid-2">
      <!-- AlphaLens 5-Pillar Card -->
      <div class="card">
        <div class="card-header">
          <div>
            <div class="card-title">AlphaLens 五力基本面評分（點擊任一維度看明細）</div>
            <div class="card-subtitle">${escapeHtml(s.score.version)} · ${escapeHtml(s.score.summary)}</div>
          </div>
          <button class="btn btn-outline btn-sm" id="open-all-pillars-btn">完整評分明細</button>
        </div>
        <div class="score-overview">
          ${renderScoreRing(s.score.total, s.score.grade)}
          <div class="pillar-bars">
            ${(s.score.pillar_details || [])
              .map((b) => {
                const meta = PILLAR_META.find((m) => m.key === b.key) || { color: "#38bdf8" };
                return `
                  <div class="pillar-row clickable-row" data-pillar-key="${escapeHtml(b.key)}" title="點擊檢視「${escapeHtml(b.label)}」指標數值、權重、門檻與扣分原因">
                    <span style="color:var(--text-secondary);font-weight:600">${escapeHtml(b.label)} <span class="info-dot">i</span></span>
                    <div class="pillar-track"><div class="pillar-fill" style="width:${b.score}%;background:${meta.color}"></div></div>
                    <span class="mono" style="text-align:right;font-weight:700">${b.score.toFixed(1)}</span>
                  </div>
                `;
              })
              .join("")}
          </div>
        </div>
        <div style="font-size:11px;color:var(--text-muted);background:var(--bg-elevated);padding:8px 10px;border-radius:8px;margin-bottom:10px" class="mono">
          ${escapeHtml(s.score.formula_explanation)}
        </div>
        <div class="chart-box" style="min-height:240px">
          ${renderRadarChart([{ name: s.ticker, color: "#38bdf8", pillars: s.score.pillars }], 250)}
        </div>
      </div>

      <!-- Lawrence Fundamental Score Card -->
      <div class="card">
        <div class="card-header">
          <div>
            <div class="card-title">Lawrence Fundamental Score 雙週選股模型</div>
            <div class="card-subtitle">${escapeHtml(lw.version)} · 第一階段 8 項硬性初篩（初篩覆蓋率 ${lw.screen_covered_count ?? (8 - lw.insufficient_count)}/8 · ${(lw.screen_coverage_pct ?? 0).toFixed(0)}% ｜ 一般資料完整度 ${(s.data_quality?.completeness_pct ?? 0).toFixed(0)}%）</div>
          </div>
          <span class="val-tag ${lw.eligible ? "val-cheap" : lw.is_turnaround || lw.status_bucket === "待核實 1 項" || lw.status_bucket === "候選觀察名單" ? "val-fair" : "val-expensive"}">${lw.passed_count}通${lw.turnaround_count ? ` / ${lw.turnaround_count}虧轉盈` : ""} / ${lw.failed_count}未達 / ${lw.insufficient_count}缺 · ${escapeHtml(lw.status_bucket)}</span>
        </div>

        ${
          (s.red_flags || []).length > 0
            ? `<div class="warn-banner" style="margin-bottom:10px;border-color:var(--red);background:rgba(239,68,68,0.08)">
                <div style="font-weight:700;color:var(--red);margin-bottom:4px">🚩 Fundamental Red Flags 基本面警報（${s.red_flags.length} 項 · 僅供覆核，絕不改動原有評分權重）</div>
                ${s.red_flags.map((rf) => `<div style="font-size:12px;margin-top:2px">• <strong>${escapeHtml(rf.label)}</strong>：${escapeHtml(rf.detail)}</div>`).join("")}
               </div>`
            : ""
        }

        <div style="display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap;margin-bottom:10px">
          <div>
            <div style="font-size:12px;color:var(--text-secondary)">第二階段已評部分得分（已覆蓋 <strong>${lw.covered_weight_pct ?? lw.max_available_score}%</strong> 權重；其餘 ${lw.missing_weight_pct ?? (100 - lw.max_available_score)}% 為未人工評分／缺資料，非完整 100 分）</div>
            <div class="mono" style="font-size:28px;font-weight:800;color:${scoreColor((lw.total_score / Math.max(1, lw.max_available_score)) * 100)}">
              ${lw.total_score.toFixed(1)} <span style="font-size:14px;color:var(--text-muted)">/ ${lw.max_available_score.toFixed(0)} 分（已覆蓋權重）</span>
            </div>
          </div>
          <button class="btn btn-outline btn-sm" id="open-lawrence-detail-btn">展開 100 分評分細則</button>
        </div>

        ${
          lw.status_bucket === "待核實 1 項" && lw.pending_missing_fields && lw.pending_missing_fields.length > 0
            ? `<div class="warn-banner" style="margin-bottom:10px;display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
                <span><strong>待核實 1 項（取回後仍須比較門檻）：</strong>缺失「${escapeHtml(lw.pending_missing_fields[0].label)}」— ${escapeHtml(lw.pending_missing_fields[0].reason)}</span>
                <button class="btn btn-outline btn-sm" data-prov="${escapeHtml(lw.pending_missing_fields[0].field)}">檢視欄位溯源</button>
               </div>`
            : ""
        }

        <div class="rule-grid">
          ${lw.screening_rules
            .map(
              (r) => `
              <div class="rule-item ${r.status === "not_meaningful" ? "passed" : r.status}" style="${r.status === "not_meaningful" ? "border-color:var(--amber);background:rgba(245,158,11,0.08)" : ""}" title="${escapeHtml(r.reason)}">
                <div>
                  <div style="font-weight:700">${r.status === "passed" ? "✓" : r.status === "not_meaningful" ? (r.nm_subtype === "turnaround" ? "↻" : "⊘") : r.status === "failed" ? "✗" : "?"} ${escapeHtml(r.label)}</div>
                  <div style="font-size:11px;color:var(--text-muted)">門檻 ${escapeHtml(r.threshold)}</div>
                </div>
                <strong class="mono ${r.status === "passed" ? "pos" : r.status === "not_meaningful" ? "warn" : r.status === "failed" ? "neg" : "muted"}">${escapeHtml(r.formatted_value)}</strong>
              </div>
            `
            )
            .join("")}
        </div>
        ${
          lw.peg_reference
            ? `<div style="font-size:12px;color:var(--text-secondary);background:var(--bg-elevated);padding:7px 10px;border-radius:8px;margin-bottom:10px">
                <strong>PEG 估值參考（非硬性淘汰）：</strong>${escapeHtml(lw.peg_reference.formatted_value)}（門檻 ${escapeHtml(lw.peg_reference.threshold)} · ${escapeHtml(lw.peg_reference.reason)}）
               </div>`
            : ""
        }

        <div class="pillar-bars">
          ${lw.dimensions
            .map((d) => {
              const isUnrated = d.unrated || d.earned_points === null || d.earned_points === undefined;
              const pct = isUnrated ? 0 : Math.min(100, (d.earned_points / Math.max(1, d.max_points)) * 100);
              return `
              <div class="pillar-row" style="grid-template-columns:155px 1fr 78px">
                <span style="color:var(--text-secondary);font-weight:600">${escapeHtml(d.label)}</span>
                <div class="pillar-track"><div class="pillar-fill" style="width:${pct.toFixed(1)}%;background:${isUnrated ? "var(--border)" : "var(--accent)"}"></div></div>
                <span class="mono" style="text-align:right;font-weight:700">${isUnrated ? `<span class="muted">未評</span> / ${d.max_points}` : `${d.earned_points.toFixed(1)} / ${d.max_points}`}</span>
              </div>
            `;
            })
            .join("")}
        </div>

        <!-- Inline Researcher Catalyst & Moat Evaluation + AI Fundamental Research Assistant (P2) -->
        <div style="margin-top:12px;padding-top:12px;border-top:1px solid var(--border)">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px">
            <div style="font-size:12px;font-weight:700;color:var(--accent)">研究員人工評估（催化劑 0–10 分 / 競爭優勢 0–10 分）</div>
            <button class="btn btn-outline btn-sm" id="run-ai-research-btn">✨ AI 基本面研究建議</button>
          </div>
          <div class="research-editor">
            <select id="det-res-status">
              ${["未評估", "評估中", "已完成", "需覆核"].map((st) => `<option value="${st}" ${rn.status === st ? "selected" : ""}>${st}</option>`).join("")}
            </select>
            <input type="number" step="0.5" min="0" max="10" id="det-cat-score" placeholder="催化劑分" value="${rn.catalyst_score ?? ""}" />
            <input type="text" id="det-cat-note" placeholder="催化劑理據..." value="${escapeHtml(rn.catalyst_note || "")}" />
            <input type="number" step="0.5" min="0" max="10" id="det-moat-score" placeholder="護城河分" value="${rn.moat_score ?? ""}" />
            <input type="text" id="det-moat-note" placeholder="護城河理據..." value="${escapeHtml(rn.moat_note || "")}" />
            <button class="btn btn-primary btn-sm" id="save-det-research-btn">儲存</button>
          </div>
          ${renderAiSuggestionBoxHTML(s.ai_suggestion)}
        </div>
      </div>
    </div>

    <!-- STANDARDIZED FINANCIAL METRICS + SECTOR MEDIAN COMPARISON -->
    <div class="card" style="margin-bottom:16px">
      <div class="card-header">
        <div>
          <div class="card-title">標準化財務指標口徑核對（點擊任意指標看來源與公式）</div>
          <div class="card-subtitle">嚴格區分年度、季度、TTM、GAAP Diluted EPS、標準 FCF、平均投入資本 ROIC 與同業中位數對比</div>
        </div>
        <div class="sub-tabs">
          <button class="sub-tab ${state.detailPeriodTab === "annual" ? "active" : ""}" data-period-tab="annual">Annual 年度</button>
          <button class="sub-tab ${state.detailPeriodTab === "quarterly" ? "active" : ""}" data-period-tab="quarterly">Quarterly 季度</button>
          <button class="sub-tab ${state.detailPeriodTab === "ttm" ? "active" : ""}" data-period-tab="ttm">TTM 近四季</button>
        </div>
      </div>

      <div class="metrics-grid" style="margin-bottom:0">
        <div class="metric-group">
          <div class="metric-group-title">3.1 營收增長（不混用季/年）</div>
          <div class="metric-row clickable-row" data-prov="revenue_1y"><span class="metric-k">1Y Annual (${escapeHtml(rg.current_fy || "—")})</span><span class="metric-v mono ${(rg.annual_1y || 0) > 15 ? "pos" : ""}">${fmtPct(rg.annual_1y, true)}</span></div>
          <div class="metric-row clickable-row" data-prov="revenue_cagr_3y"><span class="metric-k">Revenue CAGR 3Y</span><span class="metric-v mono">${fmtPct(rg.cagr_3y, true)}</span></div>
          <div class="metric-row clickable-row" data-prov="revenue_cagr_5y"><span class="metric-k">Revenue CAGR 5Y</span><span class="metric-v mono">${fmtPct(rg.cagr_5y, true)}</span></div>
          <div class="metric-row"><span class="metric-k">Quarterly YoY (最新季)</span><span class="metric-v mono">${fmtPct(rg.quarterly_yoy, true)}</span></div>
          <div class="metric-row"><span class="metric-k">TTM YoY / Forward 預期</span><span class="metric-v mono">${fmtPct(rg.ttm_yoy, true, 1, "—")} / ${fmtPct(rg.forward_growth, true, 1, "—")}</span></div>
        </div>

        <div class="metric-group">
          <div class="metric-group-title">3.2 EPS 增長 (GAAP Diluted)</div>
          <div class="metric-row clickable-row" data-prov="eps_1y"><span class="metric-k">1Y Annual EPS 增長</span><span class="metric-v mono">${eg.annual_1y !== null && eg.annual_1y !== undefined ? fmtPct(eg.annual_1y, true) : escapeHtml(eg.annual_1y_note || "資料不足")}</span></div>
          <div class="metric-row"><span class="metric-k">EPS CAGR 3Y</span><span class="metric-v mono">${eg.cagr_3y !== null && eg.cagr_3y !== undefined ? fmtPct(eg.cagr_3y, true) : escapeHtml(eg.cagr_3y_note || "資料不足")}</span></div>
          <div class="metric-row"><span class="metric-k">EPS CAGR 5Y</span><span class="metric-v mono">${eg.cagr_5y !== null && eg.cagr_5y !== undefined ? fmtPct(eg.cagr_5y, true) : escapeHtml(eg.cagr_5y_note || "資料不足")}</span></div>
          <div class="metric-row"><span class="metric-k">Quarterly EPS YoY</span><span class="metric-v mono">${fmtPct(eg.quarterly_yoy, true)}</span></div>
          <div class="metric-row"><span class="metric-k">Forward EPS 增長 (0y)</span><span class="metric-v mono">${fmtPct(eg.forward_growth, true)}</span></div>
        </div>

        <div class="metric-group">
          <div class="metric-group-title">3.3 自由現金流 (OCF − CapEx)</div>
          <div class="metric-row clickable-row" data-prov="fcf_annual"><span class="metric-k">Annual FCF (標準)</span><span class="metric-v mono ${(cf.annual_fcf || 0) > 0 ? "pos" : "neg"}">${fmtLargeUSD(cf.annual_fcf)}</span></div>
          <div class="metric-row"><span class="metric-k">OCF / CapEx</span><span class="metric-v mono">${fmtLargeUSD(cf.annual_ocf, "—")} / ${fmtLargeUSD(cf.annual_capex, "—")}</span></div>
          <div class="metric-row"><span class="metric-k">TTM FCF / Yahoo Levered</span><span class="metric-v mono">${fmtLargeUSD(cf.ttm_fcf, "—")} / ${fmtLargeUSD(cf.levered_fcf, "—")}</span></div>
          <div class="metric-row"><span class="metric-k">FCF Margin / FCF Yield</span><span class="metric-v mono">${fmtPct(cf.fcf_margin, false, 1, "—")} / ${fmtPct(cf.fcf_yield, false, 2, "—")}</span></div>
          <div class="metric-row"><span class="metric-k">FCF 1Y 增長 / 3Y 趨勢</span><span class="metric-v mono">${fmtPct(cf.fcf_growth_1y, true, 1, "—")} · ${escapeHtml(cf.fcf_3y_trend || "資料不足")}</span></div>
        </div>

        <div class="metric-group">
          <div class="metric-group-title">3.4–3.7 ROIC · ROA · D/E · PEG · 回報</div>
          <div class="metric-row clickable-row" data-prov="roic_3y"><span class="metric-k">ROIC (FY / 3Y / 5Y)</span><span class="metric-v mono pos">${fmtPct(rc.latest_fy, false, 1, "—")} / ${fmtPct(rc.avg_3y, false, 1, "—")} / ${fmtPct(rc.avg_5y, false, 1, "—")}</span></div>
          <div class="metric-row clickable-row" data-prov="roa"><span class="metric-k">ROA (平均總資產) / ROE</span><span class="metric-v mono">${fmtPct(s.roa, false, 1, "—")} / ${fmtPct(s.roe, false, 1, "—")}</span></div>
          <div class="metric-row clickable-row" data-prov="debt_to_equity"><span class="metric-k">D/E (倍數) / Current Ratio</span><span class="metric-v mono">${fmtRatio(s.debt_to_equity, "x", 2)} / ${fmtRatio(s.current_ratio, "x", 2)}</span></div>
          <div class="metric-row"><span class="metric-k">PEG (Hist / Fwd / Vendor)</span><span class="metric-v mono">${fmtRatio(pg.historical_peg, "", 2, "—")} / ${fmtRatio(pg.forward_peg, "", 2, "—")} / ${fmtRatio(pg.vendor_peg, "", 2, "—")}</span></div>
          <div class="metric-row"><span class="metric-k">總股東回報 (股息+淨回購)</span><span class="metric-v mono pos">${fmtPct(sh.total_shareholder_yield, false, 2)} (${fmtPct(sh.dividend_yield, false, 2, "—")}+${fmtPct(sh.net_buyback_yield, false, 2, "—")})</span></div>
        </div>
      </div>

      ${cf.vendor_diff_note ? `<div style="margin-top:10px;font-size:11px;color:var(--amber)">※ ${escapeHtml(cf.vendor_diff_note)}</div>` : ""}

      <!-- Sector Median Comparison Strip -->
      <div style="margin-top:12px;padding:10px 12px;border-radius:10px;background:var(--bg-elevated);display:flex;gap:18px;flex-wrap:wrap;font-size:12px">
        <strong style="color:var(--accent)">同業中位數對比（${escapeHtml(sectorLabel(s.gics_sector))}，共 ${med.count || 0} 檔）：</strong>
        <span>Fwd P/E <strong class="mono">${fmtRatio(s.forward_pe, "x", 1, "—")}</strong> vs 中位 <strong class="mono">${fmtRatio(med.forward_pe, "x", 1, "—")}</strong></span>
        <span>EV/EBITDA <strong class="mono">${fmtRatio(s.ev_ebitda, "x", 1, "—")}</strong> vs 中位 <strong class="mono">${fmtRatio(med.ev_ebitda, "x", 1, "—")}</strong></span>
        <span>ROIC <strong class="mono">${fmtPct(s.roic, false, 1, "—")}</strong> vs 中位 <strong class="mono">${fmtPct(med.roic, false, 1, "—")}</strong></span>
        <span>毛利率 <strong class="mono">${fmtPct(s.gross_margin, false, 1, "—")}</strong> vs 中位 <strong class="mono">${fmtPct(med.gross_margin, false, 1, "—")}</strong></span>
      </div>
    </div>

    <!-- EARNINGS REVISION DASHBOARD (Part 6) -->
    ${renderEarningsRevisionHTML(s, ar)}

    <!-- QUALITY FORENSICS: ROIC / PIOTROSKI F-SCORE / ALTMAN Z-SCORE -->
    ${renderQualityForensicsHTML(s, q, rc)}

    <!-- HISTORICAL FINANCIAL TRENDS (ANNUAL / QUARTERLY) -->
    <div class="card" style="margin-bottom:16px">
      <div class="card-header">
        <div>
          <div class="card-title">歷年 / 季度財報趨勢（SEC EDGAR 審計數據）</div>
          <div class="card-subtitle">提供至少 5–8 年完整年度財報與季度明細，資料不足時如實標示</div>
        </div>
        <div class="sub-tabs">
          <button class="sub-tab ${state.detailChartTab === "rev_ni" ? "active" : ""}" data-chart-tab="rev_ni">營收與淨利</button>
          <button class="sub-tab ${state.detailChartTab === "eps_fcf" ? "active" : ""}" data-chart-tab="eps_fcf">EPS 與自由現金流</button>
          <button class="sub-tab ${state.detailChartTab === "margins" ? "active" : ""}" data-chart-tab="margins">毛利 / 營益 / ROE / ROIC</button>
        </div>
      </div>

      <div class="chart-box" id="historical-chart-container">
        ${renderFinancialChart(s.historical, state.detailChartTab)}
      </div>

      ${renderFinancialTableHTML(s)}
    </div>

    <!-- DCF VALUATION LAB V2 (FCFF / FCFE + 3 SCENARIOS + 5x5 SENSITIVITY MATRIX) -->
    <div class="card">
      <div class="card-header">
        <div>
          <div class="card-title">DCF 內在價值與敏感度實驗室（${escapeHtml(s.valuation.model_type)}）</div>
          <div class="card-subtitle">嚴格區分 FCFF (WACC) 與 FCFE (Ke)，提供 Bear / Base / Bull 三情景與 5×5 折現率×永續增長敏感度矩陣</div>
        </div>
        <div style="display:flex;gap:8px;align-items:center">
          <div class="sub-tabs">
            <button class="sub-tab ${dcf.model_type === "FCFF" ? "active" : ""}" data-dcf-model="FCFF">FCFF (WACC)</button>
            <button class="sub-tab ${dcf.model_type === "FCFE" ? "active" : ""}" data-dcf-model="FCFE">FCFE (Ke)</button>
          </div>
          <span class="val-tag ${valStatusClass(s.valuation.status)}" id="val-status-pill">估值：${escapeHtml(s.valuation.status)}</span>
        </div>
      </div>

      ${
        !s.valuation.applicable
          ? `<div class="warn-banner"><strong>DCF 適用性提醒：</strong>${escapeHtml(s.valuation.applicability_note || "此標的目前不適用標準正現金流 DCF 模型。")}</div>`
          : ""
      }
      ${
        s.valuation.warnings && s.valuation.warnings.length > 0
          ? `<div class="warn-banner">${s.valuation.warnings.map((w) => `• ${escapeHtml(w)}`).join("<br/>")}</div>`
          : ""
      }

      <div class="valuation-layout">
        <div class="dcf-controls">
          <div class="slider-group">
            <div class="slider-header"><span>初始自由現金流年增長率</span><strong class="mono" id="lbl-fcf-g">${dcf.fcf_growth_rate.toFixed(1)}%</strong></div>
            <input type="range" id="sl-fcf-g" min="-5" max="35" step="0.5" value="${dcf.fcf_growth_rate}" />
          </div>
          <div class="slider-group">
            <div class="slider-header"><span>折現率 (${dcf.model_type === "FCFE" ? "Cost of Equity Ke" : "WACC"})</span><strong class="mono" id="lbl-wacc">${dcf.discount_rate.toFixed(1)}%</strong></div>
            <input type="range" id="sl-wacc" min="6" max="16" step="0.2" value="${dcf.discount_rate}" />
          </div>
          <div class="slider-group">
            <div class="slider-header"><span>永續成長率 (Terminal Growth)</span><strong class="mono" id="lbl-tg">${dcf.terminal_growth_rate.toFixed(1)}%</strong></div>
            <input type="range" id="sl-tg" min="1" max="4.5" step="0.1" value="${dcf.terminal_growth_rate}" />
          </div>
          <div class="slider-group">
            <div class="slider-header"><span>高成長預測年數</span><strong class="mono" id="lbl-yrs">${dcf.projection_years} 年</strong></div>
            <input type="range" id="sl-yrs" min="3" max="10" step="1" value="${dcf.projection_years}" />
          </div>
          <div class="slider-group">
            <div class="slider-header"><span>合理目標本益比 (Target P/E)</span><strong class="mono" id="lbl-tpe">${dcf.target_pe.toFixed(1)}x</strong></div>
            <input type="range" id="sl-tpe" min="8" max="55" step="1" value="${dcf.target_pe}" />
          </div>
        </div>

        <div id="valuation-output-panel">
          ${renderValuationOutputHTML(s, s.valuation)}
        </div>
      </div>
    </div>
  `;

  // Bindings
  document.getElementById("detail-back-btn")?.addEventListener("click", () => switchView("screener"));
  main.querySelectorAll("[data-quick-ticker]").forEach((btn) => btn.addEventListener("click", () => openStockDetail(btn.dataset.quickTicker, false)));
  document.getElementById("refresh-single-btn")?.addEventListener("click", () => openStockDetail(s.ticker, true));
  document.getElementById("detail-watch-btn")?.addEventListener("click", () => toggleWatchlist(s.ticker));
  document.getElementById("detail-compare-btn")?.addEventListener("click", () => toggleCompareTicker(s.ticker));

  // Provenance & Score Breakdown Modals
  document.getElementById("open-provenance-btn")?.addEventListener("click", () => showProvenanceModal(s));
  main.querySelectorAll("[data-prov]").forEach((el) => {
    el.addEventListener("click", () => showProvenanceModal(s, el.dataset.prov));
  });
  main.querySelectorAll("[data-pillar-key]").forEach((el) => {
    el.addEventListener("click", () => showPillarModal(s, el.dataset.pillarKey));
  });
  document.getElementById("open-all-pillars-btn")?.addEventListener("click", () => showPillarModal(s, null));
  document.getElementById("open-lawrence-detail-btn")?.addEventListener("click", () => showLawrenceModal(s));

  // Period Switcher (Annual / Quarterly / TTM)
  main.querySelectorAll("[data-period-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.detailPeriodTab = btn.dataset.periodTab;
      renderDetailView();
    });
  });

  // Revision Window Selector (30d / 60d / 90d)
  main.querySelectorAll("[data-rev-win]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.revisionWindow = btn.dataset.revWin;
      openStockDetail(s.ticker, false);
    });
  });

  // Save inline researcher Catalyst / Moat evaluation
  document.getElementById("save-det-research-btn")?.addEventListener("click", async () => {
    const status = document.getElementById("det-res-status")?.value;
    const csRaw = document.getElementById("det-cat-score")?.value;
    const cn = document.getElementById("det-cat-note")?.value || "";
    const msRaw = document.getElementById("det-moat-score")?.value;
    const mn = document.getElementById("det-moat-note")?.value || "";
    try {
      await api.updateResearchNote(s.ticker, {
        status,
        catalyst_score: csRaw !== "" ? Number(csRaw) : null,
        catalyst_note: cn,
        moat_score: msRaw !== "" ? Number(msRaw) : null,
        moat_note: mn,
      });
      toast(`已儲存 ${s.ticker} 的研究評估並重算 Lawrence 分數`, "success");
      await openStockDetail(s.ticker, false);
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // P2: AI Fundamental Research Assistant (Suggestion -> Explicit Confirmation)
  document.getElementById("run-ai-research-btn")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "檢索 10-K/10-Q/8-K 與新聞中...";
    try {
      const sug = await api.runAiResearch(s.ticker);
      state.detailStock.ai_suggestion = sug;
      toast(`已產生 ${s.ticker} AI 研究建議（未確認，不影響正式排名）`, "info");
      renderDetailView();
    } catch (err) {
      toast(`AI 研究失敗：${err.message}`, "error");
      btn.disabled = false;
      btn.textContent = "✨ AI 基本面研究建議";
    }
  });
  document.getElementById("confirm-ai-research-btn")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "確認納入中...";
    try {
      await api.confirmAiResearch(s.ticker, {});
      toast(`已確認採用 ${s.ticker} AI 研究建議並納入正式 Lawrence 評分`, "success");
      await openStockDetail(s.ticker, false);
    } catch (err) {
      toast(err.message, "error");
      btn.disabled = false;
    }
  });
  document.getElementById("dismiss-ai-research-btn")?.addEventListener("click", async () => {
    try {
      await api.dismissAiResearch(s.ticker);
      if (state.detailStock?.ai_suggestion) state.detailStock.ai_suggestion.status = "dismissed";
      toast(`已捨棄 ${s.ticker} 的 AI 建議`, "info");
      renderDetailView();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Chart sub-tabs
  main.querySelectorAll("[data-chart-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.detailChartTab = btn.dataset.chartTab;
      main.querySelectorAll("[data-chart-tab]").forEach((b) => b.classList.toggle("active", b === btn));
      const box = document.getElementById("historical-chart-container");
      if (box) {
        box.innerHTML = renderFinancialChart(s.historical, state.detailChartTab);
        attachTooltipListeners(box);
      }
    });
  });

  // DCF Model Type Switcher (FCFF / FCFE)
  const triggerDCFRecalc = async () => {
    try {
      const updatedVal = await api.recalculateValuation(s.ticker, state.dcfParams);
      state.detailStock.valuation = updatedVal;
      const out = document.getElementById("valuation-output-panel");
      if (out) {
        out.innerHTML = renderValuationOutputHTML(state.detailStock, updatedVal);
        attachTooltipListeners(out);
      }
      const pill = document.getElementById("val-status-pill");
      if (pill) {
        pill.className = `val-tag ${valStatusClass(updatedVal.status)}`;
        pill.textContent = `估值：${updatedVal.status}`;
      }
    } catch (err) {
      console.error(err);
    }
  };

  main.querySelectorAll("[data-dcf-model]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      state.dcfParams.model_type = btn.dataset.dcfModel;
      await triggerDCFRecalc();
      renderDetailView();
    });
  });

  const bindSlider = (id, key, labelId, suffix, isInt = false) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener("input", () => {
      const val = isInt ? parseInt(el.value, 10) : parseFloat(el.value);
      state.dcfParams[key] = val;
      const lbl = document.getElementById(labelId);
      if (lbl) lbl.textContent = isInt ? `${val}${suffix}` : `${val.toFixed(1)}${suffix}`;
      clearTimeout(dcfTimer);
      dcfTimer = setTimeout(triggerDCFRecalc, 160);
    });
  };
  bindSlider("sl-fcf-g", "fcf_growth_rate", "lbl-fcf-g", "%");
  bindSlider("sl-wacc", "discount_rate", "lbl-wacc", "%");
  bindSlider("sl-tg", "terminal_growth_rate", "lbl-tg", "%");
  bindSlider("sl-yrs", "projection_years", "lbl-yrs", " 年", true);
  bindSlider("sl-tpe", "target_pe", "lbl-tpe", "x");

  attachTooltipListeners(main);
}

function showPillarModal(stock, selectedKey) {
  const pillars = selectedKey
    ? (stock.score.pillar_details || []).filter((p) => p.key === selectedKey)
    : stock.score.pillar_details || [];
  const html = `
    <div style="font-size:12px;color:var(--text-secondary);background:var(--bg-elevated);padding:10px;border-radius:9px" class="mono">
      ${escapeHtml(stock.score.formula_explanation)}
    </div>
    ${pillars
      .map(
        (b) => `
        <div class="card" style="padding:12px 14px">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
            <strong>${escapeHtml(b.label)}（權重 ${(b.weight * 100).toFixed(0)}%）</strong>
            <span class="mono" style="font-weight:800;color:${scoreColor(b.score)}">${b.score} 分（貢獻 +${b.weighted_contribution}）</span>
          </div>
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>指標</th><th class="right">實際數值</th><th class="right">權重</th><th class="right">得分</th><th>門檻 / 扣分原因</th><th>來源 / 期間</th></tr></thead>
              <tbody>
                ${b.metrics
                  .map(
                    (m) => `
                    <tr>
                      <td style="font-weight:600">${escapeHtml(m.label)}</td>
                      <td class="right mono">${escapeHtml(m.formatted_value)}</td>
                      <td class="right mono">${(m.weight * 100).toFixed(0)}%</td>
                      <td class="right mono">${m.score !== null && m.score !== undefined ? m.score.toFixed(1) : "—"}</td>
                      <td style="white-space:normal;min-width:180px;font-size:11px">
                        <div>${escapeHtml(m.threshold)}</div>
                        ${m.deduction_reason ? `<div class="warn">${escapeHtml(m.deduction_reason)}</div>` : ""}
                      </td>
                      <td style="font-size:11px;color:var(--text-muted)">${escapeHtml(m.source)}<br/>${escapeHtml(m.fiscal_period || "—")}</td>
                    </tr>
                  `
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>
      `
      )
      .join("")}
  `;
  openInspectorModal(`${stock.ticker} AlphaLens 五力評分明細`, `模型版本：${stock.score.version} · 缺失資料不計入分母，絕不自動補 0`, html);
}

function showLawrenceModal(stock) {
  const lw = stock.lawrence;
  const html = lw.dimensions
    .map((d) => {
      const isUnrated = d.unrated || d.earned_points === null || d.earned_points === undefined;
      return `
      <div class="card" style="padding:12px 14px">
        <div style="display:flex;justify-content:space-between;margin-bottom:8px">
          <strong>${escapeHtml(d.label)}</strong>
          <span class="mono" style="font-weight:800;color:${isUnrated ? "var(--text-muted)" : "var(--accent)"}">${isUnrated ? `未評 / ${d.max_points} 分` : `${d.earned_points.toFixed(1)} / ${d.max_points} 分`}</span>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>項目</th><th class="right">實際值</th><th class="right">得分</th><th>門檻規則與說明</th></tr></thead>
            <tbody>
              ${d.items
                .map(
                  (it) => `
                  <tr>
                    <td style="font-weight:600">${escapeHtml(it.label)}</td>
                    <td class="right mono">${escapeHtml(it.formatted_value)}</td>
                    <td class="right mono">${it.earned_points !== null && it.earned_points !== undefined ? `${it.earned_points.toFixed(1)} / ${it.max_points}` : `<span class="muted">未評 / 待補</span>`}</td>
                    <td style="white-space:normal;font-size:11px">
                      <div>${escapeHtml(it.threshold_rule)}</div>
                      ${it.note ? `<div style="color:var(--text-muted)">${escapeHtml(it.note)}</div>` : ""}
                    </td>
                  </tr>
                `
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    `;
    })
    .join("");
  openInspectorModal(`${stock.ticker} Lawrence Fundamental Score 100分細則`, `版本：${lw.version} · 已覆蓋 ${lw.covered_weight_pct ?? lw.max_available_score}% 權重 · 盈利修正窗口：${lw.revision_window}`, html);
}

function showProvenanceModal(stock, highlightField = null) {
  const prov = stock.data_quality?.provenance || [];
  const mc = stock.market_cap_detail;
  const mcCard = mc
    ? `
      <div class="card" style="padding:12px 14px;margin-bottom:12px;border-color:${mc.method === "insufficient" || mc.stale ? "var(--amber)" : "var(--border)"}">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px">
          <strong>總市值口徑與核對明細</strong>
          <span>${marketCapMethodTag(mc.method, mc.label, false) || `<span class="dq-badge dq-verified">${escapeHtml(mc.label)}</span>`}</span>
        </div>
        <div style="font-size:12px;display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:6px 14px" class="mono">
          <div>市值數值：<strong>${fmtLargeUSD(mc.value)}</strong></div>
          <div>計算來源：${escapeHtml(mc.source)}</div>
          <div>使用股價：${mc.price_used != null ? `${fmtPrice(mc.price_used)} (${escapeHtml(mc.price_currency || "USD")})` : "—"}</div>
          <div>報價時間：${fmtTimestamp(mc.quote_timestamp)}${mc.trade_date ? ` (交易日 ${escapeHtml(mc.trade_date)})` : ""}</div>
          <div>在外普通股數：${mc.shares_used != null ? `${Number(mc.shares_used).toLocaleString("en-US")} ${escapeHtml(mc.shares_unit || "shares")}` : "—"}</div>
          <div>股數來源標記：${escapeHtml(mc.shares_tag || "—")}</div>
          <div>股數基準日 / 申報日：${escapeHtml(mc.shares_as_of_date || "—")} / ${escapeHtml(mc.shares_filing_date || "—")}</div>
          <div>公式：${escapeHtml(mc.formula || "—")}</div>
        </div>
        ${mc.failure_reason ? `<div style="margin-top:6px;font-size:11px;color:var(--amber)">說明／未採用原因：${escapeHtml(mc.failure_reason)}</div>` : ""}
        ${mc.note ? `<div style="margin-top:4px;font-size:11px;color:var(--text-muted)">${escapeHtml(mc.note)}</div>` : ""}
      </div>
    `
    : "";

  const html = `
    ${mcCard}
    <div class="table-wrap">
      <table class="data-table">
        <thead><tr><th>欄位</th><th class="right">數值</th><th>狀態</th><th>來源 / 期間 / 時間戳</th><th>計算公式與診斷</th></tr></thead>
        <tbody>
          ${prov
            .map(
              (p) => `
              <tr style="${highlightField === p.field ? "background:var(--accent-soft)" : ""}">
                <td style="font-weight:700">${escapeHtml(p.label)}</td>
                <td class="right mono">
                  ${p.value !== null && p.value !== undefined ? escapeHtml(String(p.value)) : "資料不足"} ${escapeHtml(p.unit || "")}
                  ${p.stale && p.last_valid_value != null ? `<div style="font-size:10px;color:var(--amber)">保留舊值 ${escapeHtml(String(p.last_valid_value))}</div>` : ""}
                </td>
                <td>${dqBadgeHTML(p.status)}${p.failure_type ? `<div style="font-size:10px;color:var(--text-muted)">${escapeHtml(p.failure_type)}</div>` : ""}</td>
                <td style="font-size:11px">
                  ${p.source_url ? `<a href="${escapeHtml(p.source_url)}" target="_blank" style="color:var(--accent)">${escapeHtml(p.source)} ↗</a>` : escapeHtml(p.source)}
                  <div style="color:var(--text-muted)">期間 ${escapeHtml(p.fiscal_period || "—")}${p.trade_date ? ` · 交易日 ${escapeHtml(p.trade_date)}` : ""}</div>
                  <div style="color:var(--text-muted)">抓取 ${fmtTimestamp(p.last_attempt_at || p.retrieved_at)}${p.last_success_at ? ` · 成功 ${fmtTimestamp(p.last_success_at)}` : ""}</div>
                </td>
                <td style="white-space:normal;font-size:11px;color:var(--text-secondary)" class="mono">
                  <div>${escapeHtml(p.formula || "—")}</div>
                  ${p.note ? `<div style="color:var(--amber);font-family:inherit;margin-top:2px">${escapeHtml(p.note)}</div>` : ""}
                </td>
              </tr>
            `
            )
            .join("")}
        </tbody>
      </table>
    </div>
  `;
  openInspectorModal(`${stock.ticker} 財務數據來源與公式溯源`, `完整度 ${stock.data_quality?.completeness_pct ?? 0}% · 缺失欄位保留 NULL 顯示「資料不足」`, html);
}

function renderAiSuggestionBoxHTML(sug) {
  if (!sug || sug.status === "dismissed") return "";
  const isConfirmed = sug.status === "confirmed";
  const renderEv = (items) =>
    (items || [])
      .map(
        (ev) => `
        <li style="margin-bottom:4px">
          ${ev.url ? `<a href="${escapeHtml(ev.url)}" target="_blank" rel="noopener noreferrer" style="color:var(--accent);font-weight:600">${escapeHtml(ev.title)} ↗</a>` : `<strong>${escapeHtml(ev.title)}</strong>`}
          <span style="color:var(--text-muted)">（${escapeHtml(ev.source)}${ev.date ? ` · ${escapeHtml(ev.date)}` : ""}）</span>
          ${ev.summary ? `<div style="color:var(--text-secondary)">${escapeHtml(ev.summary)}</div>` : ""}
        </li>
      `
      )
      .join("");
  return `
    <div style="margin-top:10px;padding:12px;border-radius:10px;background:var(--bg-elevated);border:1px solid ${isConfirmed ? "var(--green)" : "var(--amber)"};font-size:12px">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px">
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
          <strong>AI 基本面研究報告</strong>
          <span class="val-tag ${isConfirmed ? "val-cheap" : "val-fair"}">${isConfirmed ? "✓ 已確認納入正式排名" : "AI 建議（未確認，不計入正式排名）"}</span>
        </div>
        <span style="font-size:10.5px;color:var(--text-muted)">產生時間：${fmtTimestamp(sug.generated_at)}</span>
      </div>
      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px">
        <div style="padding:8px 10px;border-radius:8px;background:var(--bg-card);border:1px solid var(--border)">
          <div style="font-weight:700;margin-bottom:4px">催化因素建議 (Catalysts)：<span class="mono" style="color:var(--accent)">${sug.suggested_catalyst_score} / 10</span></div>
          <div style="color:var(--text-secondary);margin-bottom:6px">${escapeHtml(sug.catalyst_rationale)}</div>
          <ul style="padding-left:16px;margin:0 0 6px 0;font-size:11px">${renderEv(sug.catalyst_evidence)}</ul>
        </div>
        <div style="padding:8px 10px;border-radius:8px;background:var(--bg-card);border:1px solid var(--border)">
          <div style="font-weight:700;margin-bottom:4px">競爭優勢建議 (Moat)：<span class="mono" style="color:var(--accent)">${sug.suggested_moat_score} / 10</span></div>
          <div style="color:var(--text-secondary);margin-bottom:6px">${escapeHtml(sug.moat_rationale)}</div>
          <ul style="padding-left:16px;margin:0 0 6px 0;font-size:11px">${renderEv(sug.moat_evidence)}</ul>
        </div>
      </div>
      ${
        (sug.growth_drivers || []).length || (sug.potential_risks || []).length
          ? `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px;margin-top:8px">
              <div style="padding:8px 10px;border-radius:8px;background:var(--bg-card);border:1px solid var(--border)">
                <div style="font-weight:700;margin-bottom:4px;color:var(--green)">未來增長動力</div>
                <ul style="padding-left:16px;margin:0;font-size:11px;color:var(--text-secondary)">
                  ${(sug.growth_drivers || []).map((g) => `<li style="margin-bottom:3px">${escapeHtml(g)}</li>`).join("")}
                </ul>
              </div>
              <div style="padding:8px 10px;border-radius:8px;background:var(--bg-card);border:1px solid var(--border)">
                <div style="font-weight:700;margin-bottom:4px;color:var(--amber)">潛在風險</div>
                <ul style="padding-left:16px;margin:0;font-size:11px;color:var(--text-secondary)">
                  ${(sug.potential_risks || [...(sug.catalyst_risks || []), ...(sug.moat_risks || [])]).map((r) => `<li style="margin-bottom:3px">${escapeHtml(r)}</li>`).join("")}
                </ul>
              </div>
             </div>`
          : ""
      }
      ${sug.management_guidance_summary ? `<div style="margin-top:8px;font-size:11px;color:var(--text-secondary)"><strong>管理層指引與最新申報摘要：</strong>${escapeHtml(sug.management_guidance_summary)}</div>` : ""}
      ${
        (sug.sources_checked || []).length
          ? `<div style="margin-top:6px;font-size:11px;color:var(--text-muted);display:flex;gap:10px;flex-wrap:wrap">
              <strong>原始資料來源：</strong>
              ${sug.sources_checked.map((src) => `<a href="${escapeHtml(src.url)}" target="_blank" rel="noopener noreferrer" style="color:var(--accent)">${escapeHtml(src.label)} ↗</a>`).join("")}
             </div>`
          : ""
      }
      ${
        !isConfirmed
          ? `<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-top:8px">
              <span style="font-size:11px;color:var(--text-muted)">${escapeHtml(sug.disclaimer || "")}</span>
              <div style="display:flex;gap:6px">
                <button class="btn btn-outline btn-sm" id="dismiss-ai-research-btn">捨棄建議</button>
                <button class="btn btn-primary btn-sm" id="confirm-ai-research-btn">✓ 確認採用並納入正式評分</button>
              </div>
             </div>`
          : ""
      }
    </div>
  `;
}

function renderEarningsRevisionHTML(stock, ar) {
  if (!ar) {
    return `
      <div class="card" style="margin-bottom:16px">
        <div class="card-header">
          <div>
            <div class="card-title">Earnings Revision Dashboard（分析員盈利預測修正）</div>
            <div class="card-subtitle">目前供應商無此標的之分析員共識數據（系統禁止虛構填補）</div>
          </div>
          ${dqBadgeHTML("insufficient")}
        </div>
      </div>
    `;
  }
  const win = state.revisionWindow;
  return `
    <div class="card" style="margin-bottom:16px">
      <div class="card-header">
        <div>
          <div class="card-title">Earnings Revision Dashboard（同財年 ${escapeHtml(ar.fiscal_year_label)}${ar.fiscal_year_end ? ` · FY End ${escapeHtml(ar.fiscal_year_end)}` : ""} EPS 共識修正）</div>
          <div class="card-subtitle">來源：${escapeHtml(ar.source)} · 資料日期：<span class="mono">${escapeHtml(ar.data_date || (ar.retrieved_at ? ar.retrieved_at.slice(0, 10) : "—"))}</span> · 更新時間：<span class="mono">${fmtTimestamp(ar.retrieved_at)}</span> · 覆蓋分析員 ${ar.num_analysts ?? "資料不足"} 位 · 已保存 ${ar.snapshot_count} 筆快照</div>
        </div>
        <div class="sub-tabs">
          ${["30d", "60d", "90d"].map((w) => `<button class="sub-tab ${win === w ? "active" : ""}" data-rev-win="${w}">評分採 ${w.replace("d", " 日")}</button>`).join("")}
        </div>
      </div>
      ${
        ar.stale || ar.stale_note
          ? `<div class="warn-banner" style="margin-bottom:10px">${ar.stale ? "<strong>⚠ 過期資料提醒：</strong>" : "<strong>快照來源說明：</strong>"}${escapeHtml(ar.stale_note || "共識資料已過期，請重新同步")}</div>`
          : ""
      }

      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>Current Estimate</th>
              <th class="right">7 Days Ago</th>
              <th class="right">30 Days Ago</th>
              <th class="right">60 Days Ago</th>
              <th class="right">90 Days Ago</th>
              <th class="right">30日上調 / 下調</th>
              <th class="right">Next FY (+1y) EPS</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td class="mono" style="font-weight:800;font-size:15px">${fmtPrice(ar.current_estimate)}</td>
              <td class="right mono">${fmtPrice(ar.days_7_ago, "—")}<div class="${(ar.rev_7d_pct || 0) >= 0 ? "pos" : "neg"}" style="font-size:11px">${fmtPct(ar.rev_7d_pct, true, 2, "—")}</div></td>
              <td class="right mono">${fmtPrice(ar.days_30_ago, "—")}<div class="${(ar.rev_30d_pct || 0) >= 0 ? "pos" : "neg"}" style="font-size:11px;font-weight:700">${ar.rev_30d_pct != null ? fmtPct(ar.rev_30d_pct, true, 2, "—") : escapeHtml(ar.rev_30d_note || "—")}</div></td>
              <td class="right mono">${fmtPrice(ar.days_60_ago, "—")}<div class="${(ar.rev_60d_pct || 0) >= 0 ? "pos" : "neg"}" style="font-size:11px">${fmtPct(ar.rev_60d_pct, true, 2, "—")}</div></td>
              <td class="right mono">${fmtPrice(ar.days_90_ago, "—")}<div class="${(ar.rev_90d_pct || 0) >= 0 ? "pos" : "neg"}" style="font-size:11px">${fmtPct(ar.rev_90d_pct, true, 2, "—")}</div></td>
              <td class="right mono"><span class="pos">▲ ${ar.up_30d ?? "—"}</span> / <span class="neg">▼ ${ar.down_30d ?? "—"}</span></td>
              <td class="right mono">${fmtPrice(ar.next_fy_eps, "—")} <span style="font-size:11px;color:var(--text-muted)">(${fmtPct(ar.next_fy_eps_growth, true, 1, "—")})</span></td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  `;
}

function renderFinancialTableHTML(s) {
  if (state.detailPeriodTab === "quarterly") {
    const qs = s.quarterly || [];
    if (!qs.length) return `<div class="empty-state" style="padding:20px">尚無季度財報資料</div>`;
    return `
      <div class="table-wrap" style="margin-top:14px">
        <table class="data-table">
          <thead><tr><th>季度</th><th>截止日</th><th class="right">營收</th><th class="right">淨利</th><th class="right">EPS</th><th class="right">自由現金流</th><th class="right">毛利率</th><th class="right">營益率</th></tr></thead>
          <tbody>
            ${qs.map((q) => `
              <tr>
                <td class="mono" style="font-weight:700">${escapeHtml(q.period)}</td>
                <td class="mono muted">${escapeHtml(q.end_date)}</td>
                <td class="right mono">${fmtLargeUSD(q.revenue)}</td>
                <td class="right mono ${(q.net_income || 0) < 0 ? "neg" : ""}">${fmtLargeUSD(q.net_income)}</td>
                <td class="right mono">${fmtPrice(q.eps)}</td>
                <td class="right mono ${(q.free_cash_flow || 0) < 0 ? "neg" : ""}">${fmtLargeUSD(q.free_cash_flow)}</td>
                <td class="right mono">${fmtPct(q.gross_margin, false, 2, "—")}</td>
                <td class="right mono">${fmtPct(q.operating_margin, false, 2, "—")}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    `;
  }
  const hs = s.historical || [];
  if (!hs.length) return `<div class="empty-state" style="padding:20px">尚無年度財報資料</div>`;
  return `
    <div class="table-wrap" style="margin-top:14px">
      <table class="data-table">
        <thead>
          <tr>
            <th>財年 (截止日)</th><th class="right">總營收</th><th class="right">稅後淨利</th><th class="right">Diluted EPS</th>
            <th class="right">OCF</th><th class="right">CapEx</th><th class="right">FCF (OCF−CapEx)</th>
            <th class="right">毛利率</th><th class="right">營益率</th><th class="right">ROE</th><th class="right">ROA</th><th class="right">ROIC</th>
          </tr>
        </thead>
        <tbody>
          ${hs.map((h) => `
            <tr>
              <td class="mono" style="font-weight:700">FY${escapeHtml(h.year)} <span style="font-size:10px;color:var(--text-muted)">${escapeHtml(h.fiscal_end_date || "")}</span></td>
              <td class="right mono">${fmtLargeUSD(h.revenue)}</td>
              <td class="right mono ${(h.net_income || 0) < 0 ? "neg" : ""}">${fmtLargeUSD(h.net_income)}</td>
              <td class="right mono">${fmtPrice(h.eps)}</td>
              <td class="right mono">${fmtLargeUSD(h.operating_cash_flow, "—")}</td>
              <td class="right mono">${fmtLargeUSD(h.capex, "—")}</td>
              <td class="right mono ${(h.free_cash_flow || 0) < 0 ? "neg" : ""}">${fmtLargeUSD(h.free_cash_flow)}</td>
              <td class="right mono">${fmtPct(h.gross_margin, false, 2, "—")}</td>
              <td class="right mono">${fmtPct(h.operating_margin, false, 2, "—")}</td>
              <td class="right mono">${fmtPct(h.roe, false, 1, "—")}</td>
              <td class="right mono">${fmtPct(h.roa, false, 1, "—")}</td>
              <td class="right mono ${(h.roic || 0) >= 15 ? "pos" : ""}">${fmtPct(h.roic, false, 1, "—")}</td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    </div>
  `;
}

function renderQualityForensicsHTML(stock, q, rc) {
  const roicClass = (rc.avg_3y || q.roic || 0) >= 15 ? "val-cheap" : (rc.avg_3y || q.roic || 0) >= 10 ? "val-fair" : "val-expensive";
  const fClass = (q.f_score || 0) >= 7 ? "val-cheap" : (q.f_score || 0) >= 4 ? "val-fair" : "val-expensive";
  const zClass = q.z_score_status === "安全區" ? "val-cheap" : q.z_score_status === "灰色警戒區" || q.z_score_status === "金融業不適用" ? "val-fair" : "val-expensive";
  const zPosPct = q.z_score !== null && q.z_score !== undefined ? Math.max(3, Math.min(97, (q.z_score / 6.0) * 100)) : null;
  const details = q.f_score_details || [];

  return `
    <div class="card" style="margin-bottom:16px">
      <div class="card-header">
        <div>
          <div class="card-title">機構級財務品質診斷（ROIC 平均投入資本 · Piotroski F-Score · Altman Z-Score）</div>
          <div class="card-subtitle">${escapeHtml(q.f_score_roa_note || "")}</div>
        </div>
        <span class="source-pill ${q.sec_verified ? "live" : ""}">${q.sec_verified ? `✓ SEC EDGAR 官方 10-K (FY${escapeHtml(q.sec_latest_fy || "")})` : "○ 待同步 SEC"}</span>
      </div>

      <div class="quality-grid" style="margin-bottom:0">
        <div class="quality-card" style="background:var(--bg-elevated)">
          <div class="quality-top">
            <div>
              <div class="kpi-label">ROIC 3 年平均 / 最新年度</div>
              <div class="quality-big mono ${(rc.avg_3y || 0) >= 15 ? "pos" : ""}">${fmtPct(rc.avg_3y, false, 2)}</div>
            </div>
            <span class="val-tag ${roicClass}">${escapeHtml(q.roic_status || "資料不足")}</span>
          </div>
          <div class="quality-sub">
            最新 FY：<strong class="mono">${fmtPct(rc.latest_fy, false, 2)}</strong> · 5Y 平均：<strong class="mono">${fmtPct(rc.avg_5y, false, 2)}</strong>
          </div>
          <div class="quality-sub">
            ROIC − WACC (${rc.wacc ?? "—"}%)：<strong class="mono ${(rc.roic_minus_wacc || 0) >= 0 ? "pos" : "neg"}">${fmtPct(rc.roic_minus_wacc, true, 2)}</strong>
          </div>
          <div style="font-size:10.5px;color:var(--text-muted)">${escapeHtml(rc.formula_note || "")}</div>
        </div>

        <div class="quality-card" style="background:var(--bg-elevated)">
          <div class="quality-top">
            <div>
              <div class="kpi-label">Piotroski F-Score（期初總資產標準口徑）</div>
              <div class="quality-big mono">${q.f_score !== null && q.f_score !== undefined ? `${q.f_score}<span style="font-size:15px;color:var(--text-muted)"> / ${q.f_score_max || 9}</span>` : "資料不足"}</div>
            </div>
            <span class="val-tag ${fClass}">${escapeHtml(q.f_score_status || "資料不足")}</span>
          </div>
          <div class="fscore-dots">
            ${details.map((c) => `<span class="fscore-dot ${c.passed === true ? "pass" : c.passed === false ? "fail" : ""}"></span>`).join("")}
          </div>
          <div style="font-size:11px;color:var(--text-muted)">嚴格依 Piotroski (2000) 原始公式核算，不混用平均總資產 ROA。</div>
        </div>

        <div class="quality-card" style="background:var(--bg-elevated)">
          <div class="quality-top">
            <div>
              <div class="kpi-label">Altman Z-Score（破產風險安全度）</div>
              <div class="quality-big mono">${q.z_score !== null && q.z_score !== undefined ? q.z_score.toFixed(2) : "—"}</div>
            </div>
            <span class="val-tag ${zClass}">${escapeHtml(q.z_score_status || "資料不足")}</span>
          </div>
          ${
            zPosPct !== null
              ? `<div class="z-bar"><div class="z-seg-risk"></div><div class="z-seg-grey"></div><div class="z-seg-safe"></div><div class="z-marker" style="left:${zPosPct.toFixed(1)}%"></div></div>
                 <div style="display:flex;justify-content:space-between;font-size:10px;color:var(--text-muted)" class="mono"><span>&lt;1.81 高風險</span><span>1.81–2.99 警戒</span><span>&gt;2.99 安全</span></div>`
              : `<div style="font-size:11px;color:var(--text-muted)">${escapeHtml(q.z_score_status || "")}</div>`
          }
        </div>
      </div>

      ${
        details.length > 0
          ? `<div class="fscore-list">
              ${details.map((c) => `
                <div class="fscore-item ${c.passed === true ? "pass" : c.passed === false ? "fail" : ""}" title="${escapeHtml(c.formula || "")}">
                  <span class="fscore-mark ${c.passed === true ? "pos" : c.passed === false ? "neg" : "muted"}">${c.passed === true ? "✓" : c.passed === false ? "✗" : "•"}</span>
                  <div>
                    <div style="font-weight:600">${escapeHtml(c.label)}</div>
                    <div style="font-size:11px;color:var(--text-muted)">${escapeHtml(c.detail)}</div>
                  </div>
                </div>
              `).join("")}
            </div>`
          : ""
      }
    </div>
  `;
}

function renderValuationOutputHTML(stock, val) {
  const up = val.upside_pct;
  const upClass = up === null ? "muted" : up >= 0 ? "pos" : "neg";
  const sens = val.sensitivity_matrix;
  return `
    <div class="val-summary-cards">
      <div class="val-mini-card highlight">
        <div class="val-mini-label">綜合合理價</div>
        <div class="val-mini-num mono">${fmtPrice(val.blended_fair_value, "不適用")}</div>
        <div class="val-mini-sub mono ${upClass}" style="font-weight:700">潛在空間 ${fmtPct(up, true, 1, "—")}</div>
      </div>
      <div class="val-mini-card">
        <div class="val-mini-label">DCF Base Case 合理價</div>
        <div class="val-mini-num mono" style="color:var(--purple)">${fmtPrice(val.dcf_fair_value, "不適用")}</div>
        <div class="val-mini-sub">安全邊際 ${fmtPct(val.margin_of_safety_pct, true, 1, "—")}</div>
      </div>
      <div class="val-mini-card">
        <div class="val-mini-label">目標 P/E 估值 / 葛拉漢數</div>
        <div class="val-mini-num mono" style="color:var(--accent)">${fmtPrice(val.pe_fair_value, "—")}</div>
        <div class="val-mini-sub">葛拉漢數 ${fmtPrice(val.graham_number, "—")}</div>
      </div>
    </div>

    ${renderValuationBandChart(stock, val)}

    ${
      val.scenarios && val.scenarios.length > 0
        ? `
        <div class="scenario-grid">
          ${val.scenarios
            .map(
              (sc) => `
              <div class="scenario-card ${sc.name === "Base Case" ? "base" : ""}">
                <div style="font-size:12px;font-weight:700;color:var(--text-secondary)">${escapeHtml(sc.label)}</div>
                <div class="mono" style="font-size:20px;font-weight:800;margin:3px 0">${fmtPrice(sc.fair_value, "—")}</div>
                <div class="mono ${(sc.upside_pct || 0) >= 0 ? "pos" : "neg"}" style="font-size:12px;font-weight:700">空間 ${fmtPct(sc.upside_pct, true, 1, "—")} · MOS ${fmtPct(sc.margin_of_safety_pct, true, 1, "—")}</div>
                <div style="font-size:10.5px;color:var(--text-muted);margin-top:5px" class="mono">
                  起點CF ${fmtLargeUSD(sc.starting_cash_flow)} · 增長 ${sc.revenue_growth_rate}%<br/>
                  折現 ${sc.discount_rate}% · 永續 ${sc.terminal_growth_rate}% · TV ${fmtLargeUSD(sc.terminal_value)}
                </div>
              </div>
            `
            )
            .join("")}
        </div>
      `
        : ""
    }

    ${
      sens && sens.rows && sens.rows.length > 0
        ? `
        <div style="margin-top:12px">
          <div style="font-size:12px;font-weight:700;color:var(--text-secondary);margin-bottom:4px">DCF 敏感度矩陣（列：折現率 % × 欄：永續增長率 % → 每股合理價）</div>
          <div style="overflow-x:auto">
            <table class="sens-table mono">
              <thead>
                <tr>
                  <th>折現 \\ 永續</th>
                  ${sens.terminal_growth_rates.map((tg) => `<th>${tg.toFixed(1)}%</th>`).join("")}
                </tr>
              </thead>
              <tbody>
                ${sens.rows
                  .map(
                    (row) => `
                    <tr>
                      <th>${row.discount_rate.toFixed(1)}%</th>
                      ${row.cells
                        .map((c) => {
                          const cls = c.upside_pct == null ? "" : c.upside_pct >= 12 ? "sens-pos" : c.upside_pct <= -12 ? "sens-neg" : "sens-mid";
                          return `<td class="${cls}" title="潛在空間 ${fmtPct(c.upside_pct, true, 1, "—")}">${c.fair_value != null ? `$${c.fair_value.toFixed(1)}` : "N/A"}</td>`;
                        })
                        .join("")}
                    </tr>
                  `
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>
      `
        : ""
    }
  `;
}

/* =========================================================
   VIEW 3: GICS INDUSTRY TOP 10 (Part 8)
   ========================================================= */
function renderIndustryView() {
  const main = document.getElementById("main-content");
  const data = state.industryData;
  if (!data) return;
  if (data.sync_state) updateSyncIndicator(data.sync_state);

  const activeSec = data.sectors.find((s) => s.sector === state.selectedIndustry) || data.sectors[0];

  main.innerHTML = `
    <div class="section-header">
      <div>
        <h1 class="section-title">GICS 11 大產業 Top 10 排名</h1>
        <p class="section-sub">${escapeHtml(data.universe_scope_note)}</p>
      </div>
      <div class="sub-tabs">
        ${["30d", "60d", "90d"].map((w) => `<button class="sub-tab ${state.revisionWindow === w ? "active" : ""}" data-ind-win="${w}">盈利修正 ${w.replace("d", "日")}</button>`).join("")}
      </div>
    </div>

    ${renderUnlockImpactBanner(data.unlock_impact, "ind")}
    ${
      (data.deduplicated_duplicates || []).length > 0
        ? `<div class="warn-banner" style="background:var(--accent-soft);border-color:var(--accent);color:var(--text-primary);margin-bottom:12px">
            <strong style="color:var(--accent)">同公司多股別去重規則：</strong>${data.deduplicated_duplicates.map((d) => escapeHtml(d.note)).join(" ｜ ")}
           </div>`
        : ""
    }

    <div class="sector-tabs">
      ${data.sectors
        .map(
          (sec) => `
          <button class="quick-pill ${sec.sector === activeSec.sector ? "active" : ""}" data-ind-sec="${escapeHtml(sec.sector)}">
            ${escapeHtml(sec.label)} <span class="mono">(${sec.eligible_count}/${sec.total_in_sector})</span>
          </button>
        `
        )
        .join("")}
    </div>

    <div class="kpi-strip">
      <div class="kpi-card"><span class="kpi-label">本產業獨立公司數</span><span class="kpi-value mono">${activeSec.total_in_sector} 間</span><span class="kpi-note">${escapeHtml(activeSec.sector)}（已合併同公司雙重股別）</span></div>
      <div class="kpi-card"><span class="kpi-label">正式合資格 Top 10</span><span class="kpi-value mono pos">${activeSec.eligible_count} 間</span><span class="kpi-note">須通過全部 8/8 硬性初篩</span></div>
      <div class="kpi-card"><span class="kpi-label">Turnaround / 待核實 1 項</span><span class="kpi-value mono" style="color:var(--accent)">${(activeSec.turnaround_watch || []).length} / ${(activeSec.pending_one || []).length}</span><span class="kpi-note">N/M 虧轉盈不列重試，缺值取回後須再比門檻</span></div>
      <div class="kpi-card"><span class="kpi-label">候選 / 未通過 / 不足</span><span class="kpi-value mono warn">${activeSec.candidates.length} / ${activeSec.failed_screening.length} / ${activeSec.insufficient_data.length}</span><span class="kpi-note">需重新核對：${activeSec.needs_recheck_count} 間</span></div>
    </div>

    ${renderIndustryTableBlock(`正式 Top 10（實際合資格 ${activeSec.top10.length} 間，同一公司僅佔 1 個排名）`, activeSec.top10, true)}
    ${(activeSec.turnaround_watch || []).length > 0 ? renderIndustryTableBlock(`Turnaround 觀察（EPS 虧轉盈 · 其餘初篩全過，供人工覆核）`, activeSec.turnaround_watch, false) : ""}
    ${(activeSec.pending_one || []).length > 0 ? renderIndustryTableBlock(`待核實 1 項（7 通過 · 0 未達 · 0 N/M · 1 真缺值，取回後仍須比較門檻）`, activeSec.pending_one, false) : ""}
    ${renderIndustryTableBlock("候選觀察名單（列出明確不達標及缺失欄位）", activeSec.candidates, false)}
    ${renderIndustryTableBlock("未通過初篩 / 資料不足", [...activeSec.failed_screening, ...activeSec.insufficient_data], false)}
  `;

  document.getElementById("ind-retry-unlock-btn")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const tickers = (btn.dataset.retryTickers || "").split(",").filter(Boolean);
    if (!tickers.length) return;
    btn.disabled = true;
    btn.textContent = "重試抓取中...";
    try {
      const res = await api.refreshUniverse(tickers, false);
      toast(`重試完成：成功 ${res.refreshed_count} 檔，失敗 ${res.failed_count} 檔`, "success");
      await checkBackendConnection();
      await fetchIndustryAndRender();
    } catch (err) {
      toast(err.message, "error");
      btn.disabled = false;
    }
  });
  main.querySelectorAll("[data-ind-sec]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.selectedIndustry = btn.dataset.indSec;
      renderIndustryView();
    });
  });
  main.querySelectorAll("[data-ind-win]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.revisionWindow = btn.dataset.indWin;
      fetchIndustryAndRender();
    });
  });
  main.querySelectorAll("[data-open]").forEach((el) => el.addEventListener("click", () => openStockDetail(el.dataset.open, false)));
}

function renderIndustryTableBlock(title, rows, isRanked) {
  return `
    <div class="card" style="margin-bottom:16px">
      <div class="card-header"><div class="card-title">${escapeHtml(title)}</div></div>
      ${
        rows.length === 0
          ? `<div class="empty-state" style="padding:24px">此分類目前無標的。</div>`
          : `
          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  ${isRanked ? `<th class="center">本輪 / 上輪 / 變化</th>` : `<th class="center">初篩（通/未達/缺）</th>`}
                  <th>標的</th>
                  <th class="right">市值</th>
                  <th class="right">AlphaLens</th>
                  <th class="right">Lawrence (覆蓋%)</th>
                  <th class="right">Growth</th>
                  <th class="right">Quality</th>
                  <th class="right">Val</th>
                  <th class="right">Rev/Cat</th>
                  <th class="right">Moat</th>
                  <th class="right">合理價 / MOS</th>
                  <th class="center">資料完整度 / 初篩覆蓋</th>
                </tr>
              </thead>
              <tbody>
                ${rows
                  .map((r) => {
                    const failTxt = (r.failed_labels || []).length ? `未達：${r.failed_labels.join("、")}` : "";
                    const missTxt = (r.pending_missing_fields || []).length
                      ? `缺：${r.pending_missing_fields.map((m) => m.label).join("、")}`
                      : "";
                    const reasonHtml =
                      !isRanked && (failTxt || missTxt)
                        ? `<div style="font-size:10px;white-space:normal;max-width:170px;margin-top:3px">
                            ${failTxt ? `<div class="neg">${escapeHtml(failTxt)}</div>` : ""}
                            ${missTxt ? `<div class="warn">${escapeHtml(missTxt)}</div>` : ""}
                           </div>`
                        : "";
                    return `
                    <tr>
                      <td class="center mono">
                        ${
                          isRanked
                            ? `<strong>#${r.rank}</strong> <span class="muted">/ ${r.prev_rank ? `#${r.prev_rank}` : "新"}</span> ${r.rank_change > 0 ? `<span class="pos">▲${r.rank_change}</span>` : r.rank_change < 0 ? `<span class="neg">▼${Math.abs(r.rank_change)}</span>` : ""}`
                            : `<span class="val-tag ${r.status_bucket === "待核實 1 項" ? "val-fair" : "val-muted"}">${escapeHtml(r.passed_rules)}</span>${reasonHtml}`
                        }
                      </td>
                      <td>
                        <div class="stock-cell" data-open="${escapeHtml(r.ticker)}">
                          <span class="ticker-pill mono">${escapeHtml(r.ticker)}</span>
                          <div class="stock-meta">
                            <span class="stock-name-main">${escapeHtml(r.zh_name || r.name)} ${(r.merged_tickers || []).length ? `<span class="val-tag val-muted" style="font-size:10px">合併 ${escapeHtml(r.merged_tickers.join(","))}</span>` : ""} ${r.red_flag_count > 0 ? `<span class="val-tag val-expensive" style="font-size:10px" title="${escapeHtml((r.red_flags || []).map((f) => f.label).join("、"))}">🚩 ${r.red_flag_count}</span>` : ""}</span>
                            <span class="stock-name-sub">${fmtPrice(r.price)}</span>
                          </div>
                        </div>
                      </td>
                      <td class="right mono">
                        <div>${fmtLargeUSD(r.market_cap, "資料不足")}</div>
                        ${marketCapMethodTag(r.market_cap_method, r.market_cap_label, true)}
                      </td>
                      <td class="right mono">${r.alphalens_score.toFixed(1)} (${escapeHtml(r.alphalens_grade)})</td>
                      <td class="right mono" style="font-weight:800;color:var(--accent)">
                        ${r.lawrence_score.toFixed(1)}<span style="font-size:10px;color:var(--text-muted)">/${r.lawrence_max_available.toFixed(0)}</span>
                        <div style="font-size:10px;color:var(--text-muted)">覆蓋 ${r.lawrence_covered_pct ?? r.lawrence_max_available}%</div>
                      </td>
                      <td class="right mono">${fmtScoreOrUnrated(r.growth_score)}</td>
                      <td class="right mono">${fmtScoreOrUnrated(r.quality_score)}</td>
                      <td class="right mono">${fmtScoreOrUnrated(r.valuation_score)}</td>
                      <td class="right mono">${fmtScoreOrUnrated(r.revision_score)}</td>
                      <td class="right mono">${fmtScoreOrUnrated(r.moat_score)}</td>
                      <td class="right mono">${fmtPrice(r.fair_value, "—")}<div style="font-size:11px" class="${(r.margin_of_safety || 0) >= 0 ? "pos" : "neg"}">MOS ${fmtPct(r.margin_of_safety, true, 1, "—")}</div></td>
                      <td class="center mono">
                        <div>資料 ${r.completeness_pct.toFixed(0)}%</div>
                        <div style="font-size:10px;color:${(r.screen_coverage_pct ?? 100) >= 100 ? "var(--green)" : "var(--amber)"}">初篩 ${r.screen_covered_count ?? 8}/8</div>
                      </td>
                    </tr>
                  `;
                  })
                  .join("")}
              </tbody>
            </table>
          </div>
        `
      }
    </div>
  `;
}

/* =========================================================
   VIEW 4: MULTI-STOCK COMPARE (HIGHLIGHT BEST & WORST)
   ========================================================= */
function renderCompareView() {
  const main = document.getElementById("main-content");
  const items = state.compareItems || [];

  const rows = [
    { label: "AlphaLens 五力總分", fn: (s) => s.score.total, fmt: (v) => v.toFixed(1), better: "high" },
    { label: "Lawrence 雙週得分", fn: (s) => s.lawrence.total_score, fmt: (v) => v.toFixed(1), better: "high" },
    { label: "Lawrence 初篩通過數", fn: (s) => s.lawrence.passed_count, fmt: (v) => `${v}/8`, better: "high" },
    { label: "總市值", fn: (s) => s.market_cap, fmt: fmtLargeUSD, better: "none" },
    { label: "年度營收增長 (1Y)", fn: (s) => s.revenue_growth_detail?.annual_1y, fmt: (v) => fmtPct(v, true), better: "high" },
    { label: "營收 3 年 CAGR", fn: (s) => s.revenue_growth_detail?.cagr_3y, fmt: (v) => fmtPct(v, true), better: "high" },
    { label: "年度 GAAP EPS 增長", fn: (s) => s.eps_growth_detail?.annual_1y, fmt: (v) => fmtPct(v, true), better: "high" },
    { label: "ROIC 3 年平均", fn: (s) => s.roic_detail?.avg_3y ?? s.roic, fmt: (v) => fmtPct(v, false, 1), better: "high" },
    { label: "ROE (平均權益)", fn: (s) => s.roe, fmt: (v) => fmtPct(v, false, 1), better: "high" },
    { label: "ROA (平均資產)", fn: (s) => s.roa, fmt: (v) => fmtPct(v, false, 1), better: "high" },
    { label: "毛利率", fn: (s) => s.gross_margin, fmt: (v) => fmtPct(v, false, 1), better: "high" },
    { label: "營業利益率", fn: (s) => s.operating_margin, fmt: (v) => fmtPct(v, false, 1), better: "high" },
    { label: "年度 FCF (OCF−CapEx)", fn: (s) => s.cash_flow_detail?.annual_fcf, fmt: fmtLargeUSD, better: "high" },
    { label: "FCF 殖利率", fn: (s) => s.cash_flow_detail?.fcf_yield, fmt: (v) => fmtPct(v, false, 2), better: "high" },
    { label: "P/E (TTM)", fn: (s) => (s.pe_ratio > 0 ? s.pe_ratio : null), fmt: (v) => fmtRatio(v, "x", 1), better: "low" },
    { label: "Forward P/E", fn: (s) => (s.forward_pe > 0 ? s.forward_pe : null), fmt: (v) => fmtRatio(v, "x", 1), better: "low" },
    { label: "Forward PEG", fn: (s) => (s.peg_detail?.forward_peg > 0 ? s.peg_detail.forward_peg : null), fmt: (v) => fmtRatio(v, "", 2), better: "low" },
    { label: "負債權益比 (D/E)", fn: (s) => s.debt_to_equity, fmt: (v) => fmtRatio(v, "x", 2), better: "low" },
    { label: "Piotroski F-Score", fn: (s) => s.quality?.f_score, fmt: (v) => `${v}/9`, better: "high" },
    { label: "Altman Z-Score", fn: (s) => s.quality?.z_score, fmt: (v) => v.toFixed(2), better: "high" },
    { label: "EPS 30日共識修正", fn: (s) => s.analyst_revisions?.rev_30d_pct, fmt: (v) => fmtPct(v, true), better: "high" },
    { label: "總股東回報 (息+回購)", fn: (s) => s.shareholder_detail?.total_shareholder_yield, fmt: (v) => fmtPct(v, false, 2), better: "high" },
    { label: "估值安全邊際 (MOS)", fn: (s) => s.valuation?.margin_of_safety_pct, fmt: (v) => fmtPct(v, true, 1), better: "high" },
  ];

  main.innerHTML = `
    <div class="section-header">
      <div>
        <h1 class="section-title">多股基本面並排比較（高亮最佳 / 最差）</h1>
        <p class="section-sub">綠底標示該指標勝出者、紅底標示該指標最弱者，所有數據採統一 SEC + Yahoo 標準口徑</p>
      </div>
      <form id="compare-add-form" style="display:flex;gap:8px">
        <input type="text" id="compare-add-input" placeholder="新增代號 (如 TSM)" style="padding:8px 11px;border-radius:9px;border:1px solid var(--border);background:var(--bg-input);color:var(--text-primary);font-size:13px;width:160px" />
        <button type="submit" class="btn btn-primary btn-sm">+ 加入比較</button>
      </form>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="compare-chips">
        ${state.compareTickers.map((t, i) => `<span class="compare-chip mono"><span class="chip-dot" style="background:${getCompareColor(i)}"></span>${escapeHtml(t)}<button class="chip-remove" data-rm-compare="${escapeHtml(t)}">×</button></span>`).join("")}
      </div>
    </div>

    ${
      items.length === 0
        ? `<div class="card empty-state"><p>請至少選擇 2 檔美股比較。</p></div>`
        : `
        <div class="grid-score" style="grid-template-columns: 0.85fr 1.45fr">
          <div class="card">
            <div class="card-header"><div class="card-title">五力基本面雷達疊圖</div></div>
            <div class="chart-box">${renderRadarChart(items.map((s, i) => ({ name: s.ticker, color: getCompareColor(i), pillars: s.score.pillars })), 320)}</div>
          </div>
          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th>指標</th>
                  ${items.map((s, i) => `<th class="right"><span style="cursor:pointer" data-open="${escapeHtml(s.ticker)}"><span class="chip-dot" style="display:inline-block;background:${getCompareColor(i)}"></span> <strong class="mono">${escapeHtml(s.ticker)}</strong></span><div style="font-size:11px;color:var(--text-muted)">${fmtPrice(s.price)}</div></th>`).join("")}
                </tr>
              </thead>
              <tbody>
                ${rows
                  .map((r) => {
                    const vals = items.map((s) => r.fn(s));
                    const valid = vals.filter((v) => v !== null && v !== undefined && !Number.isNaN(v));
                    let bestVal = null;
                    let worstVal = null;
                    if (valid.length >= 2 && r.better !== "none") {
                      bestVal = r.better === "high" ? Math.max(...valid) : Math.min(...valid);
                      worstVal = r.better === "high" ? Math.min(...valid) : Math.max(...valid);
                    }
                    return `
                      <tr>
                        <td style="font-weight:600;color:var(--text-secondary)">${escapeHtml(r.label)}</td>
                        ${vals
                          .map((v) => {
                            const isBest = bestVal !== null && v === bestVal && bestVal !== worstVal;
                            const isWorst = worstVal !== null && v === worstVal && bestVal !== worstVal;
                            const cls = isBest ? "winner-cell" : isWorst ? "loser-cell" : "";
                            return `<td class="right mono ${cls}">${v !== null && v !== undefined ? r.fmt(v) : "資料不足"}</td>`;
                          })
                          .join("")}
                      </tr>
                    `;
                  })
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>
      `
    }
  `;

  document.getElementById("compare-add-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const sym = (document.getElementById("compare-add-input")?.value || "").trim().toUpperCase().replace(/^\$/, "");
    if (!sym || state.compareTickers.includes(sym)) return;
    if (state.compareTickers.length >= 4) { toast("最多比較 4 檔", "error"); return; }
    state.compareTickers.push(sym);
    updateNavBadges();
    await fetchCompareAndRender();
  });
  main.querySelectorAll("[data-rm-compare]").forEach((b) => b.addEventListener("click", () => {
    state.compareTickers = state.compareTickers.filter((t) => t !== b.dataset.rmCompare);
    updateNavBadges();
    fetchCompareAndRender();
  }));
  main.querySelectorAll("[data-open]").forEach((el) => el.addEventListener("click", () => openStockDetail(el.dataset.open, false)));
  attachTooltipListeners(main);
}

/* =========================================================
   VIEW 5: DATA QUALITY CENTER (Part 9)
   ========================================================= */
function renderQualityCenterView() {
  const main = document.getElementById("main-content");
  const d = state.qualityData;
  if (!d) return;
  if (d.sync_state) updateSyncIndicator(d.sync_state);
  const sc = d.status_counts || {};

  main.innerHTML = `
    <div class="section-header">
      <div>
        <h1 class="section-title">Data Quality Center 數據品質與同步中心</h1>
        <p class="section-sub">監控每一檔研究標的之來源驗證狀態、口徑差異警告與缺失欄位；抓取失敗時絕不覆蓋已驗證歷史數據</p>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button class="btn btn-outline btn-sm" id="dq-refresh-missing-btn">↻ 僅補抓缺失 / 未驗證標的</button>
        <button class="btn btn-primary btn-sm" id="dq-refresh-all-btn">↻ 一鍵更新全部股票</button>
      </div>
    </div>

    ${renderUnlockImpactBanner(d.unlock_impact, "dq")}

    <div class="kpi-strip">
      <div class="kpi-card"><span class="kpi-label">一般資料完整度</span><span class="kpi-value mono">${d.avg_completeness_pct}%</span><span class="kpi-note">共 ${d.total_universe} 檔研究股票</span></div>
      <div class="kpi-card"><span class="kpi-label">初篩覆蓋率 (8 項硬篩)</span><span class="kpi-value mono" style="color:var(--accent)">${d.avg_screen_coverage_pct ?? 0}%</span><span class="kpi-note">與資料完整度分開統計 · Turnaround ${d.turnaround_count || 0} 檔</span></div>
      <div class="kpi-card"><span class="kpi-label">綠色：已核對 / 橙色：來源差異</span><span class="kpi-value mono"><span class="pos">${sc.verified || 0}</span> / <span style="color:#fb923c">${sc.discrepancy || 0}</span></span><span class="kpi-note">FCF 已統一採年度 OCF − CapEx 口徑</span></div>
      <div class="kpi-card"><span class="kpi-label">黃色：需核對 / 紅灰：異常</span><span class="kpi-value mono"><span class="warn">${sc.recheck || 0}</span> / <span class="neg">${sc.failed || 0}</span> / <span class="muted">${sc.insufficient || 0}</span></span><span class="kpi-note">保留最後一次成功數據與時間戳</span></div>
    </div>

    <!-- P0-4: Persistent Storage & Backup/Restore Verification Card -->
    <div class="card" style="margin-bottom:16px">
      <div class="card-header">
        <div>
          <div class="card-title">永久儲存狀態與備份還原驗證</div>
          <div class="card-subtitle">
            引擎：<strong class="mono">${escapeHtml(d.storage?.backend || "sqlite_wal")}</strong> ·
            永久保存：<strong class="${d.storage?.persistent ? "pos" : "neg"}">${d.storage?.persistent ? "已啟用" : "暫時性磁碟（重新部署會重置）"}</strong> ·
            已存快取 <strong class="mono">${d.table_row_counts?.stock_cache ?? 0}</strong> 檔 ·
            研究筆記 <strong class="mono">${d.table_row_counts?.research_notes ?? 0}</strong> 筆 ·
            雙週快照 <strong class="mono">${d.table_row_counts?.biweekly_cycles ?? 0}</strong> 輪
          </div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
          <button class="btn btn-primary btn-sm" id="dq-verify-persist-btn">✓ 測試永久儲存與備份還原</button>
          <a class="btn btn-outline btn-sm" href="/api/backup/full?download=true" download>下載完整備份 (.json)</a>
          <label class="btn btn-outline btn-sm" style="cursor:pointer;margin:0">
            匯入還原備份
            <input type="file" id="dq-restore-file" accept=".json,application/json" style="display:none" />
          </label>
        </div>
      </div>
      ${d.storage?.warning ? `<div class="warn-banner" style="margin-top:8px">${escapeHtml(d.storage.warning)}</div>` : ""}
      <div id="dq-verify-result" style="font-size:12px;color:var(--text-secondary)"></div>
    </div>

    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th>標的</th>
            <th>狀態</th>
            <th class="right">資料完整度</th>
            <th class="right">初篩覆蓋率</th>
            <th>資料來源 / SEC FY</th>
            <th>初篩缺項 / 口徑差異 / 失敗原因</th>
            <th>最後成功更新</th>
            <th class="center">操作</th>
          </tr>
        </thead>
        <tbody>
          ${d.items
            .map(
              (r) => `
              <tr>
                <td><span class="ticker-pill mono" style="cursor:pointer" data-open="${escapeHtml(r.ticker)}">${escapeHtml(r.ticker)}</span> <span style="margin-left:6px;font-weight:600">${escapeHtml(r.name)}</span> ${r.is_turnaround ? `<span class="val-tag val-fair" style="font-size:10px">Turnaround</span>` : ""}</td>
                <td>${dqBadgeHTML(r.overall_status)}</td>
                <td class="right mono" style="font-weight:700">${r.completeness_pct.toFixed(0)}%</td>
                <td class="right mono" style="font-weight:700;color:${(r.screen_coverage_pct ?? 0) >= 100 ? "var(--green)" : "var(--amber)"}">${r.screen_covered_count ?? 0}/${r.screen_total_count ?? 8} (${(r.screen_coverage_pct ?? 0).toFixed(0)}%)</td>
                <td style="font-size:12px">${escapeHtml(r.data_source)} ${r.sec_latest_fy ? `(FY${escapeHtml(r.sec_latest_fy)})` : ""}</td>
                <td style="white-space:normal;max-width:360px;font-size:11px">
                  ${r.last_error ? `<div class="neg">失敗：${escapeHtml(r.last_error)}</div>` : ""}
                  ${(r.screen_missing_fields || []).length ? `<div class="warn">初篩缺項：${r.screen_missing_fields.map((x) => escapeHtml(x)).join("、")}</div>` : ""}
                  ${r.discrepancies.length ? `<div style="color:#fb923c">${r.discrepancies.map((x) => escapeHtml(x)).join("；")}</div>` : ""}
                  ${r.missing_fields.length ? `<div class="muted">一般缺項：${r.missing_fields.map((x) => escapeHtml(x)).join("、")}</div>` : (!(r.screen_missing_fields || []).length ? `<span class="pos">資料與初篩欄位齊全</span>` : "")}
                </td>
                <td class="mono" style="font-size:11px;color:var(--text-muted)">${fmtTimestamp(r.last_successful_update)}</td>
                <td class="center"><button class="btn btn-outline btn-sm" data-dq-one="${escapeHtml(r.ticker)}">更新</button></td>
              </tr>
            `
            )
            .join("")}
        </tbody>
      </table>
    </div>
  `;

  document.getElementById("dq-verify-persist-btn")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const out = document.getElementById("dq-verify-result");
    btn.disabled = true;
    btn.textContent = "驗證中...";
    try {
      const res = await api.verifyStorageRoundtrip();
      const ok = res.write_read_ok && res.backup_restore_roundtrip_ok;
      if (out) {
        out.innerHTML = `<div style="margin-top:8px;padding:8px 10px;border-radius:8px;background:var(--bg-elevated);border:1px solid ${ok ? "var(--green)" : "var(--red)"}">
          <strong class="${ok ? "pos" : "neg"}">${ok ? "✓ 永久儲存與備份還原 Roundtrip 驗證通過！" : "✗ 驗證發現異常"}</strong>
          · 讀寫測試：${res.write_read_ok ? "通過" : "失敗"} · 備份還原一致性：${res.backup_restore_roundtrip_ok ? "100% 一致" : "異常"}
          · 股票快取 ${res.restored_row_counts?.stock_cache ?? 0}/${res.live_row_counts?.stock_cache ?? 0} · SHA-256：<span class="mono">${escapeHtml((res.checksum_sha256 || "").slice(0, 12))}</span>
          ${res.redeploy_safe ? `<span class="pos"> · 可安全跨重新部署保存</span>` : `<span class="warn"> · 提醒：雲端需配置 PostgreSQL DATABASE_URL</span>`}
        </div>`;
      }
      toast(ok ? "永久儲存與備份還原驗證通過" : "驗證失敗，請檢查訊息", ok ? "success" : "error");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "✓ 測試永久儲存與備份還原";
    }
  });
  document.getElementById("dq-restore-file")?.addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const txt = await file.text();
      const parsed = JSON.parse(txt);
      const res = await api.restoreFullBackup(parsed, "merge");
      toast(`還原完成！已還原快取 ${res.restored_counts?.stock_cache ?? 0} 檔、研究筆記 ${res.restored_counts?.research_notes ?? 0} 筆`, "success");
      await fetchQualityAndRender();
    } catch (err) {
      toast(`備份檔還原失敗：${err.message}`, "error");
    }
  });
  document.getElementById("dq-retry-unlock-btn")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const tickers = (btn.dataset.retryTickers || "").split(",").filter(Boolean);
    if (!tickers.length) return;
    btn.disabled = true;
    btn.textContent = "重試抓取中...";
    try {
      const res = await api.refreshUniverse(tickers, false);
      toast(`重試完成：成功 ${res.refreshed_count} 檔，失敗 ${res.failed_count} 檔`, "success");
      await checkBackendConnection();
      await fetchQualityAndRender();
    } catch (err) {
      toast(err.message, "error");
      btn.disabled = false;
    }
  });
  document.getElementById("dq-refresh-missing-btn")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "補抓缺失標的中...";
    try {
      const res = await api.refreshUniverse(null, true);
      toast(`補抓完成：成功 ${res.refreshed_count} 檔，失敗 ${res.failed_count} 檔`, "success");
      checkBackendConnection();
      await fetchQualityAndRender();
    } catch (err) {
      toast(err.message, "error");
      btn.disabled = false;
    }
  });
  document.getElementById("dq-refresh-all-btn")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "全池更新中...";
    try {
      const res = await api.refreshUniverse(null, false);
      toast(`全池更新完成：成功 ${res.refreshed_count} 檔，失敗 ${res.failed_count} 檔`, "success");
      checkBackendConnection();
      await fetchQualityAndRender();
    } catch (err) {
      toast(err.message, "error");
      btn.disabled = false;
    }
  });
  main.querySelectorAll("[data-dq-one]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const sym = btn.dataset.dqOne;
      btn.disabled = true;
      btn.textContent = "...";
      try {
        await api.getStock(sym, true);
        toast(`已更新 ${sym}`, "success");
        await fetchQualityAndRender();
      } catch (err) {
        toast(err.message, "error");
        btn.disabled = false;
        btn.textContent = "更新";
      }
    });
  });
  main.querySelectorAll("[data-open]").forEach((el) => el.addEventListener("click", () => openStockDetail(el.dataset.open, false)));
}

/* =========================================================
   VIEW 6: BIWEEKLY RESEARCH DASHBOARD (Part 10)
   ========================================================= */
function renderBiweeklyView() {
  const main = document.getElementById("main-content");
  const d = state.biweeklyData;
  if (!d) return;
  const fc = d.fundamental_changes || { items: [], top_improvers: [], top_deteriorators: [], has_baseline: false };
  const rfList = d.red_flag_stocks || [];

  main.innerHTML = `
    <div class="section-header">
      <div>
        <h1 class="section-title">Biweekly Research Dashboard 雙週基本面研究管理</h1>
        <p class="section-sub">本輪開始：${escapeHtml(d.start_date)} · 下次研究日：${escapeHtml(d.next_date)} · 模型版本：${escapeHtml(d.versions.alphalens)} / ${escapeHtml(d.versions.lawrence)}</p>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button class="btn btn-primary btn-sm" id="bw-oneclick-report-btn">✨ 一鍵完成雙週研究報告</button>
        <button class="btn btn-outline btn-sm" id="bw-snapshot-btn">封存本輪雙週快照</button>
        <a class="btn btn-outline btn-sm" href="/api/biweekly/report/export?format=markdown" download>下載報告 (.md)</a>
        <a class="btn btn-outline btn-sm" href="/api/export?format=csv" download>匯出 CSV</a>
        <a class="btn btn-outline btn-sm" href="/api/backup/full?download=true" download>完整資料庫備份</a>
      </div>
    </div>

    <div class="warn-banner" style="background:var(--accent-soft);border-color:var(--accent);color:var(--text-primary)">
      <strong style="color:var(--accent)">最優先處理事項：</strong>${escapeHtml(d.next_priority)}
    </div>

    <div class="kpi-strip">
      <div class="kpi-card"><span class="kpi-label">合資格公司人工覆核</span><span class="kpi-value mono">${d.eligible_reviewed_count ?? 0} <span style="font-size:13px;color:var(--text-muted)">/ ${d.eligible_company_count ?? 0} 間</span></span><span class="kpi-note">全池初篩已完成 ${d.screened_complete_count ?? d.total_universe}/${d.total_universe} 檔 · 評估中 ${d.in_progress_count} · 需覆核 ${d.needs_review_count}</span></div>
      <div class="kpi-card"><span class="kpi-label">基本面變化（改善 / 惡化）</span><span class="kpi-value mono"><span class="pos">🟢 ${fc.improved_count || 0}</span> / <span class="neg">🔴 ${fc.deteriorated_count || 0}</span></span><span class="kpi-note">對比 ${escapeHtml(fc.baseline_cycle?.cycle_id || "尚未封存上輪")}</span></div>
      <div class="kpi-card"><span class="kpi-label">基本面警報待覆核</span><span class="kpi-value mono neg">🚩 ${d.red_flag_total_stocks || 0} 間</span><span class="kpi-note">供人工覆核，不改動評分權重</span></div>
      <div class="kpi-card"><span class="kpi-label">新入榜 / 跌出 / 歷史週期</span><span class="kpi-value mono"><span class="pos">+${d.new_entries.length}</span> / <span class="neg">-${d.dropped_out.length}</span> · ${d.cycles.length}輪</span><span class="kpi-note">平均完整度 ${d.avg_completeness_pct}%</span></div>
    </div>

    <!-- Feature 2: Fundamental Change Monitor -->
    <div class="card" style="margin-bottom:16px">
      <div class="card-header">
        <div>
          <div class="card-title">📊 Fundamental Change Monitor（基本面變化監察）</div>
          <div class="card-subtitle">追蹤每兩星期邊間公司基本面正在改善、邊間正在惡化（基準快照：${escapeHtml(fc.baseline_cycle?.cycle_id || "無")}）</div>
        </div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
          <select id="fc-cycle-select" style="padding:5px 8px;border-radius:7px;background:var(--bg-input);color:var(--text-primary);border:1px solid var(--border);font-size:12px">
            ${(d.cycles || []).map((c) => `<option value="${escapeHtml(c.cycle_id)}" ${fc.baseline_cycle?.cycle_id === c.cycle_id ? "selected" : ""}>對比 ${escapeHtml(c.cycle_id)} (${c.universe_count}檔)</option>`).join("")}
          </select>
        </div>
      </div>
      <div id="fc-table-container">
        ${
          !(fc.items || []).length
            ? `<p style="font-size:12px;color:var(--text-muted);padding:8px 0">尚無可對比的歷史快照變化，請先點「封存本輪雙週快照」。</p>`
            : `<div class="table-wrap">
                <table class="data-table">
                  <thead>
                    <tr>
                      <th>股票</th>
                      <th>產業</th>
                      <th class="right">上輪評分</th>
                      <th class="right">今輪評分</th>
                      <th class="right">變化</th>
                      <th>主要原因</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${fc.items
                      .slice(0, 20)
                      .map(
                        (c) => `
                        <tr>
                          <td><span class="ticker-pill mono" style="cursor:pointer" data-open="${escapeHtml(c.ticker)}">${escapeHtml(c.ticker)}</span> <span style="font-size:12px;margin-left:4px">${escapeHtml(c.name)}</span></td>
                          <td style="font-size:11px;color:var(--text-muted)">${escapeHtml(c.sector_label)}</td>
                          <td class="right mono">${c.prev_score.toFixed(1)}</td>
                          <td class="right mono" style="font-weight:700">${c.curr_score.toFixed(1)}</td>
                          <td class="right mono" style="font-weight:800">
                            ${c.delta > 0.2 ? `<span class="pos">🟢 +${c.delta.toFixed(1)}</span>` : c.delta < -0.2 ? `<span class="neg">🔴 ${c.delta.toFixed(1)}</span>` : `<span class="muted">0.0</span>`}
                          </td>
                          <td style="white-space:normal;font-size:12px">${escapeHtml(c.reason_summary)}</td>
                        </tr>
                      `
                      )
                      .join("")}
                  </tbody>
                </table>
              </div>`
        }
      </div>
    </div>

    <!-- Feature 3: Fundamental Red Flags -->
    <div class="card" style="margin-bottom:16px">
      <div class="card-header">
        <div>
          <div class="card-title">🚩 Fundamental Red Flags（基本面警報監察）</div>
          <div class="card-subtitle">自動偵測營收連兩季放緩、毛利率持續下降、EPS 預測下調、FCF 由正轉負、負債急升、股份大幅稀釋（僅供覆核，不改動原有評分權重）</div>
        </div>
        <span class="val-tag val-expensive">${d.red_flag_total_stocks || 0} 間觸發警報</span>
      </div>
      ${
        rfList.length === 0
          ? `<p style="font-size:12px;color:var(--green)">目前全池未偵測到重大基本面警報。</p>`
          : `<div class="table-wrap">
              <table class="data-table">
                <thead><tr><th>股票</th><th>產業</th><th class="right">Lawrence</th><th>觸發警報與詳情</th></tr></thead>
                <tbody>
                  ${rfList
                    .slice(0, 15)
                    .map(
                      (r) => `
                      <tr>
                        <td><span class="ticker-pill mono" style="cursor:pointer" data-open="${escapeHtml(r.ticker)}">${escapeHtml(r.ticker)}</span> <span style="font-size:12px;margin-left:4px">${escapeHtml(r.name)}</span></td>
                        <td style="font-size:11px;color:var(--text-muted)">${escapeHtml(r.sector_label)}</td>
                        <td class="right mono">${r.lawrence_score.toFixed(1)}</td>
                        <td style="white-space:normal;font-size:12px">
                          ${(r.red_flags || [])
                            .map((f) => `<div style="margin-bottom:2px"><span class="val-tag ${f.severity === "high" ? "val-expensive" : "val-fair"}" style="font-size:10px">${escapeHtml(f.label)}</span> <span style="color:var(--text-secondary)">${escapeHtml(f.detail)}</span></div>`)
                            .join("")}
                        </td>
                      </tr>
                    `
                    )
                    .join("")}
                </tbody>
              </table>
            </div>`
      }
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-header"><div class="card-title">盈利預測 30 日上調標的</div></div>
        ${
          d.upward_revisions.length === 0
            ? `<p style="font-size:12px;color:var(--text-muted)">目前無顯著上調（> +0.5%）標的。</p>`
            : d.upward_revisions.map((r) => `<div class="metric-row"><span style="cursor:pointer;font-weight:700" data-open="${escapeHtml(r.ticker)}">${escapeHtml(r.ticker)} · ${escapeHtml(r.name)}</span><span class="mono pos">+${r.rev_30d_pct.toFixed(2)}% (▲${r.up_30d ?? 0})</span></div>`).join("")
        }
      </div>
      <div class="card">
        <div class="card-header"><div class="card-title">盈利預測 30 日下調標的</div></div>
        ${
          d.downward_revisions.length === 0
            ? `<p style="font-size:12px;color:var(--text-muted)">目前無顯著下調（< -0.5%）標的。</p>`
            : d.downward_revisions.map((r) => `<div class="metric-row"><span style="cursor:pointer;font-weight:700" data-open="${escapeHtml(r.ticker)}">${escapeHtml(r.ticker)} · ${escapeHtml(r.name)}</span><span class="mono neg">${r.rev_30d_pct.toFixed(2)}% (▼${r.down_30d ?? 0})</span></div>`).join("")
        }
      </div>
    </div>

    <div class="card">
      <div class="card-header"><div class="card-title">研究狀態與催化劑／護城河評估清單</div></div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>標的</th><th>初篩</th><th class="right">Lawrence</th><th>研究狀態</th><th>催化劑 (0–10)</th><th>護城河 (0–10)</th><th class="center">儲存</th></tr></thead>
          <tbody>
            ${d.items
              .map(
                (it) => `
                <tr>
                  <td><span class="ticker-pill mono" style="cursor:pointer" data-open="${escapeHtml(it.ticker)}">${escapeHtml(it.ticker)}</span> <span style="font-size:12px;margin-left:5px">${escapeHtml(it.name)}</span></td>
                  <td><span class="val-tag ${it.eligible ? "val-cheap" : "val-muted"}">${escapeHtml(it.status_bucket)}</span></td>
                  <td class="right mono" style="font-weight:700">${it.lawrence_score.toFixed(1)}</td>
                  <td>
                    <select data-bw-st="${escapeHtml(it.ticker)}" style="padding:4px 7px;border-radius:6px;background:var(--bg-input);color:var(--text-primary);border:1px solid var(--border);font-size:12px">
                      ${["未評估", "評估中", "已完成", "需覆核"].map((st) => `<option value="${st}" ${it.research_status === st ? "selected" : ""}>${st}</option>`).join("")}
                    </select>
                  </td>
                  <td><input type="number" step="0.5" min="0" max="10" data-bw-cat="${escapeHtml(it.ticker)}" value="${it.catalyst_score ?? ""}" style="width:68px;padding:4px 6px;border-radius:6px;background:var(--bg-input);color:var(--text-primary);border:1px solid var(--border);font-size:12px" /></td>
                  <td><input type="number" step="0.5" min="0" max="10" data-bw-moat="${escapeHtml(it.ticker)}" value="${it.moat_score ?? ""}" style="width:68px;padding:4px 6px;border-radius:6px;background:var(--bg-input);color:var(--text-primary);border:1px solid var(--border);font-size:12px" /></td>
                  <td class="center"><button class="btn btn-outline btn-sm" data-bw-save="${escapeHtml(it.ticker)}">儲存</button></td>
                </tr>
              `
              )
              .join("")}
          </tbody>
        </table>
      </div>
    </div>
  `;

  document.getElementById("bw-oneclick-report-btn")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "生成雙週報告中...";
    try {
      const rep = await api.getBiweeklyReport();
      const pr = rep.pending_reviews || {};
      const html = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:12px">
          <div style="font-size:12px;color:var(--text-secondary)">獨立公司 <strong>${rep.unique_company_count}</strong> 間 · 合資格 <strong>${rep.eligible_count}</strong> 間 · 生成日期 ${escapeHtml(rep.report_date)}</div>
          <div style="display:flex;gap:8px">
            <a class="btn btn-primary btn-sm" href="/api/biweekly/report/export?format=markdown" download>下載 Markdown (.md)</a>
            <a class="btn btn-outline btn-sm" href="/api/biweekly/report/export?format=json" download>下載 JSON</a>
          </div>
        </div>
        ${rep.top_action ? `<div style="padding:10px 12px;border-radius:8px;background:rgba(59,130,246,0.12);border:1px solid var(--accent);margin:8px 0 12px;font-size:12px"><strong>🎯 本輪最優先動作：</strong>${escapeHtml(rep.top_action.title)}<div style="color:var(--text-secondary);margin-top:3px">${escapeHtml(rep.top_action.reason || "")}</div></div>` : ""}
        <h4 style="margin:10px 0 6px;font-size:14px">1. 最值得深入研究嘅 10 隻股票</h4>
        <div class="table-wrap" style="margin-bottom:12px">
          <table class="data-table">
            <thead><tr><th>#</th><th>股票</th><th>產業</th><th class="right">Lawrence</th><th class="right">估值空間</th><th>入選原因</th></tr></thead>
            <tbody>
              ${(rep.top_10_deep_dive || []).map((r) => `
                <tr>
                  <td class="mono">#${r.rank}</td>
                  <td><strong>${escapeHtml(r.ticker)}</strong> ${escapeHtml(r.name)}</td>
                  <td style="font-size:11px">${escapeHtml(r.sector_label)}</td>
                  <td class="right mono">${r.lawrence_score.toFixed(1)}</td>
                  <td class="right mono">${r.upside_pct != null ? `${r.upside_pct > 0 ? "+" : ""}${r.upside_pct.toFixed(1)}%` : "—"}</td>
                  <td style="white-space:normal;font-size:11px">${escapeHtml((r.reasons || []).join("；"))}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
        <div class="grid-2" style="margin-bottom:12px">
          <div style="padding:10px;border-radius:8px;background:var(--bg-elevated);border:1px solid var(--border)">
            <div style="font-weight:700;margin-bottom:6px;color:var(--green)">2. 🟢 基本面改善最大</div>
            ${(rep.top_improvers || []).length ? rep.top_improvers.slice(0, 6).map((c) => `<div style="font-size:12px;margin-bottom:4px"><strong>${escapeHtml(c.ticker)}</strong> ${c.prev_score.toFixed(1)}→${c.curr_score.toFixed(1)} (<span class="pos">+${c.delta.toFixed(1)}</span>) · ${escapeHtml(c.reason_summary)}</div>`).join("") : `<div style="font-size:12px;color:var(--text-muted)">尚無顯著改善或未有上輪快照</div>`}
          </div>
          <div style="padding:10px;border-radius:8px;background:var(--bg-elevated);border:1px solid var(--border)">
            <div style="font-weight:700;margin-bottom:6px;color:var(--red)">3. 🔴 基本面惡化最大</div>
            ${(rep.top_deteriorators || []).length ? rep.top_deteriorators.slice(0, 6).map((c) => `<div style="font-size:12px;margin-bottom:4px"><strong>${escapeHtml(c.ticker)}</strong> ${c.prev_score.toFixed(1)}→${c.curr_score.toFixed(1)} (<span class="neg">${c.delta.toFixed(1)}</span>) · ${escapeHtml(c.reason_summary)}</div>`).join("") : `<div style="font-size:12px;color:var(--text-muted)">尚無顯著惡化或未有上輪快照</div>`}
          </div>
        </div>
        <div style="padding:10px;border-radius:8px;background:var(--bg-elevated);border:1px solid var(--border);margin-bottom:12px;font-size:12px">
          <div style="font-weight:700;margin-bottom:6px">4. 11 個 Sector Top 10 摘要（同公司已去重）</div>
          ${(rep.sector_top10 || []).map((s) => `<div style="margin-bottom:3px"><strong>${escapeHtml(s.label)}</strong> (${s.eligible_count}/${s.total_in_sector})：${s.top10.length ? s.top10.map((x) => `${escapeHtml(x.ticker)}(${x.lawrence_score.toFixed(0)})`).join("、") : "無合資格"}</div>`).join("")}
        </div>
        <div style="padding:10px;border-radius:8px;background:var(--bg-elevated);border:1px solid var(--border);font-size:12px">
          <div style="font-weight:700;margin-bottom:6px">5. 尚待覆核事項</div>
          <div>• 新入榜：${(rep.new_entries || []).map((x) => escapeHtml(x.ticker)).join("、") || "無"} ｜ 跌出榜：${(rep.dropped_out || []).map((x) => escapeHtml(x.ticker)).join("、") || "無"}</div>
          <div>• 待確認 AI 建議分數：${(pr.ai_pending_confirm || []).length} 檔</div>
          <div>• EPS 虧轉盈 (Turnaround) 待覆核：${(pr.turnaround_review || []).length} 間（${(pr.turnaround_review || []).slice(0, 10).map((x) => escapeHtml(x.ticker)).join("、")}）</div>
          <div>• 基本面警報待覆核：${(pr.red_flag_review || []).length} 間 ｜ 初篩缺項標的：${(pr.missing_screen_review || []).length} 間</div>
        </div>
      `;
      openInspectorModal(`AlphaLens 雙週研究報告 (${rep.report_date})`, "已自動整理 11 產業 Top 10、變化監察、深入研究前 10 強與待覆核清單", html);
    } catch (err) {
      toast(`生成雙週報告失敗：${err.message}`, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "✨ 一鍵完成雙週研究報告";
    }
  });
  document.getElementById("fc-cycle-select")?.addEventListener("change", async (e) => {
    const cid = e.target.value;
    try {
      const updated = await api.getFundamentalChanges(cid);
      state.biweeklyData.fundamental_changes = updated;
      renderBiweeklyView();
    } catch (err) {
      toast(err.message, "error");
    }
  });
  document.getElementById("bw-snapshot-btn")?.addEventListener("click", async () => {
    try {
      const res = await api.createBiweeklySnapshot();
      toast(`已封存雙週研究快照：${res.cycle_id}（共 ${res.universe_count} 檔）`, "success");
      await fetchBiweeklyAndRender();
    } catch (err) {
      toast(err.message, "error");
    }
  });
  main.querySelectorAll("[data-bw-save]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const sym = btn.dataset.bwSave;
      const st = main.querySelector(`[data-bw-st="${sym}"]`)?.value;
      const cs = main.querySelector(`[data-bw-cat="${sym}"]`)?.value;
      const ms = main.querySelector(`[data-bw-moat="${sym}"]`)?.value;
      try {
        await api.updateResearchNote(sym, {
          status: st,
          catalyst_score: cs !== "" ? Number(cs) : null,
          moat_score: ms !== "" ? Number(ms) : null,
        });
        toast(`已更新 ${sym} 研究進度`, "success");
        await fetchBiweeklyAndRender();
      } catch (err) {
        toast(err.message, "error");
      }
    });
  });
  main.querySelectorAll("[data-open]").forEach((el) => el.addEventListener("click", () => openStockDetail(el.dataset.open, false)));
}

/* =========================================================
   VIEW 7: WATCHLIST (PRESERVED)
   ========================================================= */
function renderWatchlistView() {
  const main = document.getElementById("main-content");
  const list = state.watchlistItems || [];
  const validStocks = list.map((x) => x.stock).filter(Boolean);
  const avgScore = validStocks.length ? validStocks.reduce((acc, s) => acc + s.score.total, 0) / validStocks.length : 0;
  const hitCount = list.filter((x) => x.target_price && x.stock && x.stock.price <= x.target_price).length;

  main.innerHTML = `
    <div class="section-header">
      <div>
        <h1 class="section-title">自選股追蹤清單</h1>
        <p class="section-sub">設定個人目標買進價與筆記，自動儲存於本地 SQLite 資料庫</p>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <form id="watch-add-form" style="display:flex;gap:8px">
          <input type="text" id="watch-add-input" placeholder="新增代號 (如 COST)" style="padding:8px 11px;border-radius:9px;border:1px solid var(--border);background:var(--bg-input);color:var(--text-primary);font-size:13px;width:155px" />
          <button type="submit" class="btn btn-primary btn-sm">+ 新增自選</button>
        </form>
        ${list.length >= 2 ? `<button class="btn btn-outline btn-sm" id="compare-watchlist-btn">並排比較前 4 檔</button>` : ""}
      </div>
    </div>

    <div class="kpi-strip">
      <div class="kpi-card"><span class="kpi-label">追蹤標的總數</span><span class="kpi-value mono">${list.length} 檔</span></div>
      <div class="kpi-card"><span class="kpi-label">平均五力評分</span><span class="kpi-value mono" style="color:${scoreColor(avgScore)}">${avgScore.toFixed(1)}</span></div>
      <div class="kpi-card"><span class="kpi-label">Lawrence 合資格</span><span class="kpi-value mono pos">${validStocks.filter((s) => s.lawrence?.eligible).length} 檔</span></div>
      <div class="kpi-card"><span class="kpi-label">已觸及目標買價</span><span class="kpi-value mono ${hitCount > 0 ? "pos" : ""}">${hitCount} 檔</span></div>
    </div>

    <div class="watchlist-grid">
      ${list
        .map((item) => {
          const s = item.stock;
          if (!s) return "";
          const hit = item.target_price && s.price <= item.target_price;
          return `
            <div class="watch-card ${hit ? "hit-target" : ""}">
              <div class="watch-top">
                <div class="stock-cell" data-open="${escapeHtml(s.ticker)}">
                  <span class="ticker-pill mono">${escapeHtml(s.ticker)}</span>
                  <div class="stock-meta"><span class="stock-name-main">${escapeHtml(s.zh_name || s.name)}</span><span class="stock-name-sub">${escapeHtml(sectorLabel(s.gics_sector))}</span></div>
                </div>
                <div style="text-align:right">
                  <div class="mono" style="font-size:18px;font-weight:800">${fmtPrice(s.price)}</div>
                  <div style="display:flex;gap:5px;justify-content:flex-end;margin-top:2px">
                    <span class="grade-badge ${gradeClass(s.score.grade)}">五力 ${s.score.total}</span>
                    <span class="val-tag ${s.lawrence.eligible ? "val-cheap" : "val-muted"}">Law ${s.lawrence.total_score}</span>
                  </div>
                </div>
              </div>
              ${hit ? `<div style="font-size:12px;font-weight:700;color:var(--green);background:var(--green-soft);padding:6px 10px;border-radius:8px">✓ 已達目標買進價（現價 ${fmtPrice(s.price)} ≤ ${fmtPrice(item.target_price)}）</div>` : ""}
              <div class="watch-edit-row">
                <input type="number" step="0.5" placeholder="目標買價 ($)" data-tp="${escapeHtml(s.ticker)}" value="${item.target_price ?? ""}" />
                <input type="text" placeholder="投資筆記..." data-note="${escapeHtml(s.ticker)}" value="${escapeHtml(item.note || "")}" />
                <div style="display:flex;gap:6px">
                  <button class="btn btn-outline btn-sm" data-save-watch="${escapeHtml(s.ticker)}">儲存</button>
                  <button class="btn btn-danger-ghost btn-sm" data-del-watch="${escapeHtml(s.ticker)}">✕</button>
                </div>
              </div>
            </div>
          `;
        })
        .join("")}
    </div>
  `;

  document.getElementById("watch-add-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const sym = (document.getElementById("watch-add-input")?.value || "").trim().toUpperCase().replace(/^\$/, "");
    if (!sym) return;
    try {
      await api.addWatchlist(sym, null, "");
      toast(`已加入自選股：${sym}`, "success");
      await loadWatchlistState();
      renderWatchlistView();
    } catch (err) {
      toast(err.message, "error");
    }
  });
  document.getElementById("compare-watchlist-btn")?.addEventListener("click", () => {
    state.compareTickers = list.slice(0, 4).map((x) => x.ticker);
    updateNavBadges();
    switchView("compare");
  });
  main.querySelectorAll("[data-open]").forEach((el) => el.addEventListener("click", () => openStockDetail(el.dataset.open, false)));
  main.querySelectorAll("[data-save-watch]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const sym = btn.dataset.saveWatch;
      const tpRaw = main.querySelector(`[data-tp="${sym}"]`)?.value;
      const note = main.querySelector(`[data-note="${sym}"]`)?.value || "";
      await api.updateWatchlist(sym, { target_price: tpRaw !== "" ? Number(tpRaw) : null, note });
      toast(`已更新 ${sym} 目標價與筆記`, "success");
      await loadWatchlistState();
      renderWatchlistView();
    });
  });
  main.querySelectorAll("[data-del-watch]").forEach((btn) => btn.addEventListener("click", () => toggleWatchlist(btn.dataset.delWatch)));
}

/* =========================================================
   GLOBAL HEADER, MODALS & PWA
   ========================================================= */
let deferredInstallPrompt = null;

function initPWA() {
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
  const installBtn = document.getElementById("install-pwa-btn");
  const modal = document.getElementById("pwa-modal");
  const nativeBtn = document.getElementById("pwa-native-install-btn");

  const isStandalone = window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone === true;
  if ((isStandalone || localStorage.getItem("alphalens-pwa-installed") === "1") && installBtn) {
    installBtn.hidden = true;
  }

  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    deferredInstallPrompt = e;
    if (installBtn && !isStandalone) installBtn.hidden = false;
    if (nativeBtn) nativeBtn.hidden = false;
  });

  window.addEventListener("appinstalled", () => {
    deferredInstallPrompt = null;
    localStorage.setItem("alphalens-pwa-installed", "1");
    if (installBtn) installBtn.hidden = true;
    if (modal) modal.hidden = true;
    toast("AlphaLens 已安裝為獨立 App！", "success");
  });

  installBtn?.addEventListener("click", async () => {
    if (deferredInstallPrompt) {
      deferredInstallPrompt.prompt();
      await deferredInstallPrompt.userChoice;
      deferredInstallPrompt = null;
    } else if (modal) {
      modal.hidden = false;
    }
  });
  nativeBtn?.addEventListener("click", async () => {
    if (!deferredInstallPrompt) return;
    deferredInstallPrompt.prompt();
    await deferredInstallPrompt.userChoice;
    deferredInstallPrompt = null;
    if (modal) modal.hidden = true;
  });
  document.getElementById("pwa-modal-close")?.addEventListener("click", () => { if (modal) modal.hidden = true; });
  document.getElementById("pwa-modal-ok")?.addEventListener("click", () => { if (modal) modal.hidden = true; });
  modal?.addEventListener("click", (e) => { if (e.target === modal) modal.hidden = true; });
}

function initGlobalEvents() {
  document.getElementById("brand-home")?.addEventListener("click", () => switchView("screener"));
  document.querySelectorAll(".nav-tab").forEach((btn) => btn.addEventListener("click", () => switchView(btn.dataset.view)));

  document.getElementById("global-ticker-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    const inp = document.getElementById("global-ticker-input");
    const sym = (inp?.value || "").trim().toUpperCase().replace(/^\$/, "");
    if (!sym) return;
    inp.value = "";
    openStockDetail(sym, true);
  });

  document.getElementById("sync-yahoo-btn")?.addEventListener("click", async () => {
    if (state.syncing) return;
    state.syncing = true;
    const btn = document.getElementById("sync-yahoo-btn");
    const dot = document.getElementById("sync-dot");
    const lbl = document.getElementById("sync-btn-label");
    btn.disabled = true;
    dot.classList.add("syncing");
    lbl.textContent = "同步 SEC + 市場中...";
    toast("開始同步全池 SEC EDGAR 官方財報與 Yahoo 市場數據／分析員共識...", "info");
    try {
      const res = await api.refreshUniverse(null, false);
      toast(`同步完成：成功 ${res.refreshed_count} 檔，失敗 ${res.failed_count} 檔`, "success");
      await checkBackendConnection();
      await switchView(state.view);
    } catch (err) {
      toast(`同步失敗：${err.message}`, "error");
    } finally {
      state.syncing = false;
      btn.disabled = false;
      dot.classList.remove("syncing");
      lbl.textContent = "同步 SEC + 市場";
    }
  });

  document.getElementById("theme-toggle-btn")?.addEventListener("click", () => {
    const html = document.documentElement;
    const next = html.getAttribute("data-theme") === "dark" ? "light" : "dark";
    html.setAttribute("data-theme", next);
    localStorage.setItem("alphalens-theme", next);
  });
  const savedTheme = localStorage.getItem("alphalens-theme");
  if (savedTheme === "light" || savedTheme === "dark") document.documentElement.setAttribute("data-theme", savedTheme);

  document.getElementById("inspector-modal-close")?.addEventListener("click", closeInspectorModal);
  document.getElementById("inspector-modal-ok")?.addEventListener("click", closeInspectorModal);
  document.getElementById("inspector-modal")?.addEventListener("click", (e) => {
    if (e.target.id === "inspector-modal") closeInspectorModal();
  });
}

async function boot() {
  initGlobalEvents();
  initPWA();
  try {
    const [presets, sectors] = await Promise.all([
      api.getPresets(),
      api.getSectors(),
      loadWatchlistState(),
      loadSavedFilters(),
      checkBackendConnection(),
    ]);
    state.presets = presets;
    state.sectors = sectors;
    updateNavBadges();
    await fetchScreenerAndRender();
  } catch (err) {
    document.getElementById("main-content").innerHTML = `
      <div class="card empty-state">
        <h3>無法連線至本地後端 API</h3>
        <p>${escapeHtml(err.message)}</p>
      </div>
    `;
  }
}

boot();
