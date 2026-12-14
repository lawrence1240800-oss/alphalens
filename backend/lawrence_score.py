from __future__ import annotations

from typing import Any, Dict, List, Optional

from .models import (
    LawrenceDimensionScore,
    LawrenceScoreResult,
    LawrenceScreeningRule,
    LawrenceSubScore,
    StockMetrics,
    ValuationSummary,
)

LAWRENCE_VERSION = "Lawrence-Biweekly-v1.0"

LAWRENCE_CONFIG: Dict[str, Any] = {
    "version": LAWRENCE_VERSION,
    "hard_filters": {
        "market_cap_min_usd": 5_000_000_000.0,
        "revenue_growth_1y_min": 15.0,
        "revenue_cagr_3y_min": 10.0,
        "revenue_cagr_5y_min": 5.0,
        "eps_growth_1y_min": 10.0,
        "eps_cagr_3y_min": 10.0,
        "fcf_min_usd": 0.0,
        "roic_3y_avg_min": 10.0,
        "peg_reference_max": 1.5,
    },
    "weights": {
        "growth": 25.0,
        "quality": 25.0,
        "valuation": 20.0,
        "revision_catalyst": 20.0,
        "competitive_position": 10.0,
    },
}


def _pts_linear(val: Optional[float], low: float, high: float, max_pts: float) -> Optional[float]:
    if val is None or high == low:
        return None
    ratio = (val - low) / (high - low)
    clamped = max(0.0, min(1.0, ratio))
    return round(clamped * max_pts, 2)


def _grade(pct: float) -> str:
    if pct >= 85:
        return "S"
    if pct >= 78:
        return "A+"
    if pct >= 70:
        return "A"
    if pct >= 62:
        return "B+"
    if pct >= 54:
        return "B"
    if pct >= 45:
        return "C"
    return "D"


def _eval_rule(
    key: str,
    label: str,
    threshold_str: str,
    val: Optional[float],
    fmt: str,
    passed_cond: bool,
    fail_reason: str,
    missing_note: Optional[str] = None,
    hard_filter: bool = True,
) -> LawrenceScreeningRule:
    if val is None:
        return LawrenceScreeningRule(
            key=key,
            label=label,
            threshold=threshold_str,
            actual_value=None,
            formatted_value=missing_note or "資料不足",
            status="insufficient",
            reason=missing_note or "缺少必要財報數據，無法完成此項檢核",
            hard_filter=hard_filter,
        )
    if passed_cond:
        return LawrenceScreeningRule(
            key=key,
            label=label,
            threshold=threshold_str,
            actual_value=val,
            formatted_value=fmt,
            status="passed",
            reason="符合標準",
            hard_filter=hard_filter,
        )
    return LawrenceScreeningRule(
        key=key,
        label=label,
        threshold=threshold_str,
        actual_value=val,
        formatted_value=fmt,
        status="failed",
        reason=fail_reason,
        hard_filter=hard_filter,
    )


