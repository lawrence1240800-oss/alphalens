import { PILLAR_META, fmtLargeUSD, fmtPct, fmtPrice, scoreColor } from "./formatters.js?v=20261212v2";

const COMPARE_COLORS = ["#38bdf8", "#10b981", "#f59e0b", "#a78bfa", "#f43f5e"];

export function getCompareColor(index) {
  return COMPARE_COLORS[index % COMPARE_COLORS.length];
}

export function attachTooltipListeners(root) {
  const tip = document.getElementById("chart-tooltip");
  if (!tip || !root) return;

  root.querySelectorAll("[data-tip]").forEach((el) => {
    el.addEventListener("mouseenter", (e) => {
      tip.innerHTML = el.getAttribute("data-tip");
      tip.hidden = false;
      moveTip(e, tip);
    });
    el.addEventListener("mousemove", (e) => moveTip(e, tip));
    el.addEventListener("mouseleave", () => {
      tip.hidden = true;
    });
  });
}

function moveTip(e, tip) {
  const pad = 14;
  let x = e.clientX + pad;
  let y = e.clientY + pad;
  const rect = tip.getBoundingClientRect();
  if (x + rect.width > window.innerWidth - 10) x = e.clientX - rect.width - pad;
  if (y + rect.height > window.innerHeight - 10) y = e.clientY - rect.height - pad;
  tip.style.left = `${x}px`;
  tip.style.top = `${y}px`;
}

/**
 * Circular Score Gauge Ring
 */
export function renderScoreRing(score, grade, labelPrefix = "評級 ") {
  const size = 128;
  const stroke = 10;
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  const pct = Math.max(0, Math.min(100, Number(score) || 0));
  const dashOffset = c * (1 - pct / 100);
  const color = scoreColor(pct);

  return `
    <svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" style="flex-shrink:0">
      <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="var(--bg-elevated)" stroke-width="${stroke}" />
      <circle
        cx="${size / 2}" cy="${size / 2}" r="${r}"
        fill="none" stroke="${color}" stroke-width="${stroke}"
        stroke-linecap="round"
        stroke-dasharray="${c.toFixed(1)}"
        stroke-dashoffset="${dashOffset.toFixed(1)}"
        transform="rotate(-90 ${size / 2} ${size / 2})"
      />
      <text x="${size / 2}" y="${size / 2 - 4}" text-anchor="middle" fill="var(--text-primary)" font-size="26" font-weight="800" font-family="JetBrains Mono, monospace">${pct.toFixed(1)}</text>
      <text x="${size / 2}" y="${size / 2 + 18}" text-anchor="middle" fill="${color}" font-size="12.5" font-weight="800">${labelPrefix}${grade}</text>
    </svg>
  `;
}

/**
 * 5-Pillar Radar Chart (supports 1 stock or multi-stock overlay)
 * seriesList: [{ name: "AAPL", color: "#38bdf8", pillars: { profitability, growth, valuation, health, shareholder } }]
 */
export function renderRadarChart(seriesList, size = 310) {
  const cx = size / 2;
  const cy = size / 2 + 8;
  const maxR = size * 0.31;
  const axes = PILLAR_META;
  const n = axes.length;

  const angleFor = (i) => -Math.PI / 2 + (i * 2 * Math.PI) / n;
  const pointFor = (i, val) => {
    const r = (Math.max(0, Math.min(100, val)) / 100) * maxR;
    const a = angleFor(i);
    return [cx + r * Math.cos(a), cy + r * Math.sin(a)];
  };

  // Concentric pentagon grids
  const rings = [20, 40, 60, 80, 100];
  let gridSvg = "";
  rings.forEach((level) => {
    const pts = axes.map((_, i) => pointFor(i, level).map((v) => v.toFixed(1)).join(",")).join(" ");
    gridSvg += `<polygon points="${pts}" fill="none" stroke="var(--grid-line)" stroke-width="1" />`;
    if (level === 40 || level === 80) {
      gridSvg += `<text x="${cx + 4}" y="${cy - (level / 100) * maxR + 3}" fill="var(--text-muted)" font-size="9" font-family="JetBrains Mono, monospace">${level}</text>`;
    }
  });

  // Spokes & Labels
  let axesSvg = "";
  axes.forEach((ax, i) => {
    const [x2, y2] = pointFor(i, 100);
    const [lx, ly] = pointFor(i, 126);
    axesSvg += `<line x1="${cx}" y1="${cy}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="var(--grid-line)" stroke-width="1" />`;
    const anchor = Math.abs(lx - cx) < 10 ? "middle" : lx > cx ? "start" : "end";
    const yOffset = i === 0 ? -4 : 4;
    axesSvg += `<text x="${lx.toFixed(1)}" y="${(ly + yOffset).toFixed(1)}" text-anchor="${anchor}" fill="var(--text-secondary)" font-size="12" font-weight="600">${ax.label}</text>`;
  });

  // Series polygons + interactive dots
  let dataSvg = "";
  seriesList.forEach((s, idx) => {
    const color = s.color || getCompareColor(idx);
    const coords = axes.map((ax, i) => pointFor(i, s.pillars[ax.key] ?? 0));
    const pts = coords.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
    const fillOpacity = seriesList.length > 1 ? 0.14 : 0.24;

    dataSvg += `<polygon points="${pts}" fill="${color}" fill-opacity="${fillOpacity}" stroke="${color}" stroke-width="2.2" stroke-linejoin="round" />`;
    coords.forEach(([x, y], i) => {
      const val = s.pillars[axes[i].key] ?? 0;
      const tip = `<strong>${s.name}</strong><br/>${axes[i].label}：<b>${Number(val).toFixed(1)}</b> / 100`;
      dataSvg += `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4.5" fill="${color}" stroke="var(--bg-surface)" stroke-width="1.8" style="cursor:pointer" data-tip="${tip.replace(/"/g, "&quot;")}" />`;
    });
  });

  const legendHtml =
    seriesList.length > 1
      ? `<div class="chart-legend">${seriesList
          .map(
            (s, i) =>
              `<span class="legend-item"><span class="legend-swatch" style="background:${s.color || getCompareColor(i)}"></span>${s.name}</span>`
          )
          .join("")}</div>`
      : "";

  return `
    <div style="width:100%;display:flex;flex-direction:column;align-items:center;">
      <svg viewBox="0 0 ${size} ${size}" style="max-width:${size}px;width:100%;">
        ${gridSvg}
        ${axesSvg}
        ${dataSvg}
      </svg>
      ${legendHtml}
    </div>
  `;
}

