export const SECTOR_ZH = {
  "Information Technology": "資訊科技",
  Technology: "資訊科技",
  "Communication Services": "通訊服務",
  "Consumer Discretionary": "非必需消費",
  "Consumer Cyclical": "非必需消費",
  "Consumer Staples": "必需消費",
  "Consumer Defensive": "必需消費",
  Financials: "金融",
  "Financial Services": "金融",
  "Health Care": "醫療保健",
  Healthcare: "醫療保健",
  Industrials: "工業",
  Energy: "能源",
  Materials: "原物料",
  "Basic Materials": "原物料",
  "Real Estate": "房地產",
  Utilities: "公用事業",
};

export const PILLAR_META = [
  { key: "profitability", label: "獲利能力", color: "#38bdf8" },
  { key: "growth", label: "成長動能", color: "#a78bfa" },
  { key: "valuation", label: "估值合理", color: "#10b981" },
  { key: "health", label: "財務安全", color: "#f59e0b" },
  { key: "shareholder", label: "股東回報", color: "#ec4899" },
];

export const DQ_STATUS_META = {
  verified: { label: "已核對", cls: "dq-verified" },
  recheck: { label: "需重新核對", cls: "dq-recheck" },
  discrepancy: { label: "來源差異", cls: "dq-discrepancy" },
  failed: { label: "抓取失敗", cls: "dq-failed" },
  insufficient: { label: "資料不足", cls: "dq-insufficient" },
};

export function sectorLabel(sec) {
  return SECTOR_ZH[sec] || sec || "其他";
}

export function fmtPrice(v, fallback = "資料不足") {
  if (v === null || v === undefined || Number.isNaN(v)) return fallback;
  return `$${Number(v).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function fmtLargeUSD(v, fallback = "資料不足") {
  if (v === null || v === undefined || Number.isNaN(v)) return fallback;
  const abs = Math.abs(v);
  const sign = v < 0 ? "-" : "";
  if (abs >= 1e12) return `${sign}$${(abs / 1e12).toFixed(2)}T`;
  if (abs >= 1e9) return `${sign}$${(abs / 1e9).toFixed(2)}B`;
  if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(1)}M`;
  return `${sign}$${abs.toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
}

export function fmtPct(v, signed = false, digits = 2, fallback = "資料不足") {
  if (v === null || v === undefined || Number.isNaN(v)) return fallback;
  const n = Number(v);
  const sign = signed && n > 0 ? "+" : "";
  return `${sign}${n.toFixed(digits)}%`;
}

export function fmtRatio(v, suffix = "x", digits = 2, fallback = "資料不足") {
  if (v === null || v === undefined || Number.isNaN(v)) return fallback;
  return `${Number(v).toFixed(digits)}${suffix}`;
}

export function gradeClass(grade) {
  switch (grade) {
    case "S":
      return "grade-s";
    case "A+":
      return "grade-aplus";
    case "A":
      return "grade-a";
    case "B+":
      return "grade-bplus";
    case "B":
      return "grade-b";
    case "C":
      return "grade-c";
    default:
      return "grade-d";
  }
}

export function valStatusClass(status) {
  if (status === "低估") return "val-cheap";
  if (status === "偏貴") return "val-expensive";
  if (status === "不適用" || status === "資料不足") return "val-muted";
  return "val-fair";
}

export function scoreColor(score) {
  if (score >= 80) return "#10b981";
  if (score >= 68) return "#38bdf8";
  if (score >= 55) return "#f59e0b";
  return "#f43f5e";
}

export function escapeHtml(str) {
  if (str === null || str === undefined) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function fmtTimestamp(iso) {
  if (!iso) return "—";
  try {
    const d = new Date(iso);
    if (d.getFullYear() <= 2025 && iso.startsWith("2025-01-01")) {
      return "未同步快照";
    }
    return d.toLocaleString("zh-TW", {
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return String(iso).slice(0, 16);
  }
}
