const BASE = "";

async function request(path, options = {}) {
  let res;
  try {
    res = await fetch(`${BASE}${path}`, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
  } catch {
    throw new Error("無法連線至本地後端伺服器 (127.0.0.1:8000)，請確認伺服器正在執行");
  }
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) {
    const msg = data?.detail || `API 錯誤 (${res.status})`;
    throw new Error(msg);
  }
  return data;
}

export const api = {
  health: () => request("/api/health"),
  getPresets: () => request("/api/presets"),
  getSectors: () => request("/api/sectors"),
  runScreener: (filters) =>
    request("/api/screener", { method: "POST", body: JSON.stringify(filters) }),
  getStock: (ticker, refresh = false, revisionWindow = "30d") =>
    request(
      `/api/stock/${encodeURIComponent(ticker)}?refresh=${refresh ? "true" : "false"}&revision_window=${encodeURIComponent(revisionWindow)}`
    ),
  recalculateValuation: (ticker, params) =>
    request(`/api/stock/${encodeURIComponent(ticker)}/valuation`, {
      method: "POST",
      body: JSON.stringify(params),
    }),
  refreshUniverse: (tickers = null, onlyMissing = false) =>
    request(`/api/refresh?only_missing=${onlyMissing ? "true" : "false"}`, {
      method: "POST",
      body: JSON.stringify(tickers),
    }),
  batchAddStocks: (tickersText) =>
    request("/api/batch-add", {
      method: "POST",
      body: JSON.stringify({ tickers: tickersText }),
    }),
  compareStocks: (tickers) =>
    request(`/api/compare?tickers=${encodeURIComponent(tickers.join(","))}`),
  getIndustryRankings: (revisionWindow = "30d") =>
    request(`/api/industry-rankings?revision_window=${encodeURIComponent(revisionWindow)}`),
  getDataQuality: () => request("/api/data-quality"),
  getBiweekly: () => request("/api/biweekly"),
  getFundamentalChanges: (cycleId = "") =>
    request(`/api/fundamental-changes${cycleId ? `?cycle_id=${encodeURIComponent(cycleId)}` : ""}`),
  getRedFlags: () => request("/api/red-flags"),
  getBiweeklyReport: () => request("/api/biweekly/report"),
  getStorageStatus: () => request("/api/storage/status"),
  verifyStorageRoundtrip: () => request("/api/storage/verify-roundtrip", { method: "POST" }),
  restoreFullBackup: (backup, mode = "merge") =>
    request("/api/backup/restore", {
      method: "POST",
      body: JSON.stringify({ backup, mode }),
    }),
  createBiweeklySnapshot: () => request("/api/biweekly/snapshot", { method: "POST" }),
  updateResearchNote: (ticker, payload) =>
    request(`/api/research/${encodeURIComponent(ticker)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  runAiResearch: (ticker) =>
    request(`/api/research/${encodeURIComponent(ticker)}/ai-assist`, {
      method: "POST",
    }),
  confirmAiResearch: (ticker, payload = {}) =>
    request(`/api/research/${encodeURIComponent(ticker)}/ai-confirm`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  dismissAiResearch: (ticker) =>
    request(`/api/research/${encodeURIComponent(ticker)}/ai-dismiss`, {
      method: "POST",
    }),
  getSavedFilters: () => request("/api/saved-filters"),
  saveFilter: (name, filters) =>
    request("/api/saved-filters", {
      method: "POST",
      body: JSON.stringify({ name, filters }),
    }),
  deleteSavedFilter: (id) => request(`/api/saved-filters/${id}`, { method: "DELETE" }),
  getWatchlist: () => request("/api/watchlist"),
  addWatchlist: (ticker, target_price = null, note = "") =>
    request("/api/watchlist", {
      method: "POST",
      body: JSON.stringify({ ticker, target_price, note }),
    }),
  updateWatchlist: (ticker, payload) =>
    request(`/api/watchlist/${encodeURIComponent(ticker)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  removeWatchlist: (ticker) =>
    request(`/api/watchlist/${encodeURIComponent(ticker)}`, { method: "DELETE" }),
};