/**
 * Multi-Year Financial Trend Chart
 * mode: 'rev_ni' | 'eps_fcf' | 'margins'
 */
export function renderFinancialChart(historical, mode = "rev_ni") {
  if (!historical || historical.length === 0) {
    return `<div class="empty-state" style="padding:36px">尚無歷年財報資料</div>`;
  }

  const W = 680;
  const H = 270;
  const pad = { top: 24, right: 54, bottom: 38, left: 62 };
  const plotW = W - pad.left - pad.right;
  const plotH = H - pad.top - pad.bottom;
  const n = historical.length;
  const slotW = plotW / n;

  if (mode === "margins") {
    const series = [
      { key: "gross_margin", label: "毛利率", color: "#38bdf8" },
      { key: "operating_margin", label: "營益率", color: "#10b981" },
      { key: "roe", label: "ROE", color: "#f59e0b" },
      { key: "roic", label: "ROIC", color: "#a78bfa" },
    ];
    const allVals = [];
    historical.forEach((h) => {
      series.forEach((s) => {
        if (typeof h[s.key] === "number") allVals.push(Math.min(h[s.key], 180));
      });
    });
    const minV = Math.min(0, ...(allVals.length ? allVals : [0]));
    const maxV = Math.max(20, ...(allVals.length ? allVals : [50])) * 1.12;
    const yOf = (v) => pad.top + plotH - ((v - minV) / (maxV - minV || 1)) * plotH;

    let grid = "";
    for (let i = 0; i <= 4; i++) {
      const val = minV + ((maxV - minV) * i) / 4;
      const y = yOf(val);
      grid += `<line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="var(--grid-line)" stroke-dasharray="3 3" />`;
      grid += `<text x="${pad.left - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="var(--text-muted)" font-size="11" font-family="JetBrains Mono, monospace">${val.toFixed(0)}%</text>`;
    }

    let xLabels = "";
    historical.forEach((h, i) => {
      const cx = pad.left + slotW * (i + 0.5);
      xLabels += `<text x="${cx.toFixed(1)}" y="${H - 12}" text-anchor="middle" fill="var(--text-secondary)" font-size="12" font-weight="600">${h.year}</text>`;
    });

    let lines = "";
    series.forEach((s) => {
      const pts = [];
      historical.forEach((h, i) => {
        if (typeof h[s.key] === "number") {
          const cx = pad.left + slotW * (i + 0.5);
          const capped = Math.min(h[s.key], 180);
          pts.push({ x: cx, y: yOf(capped), raw: h[s.key], year: h.year });
        }
      });
      if (pts.length >= 2) {
        const d = pts.map((p, idx) => `${idx === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
        lines += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" />`;
      }
      pts.forEach((p) => {
        const tip = `<strong>${p.year} 年</strong><br/>${s.label}：<b>${fmtPct(p.raw)}</b>`;
        lines += `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="5" fill="${s.color}" stroke="var(--bg-surface)" stroke-width="2" style="cursor:pointer" data-tip="${tip.replace(/"/g, "&quot;")}" />`;
      });
    });

    const legend = `<div class="chart-legend">${series
      .map((s) => `<span class="legend-item"><span class="legend-swatch" style="background:${s.color}"></span>${s.label} (%)</span>`)
      .join("")}</div>`;

    return `
      <div style="width:100%">
        <svg viewBox="0 0 ${W} ${H}">${grid}${lines}${xLabels}</svg>
        ${legend}
      </div>
    `;
  }

  // Bar charts: rev_ni or eps_fcf
  const isRevNi = mode === "rev_ni";
  const bar1Key = isRevNi ? "revenue" : "free_cash_flow";
  const bar1Label = isRevNi ? "總營收" : "自由現金流 (FCF)";
  const bar1Color = isRevNi ? "#38bdf8" : "#10b981";
  const bar2Key = isRevNi ? "net_income" : "eps";
  const bar2Label = isRevNi ? "淨利" : "每股盈餘 (EPS)";
  const bar2Color = isRevNi ? "#10b981" : "#f59e0b";

  if (isRevNi) {
    const vals = [];
    historical.forEach((h) => {
      if (typeof h.revenue === "number") vals.push(h.revenue);
      if (typeof h.net_income === "number") vals.push(h.net_income);
    });
    const minV = Math.min(0, ...(vals.length ? vals : [0]));
    const maxV = Math.max(1e9, ...(vals.length ? vals : [1e9])) * 1.15;
    const yOf = (v) => pad.top + plotH - ((v - minV) / (maxV - minV || 1)) * plotH;
    const zeroY = yOf(0);

    let grid = "";
    for (let i = 0; i <= 4; i++) {
      const val = minV + ((maxV - minV) * i) / 4;
      const y = yOf(val);
      grid += `<line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="var(--grid-line)" stroke-dasharray="3 3" />`;
      grid += `<text x="${pad.left - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="var(--text-muted)" font-size="11" font-family="JetBrains Mono, monospace">${fmtLargeUSD(val)}</text>`;
    }

    let bars = "";
    const barW = Math.min(34, slotW * 0.28);
    historical.forEach((h, i) => {
      const cx = pad.left + slotW * (i + 0.5);
      const rev = h.revenue ?? 0;
      const ni = h.net_income ?? 0;
      const yRev = yOf(Math.max(0, rev));
      const hRev = Math.abs(zeroY - yOf(rev));
      const yNi = ni >= 0 ? yOf(ni) : zeroY;
      const hNi = Math.abs(zeroY - yOf(ni));

      const tip = `<strong>${h.year} 年度</strong><br/>總營收：<b>${fmtLargeUSD(h.revenue)}</b><br/>淨利：<b>${fmtLargeUSD(h.net_income)}</b>`;
      bars += `<rect x="${(cx - barW - 3).toFixed(1)}" y="${yRev.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(2, hRev).toFixed(1)}" rx="4" fill="${bar1Color}" opacity="0.9" style="cursor:pointer" data-tip="${tip.replace(/"/g, "&quot;")}" />`;
      bars += `<rect x="${(cx + 3).toFixed(1)}" y="${yNi.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(2, hNi).toFixed(1)}" rx="4" fill="${ni >= 0 ? bar2Color : "#f43f5e"}" opacity="0.92" style="cursor:pointer" data-tip="${tip.replace(/"/g, "&quot;")}" />`;
      bars += `<text x="${cx.toFixed(1)}" y="${H - 12}" text-anchor="middle" fill="var(--text-secondary)" font-size="12" font-weight="600">${h.year}</text>`;
    });

    return `
      <div style="width:100%">
        <svg viewBox="0 0 ${W} ${H}">${grid}${bars}</svg>
        <div class="chart-legend">
          <span class="legend-item"><span class="legend-swatch" style="background:${bar1Color}"></span>${bar1Label}</span>
          <span class="legend-item"><span class="legend-swatch" style="background:${bar2Color}"></span>${bar2Label}</span>
        </div>
      </div>
    `;
  } else {
    // Dual-axis: FCF bars (left) + EPS line (right)
    const fcfVals = historical.map((h) => h.free_cash_flow).filter((v) => typeof v === "number");
    const epsVals = historical.map((h) => h.eps).filter((v) => typeof v === "number");
    const minF = Math.min(0, ...(fcfVals.length ? fcfVals : [0]));
    const maxF = Math.max(1e9, ...(fcfVals.length ? fcfVals : [1e9])) * 1.18;
    const minE = Math.min(0, ...(epsVals.length ? epsVals : [0]));
    const maxE = Math.max(1, ...(epsVals.length ? epsVals : [5])) * 1.18;

    const yF = (v) => pad.top + plotH - ((v - minF) / (maxF - minF || 1)) * plotH;
    const yE = (v) => pad.top + plotH - ((v - minE) / (maxE - minE || 1)) * plotH;
    const zeroF = yF(0);

    let grid = "";
    for (let i = 0; i <= 4; i++) {
      const vf = minF + ((maxF - minF) * i) / 4;
      const ve = minE + ((maxE - minE) * i) / 4;
      const y = yF(vf);
      grid += `<line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="var(--grid-line)" stroke-dasharray="3 3" />`;
      grid += `<text x="${pad.left - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="var(--text-muted)" font-size="11" font-family="JetBrains Mono, monospace">${fmtLargeUSD(vf)}</text>`;
      grid += `<text x="${W - pad.right + 8}" y="${(y + 4).toFixed(1)}" text-anchor="start" fill="#f59e0b" font-size="11" font-family="JetBrains Mono, monospace">$${ve.toFixed(1)}</text>`;
    }

    let bars = "";
    const barW = Math.min(44, slotW * 0.42);
    const epsPts = [];
    historical.forEach((h, i) => {
      const cx = pad.left + slotW * (i + 0.5);
      const fcf = h.free_cash_flow ?? 0;
      const yTop = fcf >= 0 ? yF(fcf) : zeroF;
      const bh = Math.abs(zeroF - yF(fcf));
      const tip = `<strong>${h.year} 年度</strong><br/>自由現金流：<b>${fmtLargeUSD(h.free_cash_flow)}</b><br/>每股盈餘 EPS：<b>${fmtPrice(h.eps)}</b>`;
      bars += `<rect x="${(cx - barW / 2).toFixed(1)}" y="${yTop.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(2, bh).toFixed(1)}" rx="5" fill="${fcf >= 0 ? bar1Color : "#f43f5e"}" opacity="0.72" style="cursor:pointer" data-tip="${tip.replace(/"/g, "&quot;")}" />`;
      bars += `<text x="${cx.toFixed(1)}" y="${H - 12}" text-anchor="middle" fill="var(--text-secondary)" font-size="12" font-weight="600">${h.year}</text>`;
      if (typeof h.eps === "number") {
        epsPts.push({ x: cx, y: yE(h.eps), tip });
      }
    });

    let epsLine = "";
    if (epsPts.length >= 2) {
      const d = epsPts.map((p, idx) => `${idx === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
      epsLine += `<path d="${d}" fill="none" stroke="${bar2Color}" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round" />`;
    }
    epsPts.forEach((p) => {
      epsLine += `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="5.5" fill="${bar2Color}" stroke="var(--bg-surface)" stroke-width="2" style="cursor:pointer" data-tip="${p.tip.replace(/"/g, "&quot;")}" />`;
    });

    return `
      <div style="width:100%">
        <svg viewBox="0 0 ${W} ${H}">${grid}${bars}${epsLine}</svg>
        <div class="chart-legend">
          <span class="legend-item"><span class="legend-swatch" style="background:${bar1Color}"></span>${bar1Label}（左軸）</span>
          <span class="legend-item"><span class="legend-swatch" style="background:${bar2Color}"></span>${bar2Label}（右軸）</span>
        </div>
      </div>
    `;
  }
}

/**
 * Horizontal Valuation Band Bar (P/E Bands + DCF + Current Price)
 */
export function renderValuationBandChart(stock, valuation) {
  const bands = valuation.pe_bands || {};
  const values = [
    stock.price,
    valuation.dcf_fair_value,
    valuation.blended_fair_value,
    bands.deep_value,
    bands.overheated,
  ].filter((v) => typeof v === "number" && v > 0);

  if (values.length < 2) {
    return `<div class="empty-state" style="padding:24px">此標的缺少正值 EPS 或自由現金流，暫無法繪製估值區間。</div>`;
  }

  const minVal = Math.min(...values) * 0.85;
  const maxVal = Math.max(...values) * 1.15;
  const pctOf = (v) => Math.max(2, Math.min(98, ((v - minVal) / (maxVal - minVal || 1)) * 100));

  const W = 620;
  const H = 132;
  const xStart = 24;
  const xEnd = W - 24;
  const xOf = (v) => xStart + ((pctOf(v) / 100) * (xEnd - xStart));

  const barY = 58;
  const barH = 18;

  let zoneSvg = `<rect x="${xStart}" y="${barY}" width="${xEnd - xStart}" height="${barH}" rx="9" fill="var(--bg-elevated)" />`;
  if (bands.deep_value && bands.overheated) {
    const zones = [
      { from: minVal, to: bands.cheap, color: "#10b981", label: "低估區" },
      { from: bands.cheap, to: bands.expensive, color: "#38bdf8", label: "合理區" },
      { from: bands.expensive, to: maxVal, color: "#f43f5e", label: "偏貴區" },
    ];
    zones.forEach((z) => {
      const x1 = xOf(z.from);
      const x2 = xOf(z.to);
      if (x2 > x1) {
        zoneSvg += `<rect x="${x1.toFixed(1)}" y="${barY}" width="${(x2 - x1).toFixed(1)}" height="${barH}" fill="${z.color}" opacity="0.28" />`;
        if (x2 - x1 > 46) {
          zoneSvg += `<text x="${((x1 + x2) / 2).toFixed(1)}" y="${barY + 13}" text-anchor="middle" fill="${z.color}" font-size="10" font-weight="700">${z.label}</text>`;
        }
      }
    });
  }

  let markers = "";
  if (valuation.blended_fair_value) {
    const xf = xOf(valuation.blended_fair_value);
    markers += `
      <line x1="${xf.toFixed(1)}" y1="${barY - 12}" x2="${xf.toFixed(1)}" y2="${barY + barH + 10}" stroke="#10b981" stroke-width="2.2" stroke-dasharray="3 2" />
      <text x="${xf.toFixed(1)}" y="${barY + barH + 26}" text-anchor="middle" fill="#10b981" font-size="11" font-weight="700" font-family="JetBrains Mono, monospace">合理價 ${fmtPrice(valuation.blended_fair_value)}</text>
    `;
  }

  if (valuation.dcf_fair_value) {
    const xd = xOf(valuation.dcf_fair_value);
    markers += `<circle cx="${xd.toFixed(1)}" cy="${barY + barH / 2}" r="5" fill="#a78bfa" stroke="var(--bg-surface)" stroke-width="1.8" data-tip="DCF 折現估值：<b>${fmtPrice(valuation.dcf_fair_value)}</b>" style="cursor:pointer" />`;
  }

  const xp = xOf(stock.price);
  markers += `
    <polygon points="${(xp - 6).toFixed(1)},${barY - 16} ${(xp + 6).toFixed(1)},${barY - 16} ${xp.toFixed(1)},${barY - 4}" fill="var(--text-primary)" />
    <text x="${xp.toFixed(1)}" y="${barY - 22}" text-anchor="middle" fill="var(--text-primary)" font-size="12" font-weight="800" font-family="JetBrains Mono, monospace">現價 ${fmtPrice(stock.price)}</text>
  `;

  return `
    <div style="width:100%">
      <svg viewBox="0 0 ${W} ${H}">${zoneSvg}${markers}</svg>
    </div>
  `;
}

function _buildPath(points) {
  let d = "";
  let open = false;
  points.forEach((p) => {
    if (p === null) {
      open = false;
      return;
    }
    d += `${open ? "L" : "M"}${p[0].toFixed(1)},${p[1].toFixed(1)}`;
    open = true;
  });
  return d;
}

function _fmtVol(v) {
  if (!v && v !== 0) return "—";
  if (v >= 1e9) return `${(v / 1e9).toFixed(2)}B`;
  if (v >= 1e6) return `${(v / 1e6).toFixed(2)}M`;
  if (v >= 1e3) return `${(v / 1e3).toFixed(1)}K`;
  return String(v);
}

/**
 * Interactive Candlestick + Volume + Overlays (MA20/50/200, Bollinger Bands, Support/Resistance)
 */
export function renderCandlestickChart(tech, overlays = { ma: true, bb: true, sr: true }) {
  const candles = tech?.candles || [];
  if (candles.length < 2) {
    return `<div class="empty-state" style="padding:36px">尚無足夠 K 線資料</div>`;
  }

  const W = 820;
  const H = 380;
  const pad = { top: 20, right: 68, bottom: 32, left: 16 };
  const plotW = W - pad.left - pad.right;
  const priceH = 248;
  const volTop = pad.top + priceH + 14;
  const volH = H - volTop - pad.bottom;

  // Determine vertical price domain
  const priceVals = [];
  candles.forEach((c) => {
    if (c.high) priceVals.push(c.high);
    if (c.low) priceVals.push(c.low);
    if (overlays.ma) {
      if (c.ma20) priceVals.push(c.ma20);
      if (c.ma50) priceVals.push(c.ma50);
    }
    if (overlays.bb) {
      if (c.bb_upper) priceVals.push(c.bb_upper);
      if (c.bb_lower) priceVals.push(c.bb_lower);
    }
  });
  if (overlays.sr) {
    (tech.supports || []).forEach((s) => priceVals.push(s.price));
    (tech.resistances || []).forEach((r) => priceVals.push(r.price));
  }

  const rawMin = Math.min(...priceVals);
  const rawMax = Math.max(...priceVals);
  const span = Math.max(rawMax - rawMin, rawMax * 0.02);
  const minP = rawMin - span * 0.06;
  const maxP = rawMax + span * 0.06;

  const yP = (v) => pad.top + priceH - ((v - minP) / (maxP - minP || 1)) * priceH;
  const maxVol = Math.max(1, ...candles.map((c) => c.volume || 0));
  const yV = (v) => volTop + volH - (v / maxVol) * volH;

  const n = candles.length;
  const stepX = plotW / n;
  const xOf = (i) => pad.left + stepX * (i + 0.5);
  const bodyW = Math.max(2, Math.min(11, stepX * 0.68));

  // Horizontal price grid + right-axis price ticks
  let gridSvg = "";
  for (let i = 0; i <= 5; i++) {
    const val = minP + ((maxP - minP) * i) / 5;
    const y = yP(val);
    gridSvg += `<line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="var(--grid-line)" stroke-dasharray="3 3" />`;
    gridSvg += `<text x="${W - pad.right + 6}" y="${(y + 4).toFixed(1)}" fill="var(--text-muted)" font-size="10.5" font-family="JetBrains Mono, monospace">$${val.toFixed(val >= 100 ? 0 : 1)}</text>`;
  }
  // Divider between price and volume
  gridSvg += `<line x1="${pad.left}" y1="${(volTop - 6).toFixed(1)}" x2="${W - pad.right}" y2="${(volTop - 6).toFixed(1)}" stroke="var(--border)" />`;
  gridSvg += `<text x="${W - pad.right + 6}" y="${(volTop + 8).toFixed(1)}" fill="var(--text-muted)" font-size="9.5" font-family="JetBrains Mono, monospace">VOL ${_fmtVol(maxVol)}</text>`;

  // Date X-axis ticks (5–6 evenly spaced labels)
  const tickCount = Math.min(6, n);
  for (let t = 0; t < tickCount; t++) {
    const idx = Math.min(n - 1, Math.round((t * (n - 1)) / Math.max(1, tickCount - 1)));
    const x = xOf(idx);
    const label = candles[idx].date.slice(2); // YY-MM-DD
    gridSvg += `<text x="${x.toFixed(1)}" y="${H - 10}" text-anchor="middle" fill="var(--text-muted)" font-size="10" font-family="JetBrains Mono, monospace">${label}</text>`;
  }

  // Bollinger Band shaded area + lines
  let bbSvg = "";
  if (overlays.bb) {
    const upperPts = [];
    const lowerPts = [];
    candles.forEach((c, i) => {
      if (c.bb_upper != null && c.bb_lower != null) {
        const x = xOf(i);
        upperPts.push([x, yP(c.bb_upper)]);
        lowerPts.push([x, yP(c.bb_lower)]);
      }
    });
    if (upperPts.length >= 2) {
      const poly = [...upperPts, ...lowerPts.slice().reverse()]
        .map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`)
        .join(" ");
      bbSvg += `<polygon points="${poly}" fill="#38bdf8" fill-opacity="0.08" />`;
      bbSvg += `<path d="${_buildPath(upperPts)}" fill="none" stroke="#38bdf8" stroke-opacity="0.55" stroke-width="1.2" stroke-dasharray="3 3" />`;
      bbSvg += `<path d="${_buildPath(lowerPts)}" fill="none" stroke="#38bdf8" stroke-opacity="0.55" stroke-width="1.2" stroke-dasharray="3 3" />`;
    }
  }

  // Support / Resistance horizontal levels
  let srSvg = "";
  if (overlays.sr) {
    const drawLevel = (lv, color) => {
      const y = yP(lv.price);
      if (y < pad.top || y > pad.top + priceH) return;
      srSvg += `<line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="${color}" stroke-width="1.3" stroke-dasharray="5 4" opacity="0.85" />`;
      srSvg += `<rect x="${(W - pad.right + 2).toFixed(1)}" y="${(y - 8).toFixed(1)}" width="62" height="16" rx="4" fill="${color}" opacity="0.9" />`;
      srSvg += `<text x="${(W - pad.right + 33).toFixed(1)}" y="${(y + 3.5).toFixed(1)}" text-anchor="middle" fill="#061220" font-size="9.5" font-weight="800" font-family="JetBrains Mono, monospace">$${lv.price.toFixed(lv.price >= 100 ? 0 : 1)}</text>`;
    };
    (tech.resistances || []).forEach((r) => drawLevel(r, "#f43f5e"));
    (tech.supports || []).forEach((s) => drawLevel(s, "#10b981"));
  }

  // Candles + Volume + Interactive Hover Hitboxes
  let candleSvg = "";
  let volSvg = "";
  let hitSvg = "";

  candles.forEach((c, i) => {
    const x = xOf(i);
    const isUp = c.close >= c.open;
    const color = isUp ? "#10b981" : "#f43f5e";
    const yH = yP(c.high);
    const yL = yP(c.low);
    const yO = yP(c.open);
    const yC = yP(c.close);
    const topY = Math.min(yO, yC);
    const bH = Math.max(1.5, Math.abs(yC - yO));

    candleSvg += `<line x1="${x.toFixed(1)}" y1="${yH.toFixed(1)}" x2="${x.toFixed(1)}" y2="${yL.toFixed(1)}" stroke="${color}" stroke-width="1.2" />`;
    candleSvg += `<rect x="${(x - bodyW / 2).toFixed(1)}" y="${topY.toFixed(1)}" width="${bodyW.toFixed(1)}" height="${bH.toFixed(1)}" fill="${color}" rx="0.8" />`;

    const vy = yV(c.volume || 0);
    const vh = Math.max(1, volTop + volH - vy);
    volSvg += `<rect x="${(x - bodyW / 2).toFixed(1)}" y="${vy.toFixed(1)}" width="${bodyW.toFixed(1)}" height="${vh.toFixed(1)}" fill="${color}" opacity="0.38" />`;

    const prevC = i > 0 ? candles[i - 1].close : c.open;
    const chg = prevC > 0 ? ((c.close - prevC) / prevC) * 100 : 0;
    const tip = [
      `<strong>${c.date}</strong> (${tech.interval})`,
      `開 ${fmtPrice(c.open)} · 高 ${fmtPrice(c.high)}`,
      `低 ${fmtPrice(c.low)} · 收 <b>${fmtPrice(c.close)}</b> (${chg >= 0 ? "+" : ""}${chg.toFixed(2)}%)`,
      `成交量 ${_fmtVol(c.volume)}`,
      c.ma20 != null ? `MA20 ${fmtPrice(c.ma20)}${c.ma50 != null ? ` · MA50 ${fmtPrice(c.ma50)}` : ""}` : "",
      c.rsi != null ? `RSI(14) <b>${c.rsi.toFixed(1)}</b>` : "",
    ]
      .filter(Boolean)
      .join("<br/>");

    hitSvg += `<rect x="${(x - stepX / 2).toFixed(1)}" y="${pad.top}" width="${Math.max(stepX, 2).toFixed(1)}" height="${H - pad.top - pad.bottom}" fill="transparent" style="cursor:crosshair" data-tip="${tip.replace(/"/g, "&quot;")}" />`;
  });

  // Moving average lines on top of candles
  let maSvg = "";
  if (overlays.ma) {
    const maDefs = [
      { key: "ma20", color: "#38bdf8", w: 1.6 },
      { key: "ma50", color: "#f59e0b", w: 1.7 },
      { key: "ma200", color: "#a78bfa", w: 1.8 },
    ];
    maDefs.forEach((m) => {
      const pts = candles.map((c, i) => (c[m.key] != null ? [xOf(i), yP(c[m.key])] : null));
      const d = _buildPath(pts);
      if (d) {
        maSvg += `<path d="${d}" fill="none" stroke="${m.color}" stroke-width="${m.w}" stroke-linejoin="round" />`;
      }
    });
  }

  return `
    <div style="width:100%">
      <svg viewBox="0 0 ${W} ${H}">${gridSvg}${bbSvg}${srSvg}${volSvg}${candleSvg}${maSvg}${hitSvg}</svg>
      <div class="chart-legend">
        ${overlays.ma ? `<span class="legend-item"><span class="legend-swatch" style="background:#38bdf8"></span>MA20</span><span class="legend-item"><span class="legend-swatch" style="background:#f59e0b"></span>MA50</span><span class="legend-item"><span class="legend-swatch" style="background:#a78bfa"></span>MA200</span>` : ""}
        ${overlays.bb ? `<span class="legend-item"><span class="legend-swatch" style="background:rgba(56,189,248,0.45)"></span>布林通道 (20,2σ)</span>` : ""}
        ${overlays.sr ? `<span class="legend-item"><span class="legend-swatch" style="background:#10b981"></span>支撐位</span><span class="legend-item"><span class="legend-swatch" style="background:#f43f5e"></span>壓力位</span>` : ""}
      </div>
    </div>
  `;
}