def compute_lawrence_score(
    stock: StockMetrics,
    valuation: ValuationSummary,
    sector_medians: Optional[Dict[str, Optional[float]]] = None,
    research_note: Optional[Dict[str, Any]] = None,
    revision_window: str = "30d",
) -> LawrenceScoreResult:
    rg = stock.revenue_growth_detail
    eg = stock.eps_growth_detail
    cf = stock.cash_flow_detail
    rc = stock.roic_detail
    pg = stock.peg_detail
    ar = stock.analyst_revisions

    # Preloaded FY2024 seed template or stale/unverified seed market cap MUST NOT pass hard screening!
    mc_det = stock.market_cap_detail
    mc_is_seed = bool(stock.is_seed_template or (mc_det and mc_det.method == "seed_template"))
    mc_is_stale = bool(mc_det and mc_det.stale)
    mc_val_for_filter = None if (mc_is_seed or mc_is_stale) else stock.market_cap
    mc_missing_note = None
    if mc_is_seed:
        mc_missing_note = "預載樣板市值（不可當作當期核實市值，請先同步）"
    elif mc_is_stale:
        mc_missing_note = f"僅有過期舊值 (${stock.market_cap/1e9:.2f}B，待覆核，不可直接通過初篩)" if stock.market_cap else "資料不足"
    elif mc_det and mc_det.failure_reason and stock.market_cap is None:
        mc_missing_note = mc_det.failure_reason

    rev_1y = rg.annual_1y if rg else None
    rev_3y = rg.cagr_3y if rg else None
    rev_5y = rg.cagr_5y if rg else None
    fwd_rev = rg.forward_growth if (rg and rg.forward_growth is not None) else (ar.forward_revenue_growth if (ar and not ar.stale) else None)

    eps_1y = eg.annual_1y if eg else None
    eps_3y = eg.cagr_3y if eg else None
    fwd_eps = eg.forward_growth if (eg and eg.forward_growth is not None) else (ar.forward_eps_growth if (ar and not ar.stale) else None)

    fcf_ann = cf.annual_fcf if cf else (None if stock.is_seed_template else stock.free_cash_flow)
    roic_3y = rc.avg_3y if rc else (stock.quality.roic_3y_avg if stock.quality else None)

    peg_val = (
        pg.forward_peg if (pg and pg.forward_peg is not None)
        else (pg.historical_peg if (pg and pg.historical_peg is not None) else (pg.vendor_peg if pg else None))
    )

    # ==============================================================
    # STAGE 1: Hard Initial Screening (8 Mandatory Rules, strict '>' comparisons preserved!)
    # ==============================================================
    mc_label_suffix = "（推算）" if (mc_det and mc_det.method == "derived") else ""
    rules: List[LawrenceScreeningRule] = [
        _eval_rule(
            "market_cap", "總市值 (Market Cap)", "> US$5B",
            mc_val_for_filter, f"${mc_val_for_filter/1e9:.2f}B{mc_label_suffix}" if mc_val_for_filter is not None else "",
            bool(mc_val_for_filter is not None and mc_val_for_filter > 5_000_000_000.0),
            f"市值 ${mc_val_for_filter/1e9:.2f}B 未大於 US$5B 門檻" if mc_val_for_filter is not None else "",
            missing_note=mc_missing_note,
        ),
        _eval_rule(
            "revenue_1y", "年度營收增長 (1Y)", "> 15%",
            rev_1y, f"{rev_1y:+.2f}%" if rev_1y is not None else "",
            bool(rev_1y is not None and rev_1y > 15.0),
            f"1Y 營收增長 {rev_1y:+.2f}% ≤ 15%" if rev_1y is not None else "",
        ),
        _eval_rule(
            "revenue_cagr_3y", "營收 3 年 CAGR", "> 10%",
            rev_3y, f"{rev_3y:+.2f}%" if rev_3y is not None else "",
            bool(rev_3y is not None and rev_3y > 10.0),
            f"3Y 營收 CAGR {rev_3y:+.2f}% ≤ 10%" if rev_3y is not None else "",
        ),
        _eval_rule(
            "revenue_cagr_5y", "營收 5 年 CAGR", "> 5%",
            rev_5y, f"{rev_5y:+.2f}%" if rev_5y is not None else "",
            bool(rev_5y is not None and rev_5y > 5.0),
            f"5Y 營收 CAGR {rev_5y:+.2f}% ≤ 5%" if rev_5y is not None else "",
        ),
        _eval_rule(
            "eps_1y", "年度 GAAP Diluted EPS 增長 (1Y)", "> 10%",
            eps_1y, f"{eps_1y:+.2f}%" if eps_1y is not None else "",
            bool(eps_1y is not None and eps_1y > 10.0),
            f"1Y EPS 增長 {eps_1y:+.2f}% ≤ 10%" if eps_1y is not None else "",
            missing_note=eg.annual_1y_note if (eg and eg.annual_1y_note) else None,
        ),
        _eval_rule(
            "eps_cagr_3y", "GAAP Diluted EPS 3 年 CAGR", "> 10%",
            eps_3y, f"{eps_3y:+.2f}%" if eps_3y is not None else "",
            bool(eps_3y is not None and eps_3y > 10.0),
            f"3Y EPS CAGR {eps_3y:+.2f}% ≤ 10%" if eps_3y is not None else "",
            missing_note=eg.cagr_3y_note if (eg and eg.cagr_3y_note) else None,
        ),
        _eval_rule(
            "fcf_annual", "年度自由現金流 (OCF − CapEx)", "> 0",
            fcf_ann, f"${fcf_ann/1e9:.2f}B" if fcf_ann is not None else "",
            bool(fcf_ann is not None and fcf_ann > 0.0),
            f"年度 FCF ≤ 0 (${fcf_ann/1e9:.2f}B)" if fcf_ann is not None else "",
        ),
        _eval_rule(
            "roic_3y", "ROIC 3 年平均", "> 10%",
            roic_3y, f"{roic_3y:.2f}%" if roic_3y is not None else "",
            bool(roic_3y is not None and roic_3y > 10.0),
            f"3Y 平均 ROIC {roic_3y:.2f}% ≤ 10%" if roic_3y is not None else "",
        ),
    ]

    peg_ref = _eval_rule(
        "peg_ref", "PEG 估值參考（非硬性淘汰）", "< 1.5",
        peg_val, f"{peg_val:.2f}" if peg_val is not None else "",
        bool(peg_val is not None and 0 < peg_val < 1.5),
        f"PEG {peg_val:.2f} ≥ 1.5（僅作估值參考，不直接淘汰）" if peg_val is not None else "",
        hard_filter=False,
    )

    passed_c = sum(1 for r in rules if r.status == "passed")
    failed_c = sum(1 for r in rules if r.status == "failed")
    insuff_c = sum(1 for r in rules if r.status == "insufficient")
    eligible = passed_c == len(rules) and failed_c == 0 and insuff_c == 0

    pending_missing = [{"field": r.key, "label": r.label, "reason": r.reason} for r in rules if r.status == "insufficient"]
    failed_labels = [f"{r.label} ({r.formatted_value})" for r in rules if r.status == "failed"]

    if eligible:
        bucket = "正式合資格"
    elif passed_c == 7 and failed_c == 0 and insuff_c == 1:
        bucket = "待補 1 項"
    elif insuff_c > 0 and failed_c == 0:
        bucket = "資料不足"
    elif passed_c >= 6 and failed_c <= 2:
        bucket = "候選觀察名單"
    else:
        bucket = "未通過初篩"

    # ==============================================================
    # STAGE 2: 100-Point Scoring Model (preserving exact weights & unrated visibility!)
    # ==============================================================
    def sub(key: str, label: str, max_p: float, val: Optional[Any], fmt: str, earned: Optional[float], rule_txt: str, note: str = "") -> LawrenceSubScore:
        missing = earned is None
        return LawrenceSubScore(
            key=key,
            label=label,
            max_points=max_p,
            earned_points=earned,
            actual_value=val,
            formatted_value="資料不足" if val is None else fmt,
            threshold_rule=rule_txt,
            note=note if note else ("資料不足，此項不計入已覆蓋權重，絕不補 0" if missing else ""),
            missing=missing,
        )

    def make_dim(key: str, label: str, max_p: float, items: List[LawrenceSubScore]) -> LawrenceDimensionScore:
        avail = round(sum(i.max_points for i in items if not i.missing), 1)
        if avail <= 0:
            return LawrenceDimensionScore(key=key, label=label, max_points=max_p, earned_points=None, available_points=0.0, unrated=True, items=items)
        earned = round(sum(i.earned_points for i in items if i.earned_points is not None), 2)
        return LawrenceDimensionScore(key=key, label=label, max_points=max_p, earned_points=earned, available_points=avail, unrated=False, items=items)

    # A. Growth (25 pts)
    growth_items = [
        sub("rev_1y", "Revenue Growth 1Y", 4.0, rev_1y, f"{rev_1y:+.2f}%" if rev_1y is not None else "", _pts_linear(rev_1y, 5.0, 30.0, 4.0), "5%→0分，30%→4分"),
        sub("rev_3y", "Revenue CAGR 3Y", 4.0, rev_3y, f"{rev_3y:+.2f}%" if rev_3y is not None else "", _pts_linear(rev_3y, 4.0, 25.0, 4.0), "4%→0分，25%→4分"),
        sub("rev_5y", "Revenue CAGR 5Y", 3.0, rev_5y, f"{rev_5y:+.2f}%" if rev_5y is not None else "", _pts_linear(rev_5y, 2.0, 22.0, 3.0), "2%→0分，22%→3分"),
        sub("eps_1y", "EPS Growth 1Y (GAAP)", 3.0, eps_1y, f"{eps_1y:+.2f}%" if eps_1y is not None else (eg.annual_1y_note or "" if eg else ""), _pts_linear(eps_1y, 0.0, 35.0, 3.0), "0%→0分，35%→3分"),
        sub("eps_3y", "EPS CAGR 3Y (GAAP)", 3.0, eps_3y, f"{eps_3y:+.2f}%" if eps_3y is not None else (eg.cagr_3y_note or "" if eg else ""), _pts_linear(eps_3y, 0.0, 28.0, 3.0), "0%→0分，28%→3分"),
        sub("fwd_rev", "Forward Revenue Growth", 4.0, fwd_rev, f"{fwd_rev:+.2f}%" if fwd_rev is not None else "", _pts_linear(fwd_rev, 3.0, 25.0, 4.0), "3%→0分，25%→4分"),
        sub("fwd_eps", "Forward EPS Growth", 4.0, fwd_eps, f"{fwd_eps:+.2f}%" if fwd_eps is not None else "", _pts_linear(fwd_eps, 3.0, 28.0, 4.0), "3%→0分，28%→4分"),
    ]
    dim_growth = make_dim("growth", "A. Growth 成長能力", 25.0, growth_items)

    # B. Quality (25 pts)
    fcf_margin = cf.fcf_margin if cf else None
    if fcf_ann is None:
        fcf_pts = None
    elif fcf_ann <= 0:
        fcf_pts = 0.0
    else:
        fcf_pts = round(2.2 + (_pts_linear(fcf_margin, 0.0, 25.0, 1.8) or 0.9), 2)

    roic_pts = _pts_linear(roic_3y, 6.0, 28.0, 6.0)
    hist = stock.historical or []
    margin_pts: Optional[float] = None
    margin_fmt = "資料不足"
    if len(hist) >= 3:
        om_curr, om_prev = hist[-1].operating_margin, hist[-3].operating_margin
        gm_curr, gm_prev = hist[-1].gross_margin, hist[-3].gross_margin
        parts = []
        if om_curr is not None and om_prev is not None:
            parts.append(_pts_linear(om_curr - om_prev, -4.0, 4.0, 3.5) or 0.0)
        if gm_curr is not None and gm_prev is not None:
            parts.append(_pts_linear(gm_curr - gm_prev, -3.0, 3.0, 2.5) or 0.0)
        if parts:
            margin_pts = round(sum(parts), 2)
            margin_fmt = f"營益率 {om_prev or 0:.1f}%→{om_curr or 0:.1f}%" if (om_curr is not None and om_prev is not None) else f"毛利率 {gm_prev or 0:.1f}%→{gm_curr or 0:.1f}%"

    fcf_trend_lbl = cf.fcf_3y_trend if cf else None
    fcf_trend_pts = {"持續成長": 4.0, "穩健為正": 3.0, "波動轉正": 2.0, "轉弱或為負": 0.5}.get(fcf_trend_lbl) if fcf_trend_lbl else None

    bs_parts: List[float] = []
    bs_weights: List[float] = []
    if stock.debt_to_equity is not None:
        bs_parts.append(_pts_linear(stock.debt_to_equity, 2.5, 0.1, 1.0) or 0.0)
        bs_weights.append(0.45)
    if stock.current_ratio is not None:
        bs_parts.append(_pts_linear(stock.current_ratio, 0.7, 2.0, 1.0) or 0.0)
        bs_weights.append(0.25)
    if stock.quality and stock.quality.f_score is not None:
        bs_parts.append(stock.quality.f_score / max(1, stock.quality.f_score_max))
        bs_weights.append(0.30)
    bs_pts = round((sum(p * w for p, w in zip(bs_parts, bs_weights)) / sum(bs_weights)) * 5.0, 2) if bs_weights else None
    bs_fmt = f"D/E {stock.debt_to_equity:.2f}x · CR {stock.current_ratio:.2f}x" if (stock.debt_to_equity is not None and stock.current_ratio is not None) else (f"D/E {stock.debt_to_equity:.2f}x" if stock.debt_to_equity is not None else "資料不足")

    quality_items = [
        sub("pos_fcf", "Positive FCF & FCF Margin", 4.0, fcf_ann, f"${fcf_ann/1e9:.2f}B ({fcf_margin or 0:.1f}%)" if fcf_ann is not None else "", fcf_pts, "FCF > 0 基礎 2.2 分 + FCF Margin 最高 1.8 分"),
        sub("roic_3y", "ROIC 3Y Average", 6.0, roic_3y, f"{roic_3y:.2f}%" if roic_3y is not None else "", roic_pts, "6%→0分，28%→6分（平均投入資本口徑）"),
        sub("margin_trend", "Margin Trend (3Y 利潤率趨勢)", 6.0, margin_pts, margin_fmt, margin_pts, "近 3 年營益率與毛利率擴張/穩定度"),
        sub("fcf_trend", "FCF Trend (3Y 現金流趨勢)", 4.0, fcf_trend_lbl, fcf_trend_lbl or "", fcf_trend_pts, "持續成長 4 分 / 穩健為正 3 分 / 波動 2 分 / 轉弱 0.5 分"),
        sub("bs_quality", "Balance Sheet Quality", 5.0, bs_pts, bs_fmt, bs_pts, "綜合 D/E 倍數、流動比率與 Piotroski F-Score"),
    ]
    dim_quality = make_dim("quality", "B. Quality 財務品質", 25.0, quality_items)

    # C. Valuation (20 pts)
    peg_pts = 0.0 if (peg_val is not None and peg_val <= 0) else _pts_linear(peg_val, 3.2, 0.8, 5.0)
    med_fpe = (sector_medians or {}).get("forward_pe")
    med_ev = (sector_medians or {}).get("ev_ebitda")
    rel_scores: List[tuple] = []
    rel_notes: List[str] = []

    if stock.forward_pe and stock.forward_pe > 0:
        if med_fpe and med_fpe > 0:
            rel_scores.append((_pts_linear(stock.forward_pe / med_fpe, 1.6, 0.7, 1.0) or 0.0, 0.30))
            rel_notes.append(f"Fwd P/E {stock.forward_pe:.1f}x vs 產業中位 {med_fpe:.1f}x")
        else:
            rel_scores.append((_pts_linear(stock.forward_pe, 42.0, 12.0, 1.0) or 0.0, 0.30))
            rel_notes.append(f"Fwd P/E {stock.forward_pe:.1f}x")
    if stock.ev_ebitda and stock.ev_ebitda > 0:
        if med_ev and med_ev > 0:
            rel_scores.append((_pts_linear(stock.ev_ebitda / med_ev, 1.6, 0.7, 1.0) or 0.0, 0.20))
            rel_notes.append(f"EV/EBITDA {stock.ev_ebitda:.1f}x vs 中位 {med_ev:.1f}x")
        else:
            rel_scores.append((_pts_linear(stock.ev_ebitda, 30.0, 8.0, 1.0) or 0.0, 0.20))
    fcf_y = cf.fcf_yield if cf else stock.fcf_yield
    if fcf_y is not None:
        rel_scores.append((_pts_linear(fcf_y, 0.5, 5.5, 1.0) or 0.0, 0.25))
        rel_notes.append(f"FCF Yield {fcf_y:.2f}%")
    if valuation.upside_pct is not None:
        rel_scores.append((_pts_linear(valuation.upside_pct, -30.0, 30.0, 1.0) or 0.0, 0.25))
        rel_notes.append(f"估值空間 {valuation.upside_pct:+.1f}%")

    rel_pts = round((sum(s * w for s, w in rel_scores) / sum(w for _, w in rel_scores)) * 15.0, 2) if rel_scores else None
    val_items = [
        sub("peg", "PEG Ratio", 5.0, peg_val, f"{peg_val:.2f}" if peg_val is not None else "", peg_pts, "≤0.8 滿分 5 分，1.5 約 3.5 分，≥3.2 為 0 分"),
        sub("rel_val", "歷史及同業相對估值 + DCF", 15.0, rel_pts, " · ".join(rel_notes[:2]) if rel_notes else "資料不足", rel_pts, "綜合 Forward P/E vs 同業中位數、EV/EBITDA、FCF Yield 與 DCF 合理價空間", note="；".join(rel_notes)),
    ]
    dim_val = make_dim("valuation", "C. Valuation 估值合理度", 20.0, val_items)

    # D. Earnings Revision & Catalyst (20 pts)
    win = revision_window if revision_window in ("30d", "60d", "90d") else "30d"
    rev_pct_val = None
    if ar and not ar.stale:
        rev_pct_val = {"30d": ar.rev_30d_pct, "60d": ar.rev_60d_pct, "90d": ar.rev_90d_pct}.get(win)

    rev_pts: Optional[float] = None
    rev_note = ar.stale_note if (ar and ar.stale) else ""
    if rev_pct_val is not None:
        base_rev_pts = _pts_linear(rev_pct_val, -5.0, 8.0, 8.0) or 0.0
        breadth_pts = 1.0
        if ar and ar.up_30d is not None and ar.down_30d is not None and (ar.up_30d + ar.down_30d) > 0:
            breadth_pts = round((ar.up_30d / (ar.up_30d + ar.down_30d)) * 2.0, 2)
            rev_note = f"近 30 日上調 {ar.up_30d} 位 / 下調 {ar.down_30d} 位（共 {ar.num_analysts or '—'} 位分析員）"
        rev_pts = round(min(10.0, base_rev_pts + breadth_pts), 2)

    cat_score = (research_note or {}).get("catalyst_score")
    cat_note = (research_note or {}).get("catalyst_note") or ""
    cat_item = sub(
        "catalysts",
        "Business Catalysts（研究員評估）",
        10.0,
        cat_score,
        f"{cat_score:.1f} / 10" if cat_score is not None else "未評",
        round(float(cat_score), 2) if cat_score is not None else None,
        "建議門檻：8–10 強催化劑、5–7 穩健擴張、0–4 缺乏催化劑",
        note=cat_note if cat_note else "未評（系統禁止虛構催化劑，請於研究面板填寫 0–10 分）",
    )
    rev_items = [
        sub(
            "eps_revision",
            f"EPS Estimate Revision ({win})",
            10.0,
            rev_pct_val,
            f"{rev_pct_val:+.2f}%" if rev_pct_val is not None else "",
            rev_pts,
            f"同財年 EPS 預測 {win} 修正幅（-5%→0分，+8%→8分）+ 分析員上調廣度（2分）",
            note=rev_note,
        ),
        cat_item,
    ]
    dim_rev = make_dim("revision_catalyst", "D. Earnings Revision & Catalyst", 20.0, rev_items)

    # E. Competitive Position (10 pts — explicitly marked unrated when not manually evaluated!)
    moat_score = (research_note or {}).get("moat_score")
    moat_note = (research_note or {}).get("moat_note") or ""
    evidence_hint = f"量化佐證參考：毛利率 {stock.gross_margin or '—'}%、3Y ROIC {roic_3y or '—'}%"
    moat_items = [
        sub(
            "competitive_moat",
            "Competitive Position / 護城河（研究員評估）",
            10.0,
            moat_score,
            f"{moat_score:.1f} / 10" if moat_score is not None else "未評",
            round(float(moat_score), 2) if moat_score is not None else None,
            "建議門檻：8–10 寬護城河/高定價權與轉換成本、5–7 細分優勢、0–4 商品化競爭",
            note=moat_note if moat_note else f"未評（系統不自行假設護城河）· {evidence_hint}",
        ),
    ]
    dim_moat = make_dim("competitive_position", "E. Competitive Position 競爭地位", 10.0, moat_items)

    dims = [dim_growth, dim_quality, dim_val, dim_rev, dim_moat]
    total_earned = round(sum(d.earned_points for d in dims if d.earned_points is not None), 1)
    max_avail = round(sum(d.available_points for d in dims), 1)
    covered_pct = round(max_avail, 1)
    missing_pct = round(max(0.0, 100.0 - max_avail), 1)
    pct_score = (total_earned / max_avail * 100.0) if max_avail > 0 else 0.0

    return LawrenceScoreResult(
        version=LAWRENCE_VERSION,
        eligible=eligible,
        passed_count=passed_c,
        total_hard_rules=len(rules),
        failed_count=failed_c,
        insufficient_count=insuff_c,
        status_bucket=bucket,
        pending_missing_fields=pending_missing,
        failed_labels=failed_labels,
        screening_rules=rules,
        peg_reference=peg_ref,
        total_score=total_earned,
        max_available_score=max_avail,
        covered_weight_pct=covered_pct,
        missing_weight_pct=missing_pct,
        grade=_grade(pct_score) if max_avail >= 40 else "N/A",
        revision_window=win,
        dimensions=dims,
        catalyst_note=cat_note,
        moat_note=moat_note,
    )