/**
 * Interactive Technical Sub-Indicator Chart: 'rsi' | 'macd' | 'kd'
 */
export function renderSubIndicatorChart(tech, mode = "rsi") {
  const candles = tech?.candles || [];
  if (candles.length < 2) {
    return `<div class="empty-state" style="padding:24px">尚無指標資料</div>`;
  }

  const W = 820;
  const H = 195;
  const pad = { top: 18, right: 64, bottom: 28, left: 16 };
  const plotW = W - pad.left - pad.right;
  const plotH = H - pad.top - pad.bottom;
  const n = candles.length;
  const stepX = plotW / n;
  const xOf = (i) => pad.left + stepX * (i + 0.5);

  let svgContent = "";
  let legendHtml = "";

  // X-axis dates
  const tickCount = Math.min(6, n);
  for (let t = 0; t < tickCount; t++) {
    const idx = Math.min(n - 1, Math.round((t * (n - 1)) / Math.max(1, tickCount - 1)));
    svgContent += `<text x="${xOf(idx).toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="var(--text-muted)" font-size="10" font-family="JetBrains Mono, monospace">${candles[idx].date.slice(2)}</text>`;
  }

  if (mode === "rsi") {
    const yOf = (v) => pad.top + plotH - (Math.max(0, Math.min(100, v)) / 100) * plotH;
    // Overbought (>70) & Oversold (<30) zones
    svgContent += `<rect x="${pad.left}" y="${yOf(100).toFixed(1)}" width="${plotW}" height="${(yOf(70) - yOf(100)).toFixed(1)}" fill="#f43f5e" fill-opacity="0.08" />`;
    svgContent += `<rect x="${pad.left}" y="${yOf(30).toFixed(1)}" width="${plotW}" height="${(yOf(0) - yOf(30)).toFixed(1)}" fill="#10b981" fill-opacity="0.08" />`;
    [70, 50, 30].forEach((lv) => {
      const y = yOf(lv);
      const col = lv === 70 ? "#f43f5e" : lv === 30 ? "#10b981" : "var(--grid-line)";
      svgContent += `<line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="${col}" stroke-dasharray="3 3" opacity="0.7" />`;
      svgContent += `<text x="${W - pad.right + 6}" y="${(y + 4).toFixed(1)}" fill="var(--text-muted)" font-size="10.5" font-family="JetBrains Mono, monospace">${lv}</text>`;
    });
    const pts = candles.map((c, i) => (c.rsi != null ? [xOf(i), yOf(c.rsi)] : null));
    svgContent += `<path d="${_buildPath(pts)}" fill="none" stroke="#a78bfa" stroke-width="2.1" stroke-linejoin="round" />`;
    candles.forEach((c, i) => {
      if (c.rsi == null) return;
      const tip = `<strong>${c.date}</strong><br/>RSI (14)：<b>${c.rsi.toFixed(1)}</b>${c.rsi >= 70 ? "（超買區）" : c.rsi <= 30 ? "（超賣區）" : ""}`;
      svgContent += `<rect x="${(xOf(i) - stepX / 2).toFixed(1)}" y="${pad.top}" width="${Math.max(stepX, 2).toFixed(1)}" height="${plotH}" fill="transparent" style="cursor:crosshair" data-tip="${tip.replace(/"/g, "&quot;")}" />`;
    });
    legendHtml = `<span class="legend-item"><span class="legend-swatch" style="background:#a78bfa"></span>RSI (14)</span><span class="legend-item"><span class="legend-swatch" style="background:#f43f5e"></span>70 超買線</span><span class="legend-item"><span class="legend-swatch" style="background:#10b981"></span>30 超賣線</span>`;
  } else if (mode === "macd") {
    const vals = [];
    candles.forEach((c) => {
      if (c.macd != null) vals.push(c.macd);
      if (c.macd_signal != null) vals.push(c.macd_signal);
      if (c.macd_hist != null) vals.push(c.macd_hist);
    });
    const maxAbs = Math.max(0.1, ...vals.map((v) => Math.abs(v))) * 1.15;
    const yOf = (v) => pad.top + plotH / 2 - (v / maxAbs) * (plotH / 2);
    const zeroY = yOf(0);

    [-maxAbs * 0.7, 0, maxAbs * 0.7].forEach((lv) => {
      const y = yOf(lv);
      svgContent += `<line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="var(--grid-line)" stroke-dasharray="${lv === 0 ? "" : "3 3"}" />`;
      svgContent += `<text x="${W - pad.right + 6}" y="${(y + 4).toFixed(1)}" fill="var(--text-muted)" font-size="10" font-family="JetBrains Mono, monospace">${lv.toFixed(1)}</text>`;
    });

    const barW = Math.max(1.8, Math.min(8, stepX * 0.62));
    candles.forEach((c, i) => {
      if (c.macd_hist == null) return;
      const x = xOf(i);
      const y = yOf(c.macd_hist);
      const top = Math.min(y, zeroY);
      const bh = Math.max(1, Math.abs(y - zeroY));
      const col = c.macd_hist >= 0 ? "#10b981" : "#f43f5e";
      svgContent += `<rect x="${(x - barW / 2).toFixed(1)}" y="${top.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" fill="${col}" opacity="0.58" />`;
    });

    const difPts = candles.map((c, i) => (c.macd != null ? [xOf(i), yOf(c.macd)] : null));
    const deaPts = candles.map((c, i) => (c.macd_signal != null ? [xOf(i), yOf(c.macd_signal)] : null));
    svgContent += `<path d="${_buildPath(difPts)}" fill="none" stroke="#38bdf8" stroke-width="1.9" />`;
    svgContent += `<path d="${_buildPath(deaPts)}" fill="none" stroke="#f59e0b" stroke-width="1.7" />`;

    candles.forEach((c, i) => {
      if (c.macd == null) return;
      const tip = `<strong>${c.date}</strong><br/>DIF (MACD)：<b>${c.macd.toFixed(2)}</b><br/>DEA (Signal)：<b>${(c.macd_signal ?? 0).toFixed(2)}</b><br/>柱狀 Hist：<b>${(c.macd_hist ?? 0).toFixed(2)}</b>`;
      svgContent += `<rect x="${(xOf(i) - stepX / 2).toFixed(1)}" y="${pad.top}" width="${Math.max(stepX, 2).toFixed(1)}" height="${plotH}" fill="transparent" style="cursor:crosshair" data-tip="${tip.replace(/"/g, "&quot;")}" />`;
    });
    legendHtml = `<span class="legend-item"><span class="legend-swatch" style="background:#38bdf8"></span>DIF (MACD)</span><span class="legend-item"><span class="legend-swatch" style="background:#f59e0b"></span>DEA (Signal)</span><span class="legend-item"><span class="legend-swatch" style="background:#10b981"></span>多頭柱 / <span style="color:#f43f5e">空頭柱</span></span>`;
  } else {
    // KD (9, 3, 3)
    const yOf = (v) => pad.top + plotH - (Math.max(0, Math.min(100, v)) / 100) * plotH;
    svgContent += `<rect x="${pad.left}" y="${yOf(100).toFixed(1)}" width="${plotW}" height="${(yOf(80) - yOf(100)).toFixed(1)}" fill="#f43f5e" fill-opacity="0.08" />`;
    svgContent += `<rect x="${pad.left}" y="${yOf(20).toFixed(1)}" width="${plotW}" height="${(yOf(0) - yOf(20)).toFixed(1)}" fill="#10b981" fill-opacity="0.08" />`;
    [80, 50, 20].forEach((lv) => {
      const y = yOf(lv);
      const col = lv === 80 ? "#f43f5e" : lv === 20 ? "#10b981" : "var(--grid-line)";
      svgContent += `<line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="${col}" stroke-dasharray="3 3" opacity="0.7" />`;
      svgContent += `<text x="${W - pad.right + 6}" y="${(y + 4).toFixed(1)}" fill="var(--text-muted)" font-size="10.5" font-family="JetBrains Mono, monospace">${lv}</text>`;
    });
    const kPts = candles.map((c, i) => (c.k != null ? [xOf(i), yOf(c.k)] : null));
    const dPts = candles.map((c, i) => (c.d != null ? [xOf(i), yOf(c.d)] : null));
    svgContent += `<path d="${_buildPath(kPts)}" fill="none" stroke="#38bdf8" stroke-width="2" />`;
    svgContent += `<path d="${_buildPath(dPts)}" fill="none" stroke="#f59e0b" stroke-width="1.8" />`;
    candles.forEach((c, i) => {
      if (c.k == null) return;
      const tip = `<strong>${c.date}</strong><br/>K 值：<b>${c.k.toFixed(1)}</b> · D 值：<b>${(c.d ?? 0).toFixed(1)}</b>`;
      svgContent += `<rect x="${(xOf(i) - stepX / 2).toFixed(1)}" y="${pad.top}" width="${Math.max(stepX, 2).toFixed(1)}" height="${plotH}" fill="transparent" style="cursor:crosshair" data-tip="${tip.replace(/"/g, "&quot;")}" />`;
    });
    legendHtml = `<span class="legend-item"><span class="legend-swatch" style="background:#38bdf8"></span>K(9) 快線</span><span class="legend-item"><span class="legend-swatch" style="background:#f59e0b"></span>D(3) 慢線</span><span class="legend-item"><span class="legend-swatch" style="background:#f43f5e"></span>80 超買 / <span style="color:#10b981">20 超賣</span></span>`;
  }

  return `
    <div style="width:100%">
      <svg viewBox="0 0 ${W} ${H}">${svgContent}</svg>
      <div class="chart-legend">${legendHtml}</div>
    </div>
  `;
}
