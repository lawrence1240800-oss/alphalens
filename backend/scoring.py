from __future__ import annotations

from typing import Any, List, Optional, Tuple

from .gics import is_financial_sector
from .models import (
    PillarBreakdown,
    PillarMetricDetail,
    PillarScores,
    ScoreBreakdown,
    StockMetrics,
)

ALPHALENS_SCORE_VERSION = "AlphaLens-5Pillar-v2.0"

PILLAR_WEIGHTS = {
    "profitability": 0.28,
    "growth": 0.24,
    "valuation": 0.20,
    "health": 0.16,
    "shareholder": 0.12,
}


def _clamp(val: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, val))


def _score_linear(value: Optional[float], low: float, high: float) -> Optional[float]:
    if value is None or high == low:
        return None
    ratio = (value - low) / (high - low)
    return round(_clamp(ratio * 100.0), 1)


def _grade_from_score(score: float) -> str:
    if score >= 88:
        return "S"
    if score >= 82:
        return "A+"
    if score >= 75:
        return "A"
    if score >= 68:
        return "B+"
    if score >= 60:
        return "B"
    if score >= 50:
        return "C"
    return "D"


def _eval_pillar(
    key: str,
    label: str,
    pillar_weight: float,
    metrics: List[PillarMetricDetail],
) -> PillarBreakdown:
    """Weighted average strictly over NON-MISSING metrics (never treating missing as 0!)."""
    valid = [(m.score, m.weight) for m in metrics if not m.missing and m.score is not None]
    missing_fields = [m.label for m in metrics if m.missing]
    if valid:
        w_sum = sum(w for _, w in valid)
        score = round(sum(s * w for s, w in valid) / w_sum, 1) if w_sum > 0 else 50.0
    else:
        score = 50.0
    return PillarBreakdown(
        key=key,
        label=label,
        score=score,
        weight=pillar_weight,
        weighted_contribution=round(score * pillar_weight, 2),
        metrics=metrics,
        missing_fields=missing_fields,
    )


def _m(
    key: str,
    label: str,
    value: Optional[Any],
    fmt: str,
    weight: float,
    threshold: str,
    score: Optional[float],
    deduction_if_low: Optional[str],
    source: str,
    period: Optional[str],
    updated_at: Optional[str],
) -> PillarMetricDetail:
    missing = value is None or score is None
    deduction = None
    if missing:
        deduction = "資料不足，未計入該項分母權重"
    elif score < 65.0 and deduction_if_low:
        deduction = deduction_if_low
    return PillarMetricDetail(
        key=key,
        label=label,
        value=value,
        formatted_value="資料不足" if value is None else fmt,
        weight=weight,
        threshold=threshold,
        score=score,
        deduction_reason=deduction,
        source="資料不足" if value is None else source,
        fiscal_period=period,
        updated_at=updated_at,
        missing=missing,
    )


def compute_fundamental_score(stock: StockMetrics) -> ScoreBreakdown:
    is_fin = is_financial_sector(stock.gics_sector or stock.sector)
    sec_ok = bool(stock.quality and stock.quality.sec_verified)
    fin_src = "SEC EDGAR 10-K/20-F" if sec_ok else stock.data_source
    fy_period = f"FY{stock.historical[-1].year}" if stock.historical else None
    upd = stock.updated_at

    rg = stock.revenue_growth_detail
    eg = stock.eps_growth_detail
    cf = stock.cash_flow_detail
    rc = stock.roic_detail
    pg = stock.peg_detail
    sh = stock.shareholder_detail

    # ==========================================================
    # 1. Profitability (獲利能力 — 28%)
    # ==========================================================
    roic_val = (rc.avg_3y if (rc and rc.avg_3y is not None) else (rc.latest_fy if rc else stock.roic))
    p_metrics = [
        _m(
            "roe", "股東權益報酬率 (ROE)", stock.roe,
            f"{stock.roe:.1f}%" if stock.roe is not None else "",
            0.25, "0% → 32% 線性滿分",
            _score_linear(stock.roe, 2.0, 32.0),
            f"ROE ({stock.roe:.1f}%) 低於優質門檻 20%" if stock.roe is not None else None,
            fin_src, fy_period, upd,
        ),
        _m(
            "roic", "投入資本報酬率 (ROIC 3Y/最新)", roic_val,
            f"{roic_val:.1f}%" if roic_val is not None else "",
            0.25, "4% → 24% 線性滿分",
            _score_linear(roic_val, 4.0, 24.0),
            f"ROIC ({roic_val:.1f}%) 低於高資本效率門檻 15%" if roic_val is not None else None,
            fin_src, fy_period, upd,
        ),
        _m(
            "gross_margin", "毛利率 (Gross Margin)", stock.gross_margin,
            f"{stock.gross_margin:.1f}%" if stock.gross_margin is not None else "",
            0.15, "12% → 65% 線性滿分",
            _score_linear(stock.gross_margin, 12.0, 65.0),
            f"毛利率 ({stock.gross_margin:.1f}%) 低於 45% 定價力基準" if stock.gross_margin is not None else None,
            fin_src, fy_period, upd,
        ),
        _m(
            "operating_margin", "營業利益率 (Operating Margin)", stock.operating_margin,
            f"{stock.operating_margin:.1f}%" if stock.operating_margin is not None else "",
            0.20, "4% → 34% 線性滿分",
            _score_linear(stock.operating_margin, 4.0, 34.0),
            f"營益率 ({stock.operating_margin:.1f}%) 低於 20% 基準" if stock.operating_margin is not None else None,
            fin_src, fy_period, upd,
        ),
        _m(
            "net_margin", "稅後淨利率 (Net Margin)", stock.net_margin,
            f"{stock.net_margin:.1f}%" if stock.net_margin is not None else "",
            0.15, "2% → 26% 線性滿分",
            _score_linear(stock.net_margin, 2.0, 26.0),
            f"淨利率 ({stock.net_margin:.1f}%) 偏低" if stock.net_margin is not None else None,
            fin_src, fy_period, upd,
        ),
    ]
    p_block = _eval_pillar("profitability", "獲利能力", PILLAR_WEIGHTS["profitability"], p_metrics)

    # ==========================================================
    # 2. Growth (成長動能 — 24%) — strictly Annual + CAGR + Forward
    # ==========================================================
    rev_1y = rg.annual_1y if rg else stock.revenue_growth
    rev_3y = rg.cagr_3y if rg else None
    eps_1y = eg.annual_1y if eg else stock.eps_growth
    fwd_rev_g = rg.forward_growth if rg else (stock.analyst_revisions.forward_revenue_growth if stock.analyst_revisions else None)
    fwd_eps_g = eg.forward_growth if eg else (stock.analyst_revisions.forward_eps_growth if stock.analyst_revisions else None)

    g_metrics = [
        _m(
            "rev_1y", "年度營收增長 (1Y Annual)", rev_1y,
            f"{rev_1y:+.2f}%" if rev_1y is not None else "",
            0.25, "-5% → +24% 線性滿分",
            _score_linear(rev_1y, -5.0, 24.0),
            f"年度營收增長 ({rev_1y:+.1f}%) 低於雙位數成長水準" if rev_1y is not None else None,
            fin_src, fy_period, upd,
        ),
        _m(
            "rev_3y", "營收 3 年複合成長 (3Y CAGR)", rev_3y,
            f"{rev_3y:+.2f}%" if rev_3y is not None else "",
            0.20, "0% → +20% 線性滿分",
            _score_linear(rev_3y, 0.0, 20.0),
            f"3 年營收 CAGR ({rev_3y:+.1f}%) 偏溫和" if rev_3y is not None else None,
            fin_src, fy_period, upd,
        ),
        _m(
            "eps_1y", "年度 GAAP Diluted EPS 增長", eps_1y,
            f"{eps_1y:+.2f}%" if eps_1y is not None else (eg.annual_1y_note if (eg and eg.annual_1y_note) else ""),
            0.25, "-10% → +28% 線性滿分",
            _score_linear(eps_1y, -10.0, 28.0),
            f"年度 EPS 增長 ({eps_1y:+.1f}%) 放緩" if eps_1y is not None else None,
            fin_src, fy_period, upd,
        ),
        _m(
            "fwd_rev", "分析員預估營收增長 (Forward)", fwd_rev_g,
            f"{fwd_rev_g:+.2f}%" if fwd_rev_g is not None else "",
            0.15, "0% → +22% 線性滿分",
            _score_linear(fwd_rev_g, 0.0, 22.0),
            f"預期營收增長 ({fwd_rev_g:+.1f}%) 偏溫和" if fwd_rev_g is not None else None,
            "Yahoo Finance 分析員共識", "Current FY (0y)", upd,
        ),
        _m(
            "fwd_eps", "分析員預估 EPS 增長 (Forward)", fwd_eps_g,
            f"{fwd_eps_g:+.2f}%" if fwd_eps_g is not None else "",
            0.15, "0% → +25% 線性滿分",
            _score_linear(fwd_eps_g, 0.0, 25.0),
            f"預期 EPS 增長 ({fwd_eps_g:+.1f}%) 偏低" if fwd_eps_g is not None else None,
            "Yahoo Finance 分析員共識", "Current FY (0y)", upd,
        ),
    ]
    g_block = _eval_pillar("growth", "成長動能", PILLAR_WEIGHTS["growth"], g_metrics)

    # ==========================================================
    # 3. Valuation (估值合理性 — 20%)
    # ==========================================================
    pe_s = 12.0 if (stock.pe_ratio is not None and stock.pe_ratio <= 0) else _score_linear(stock.pe_ratio, 55.0, 11.0)
    fpe_s = 12.0 if (stock.forward_pe is not None and stock.forward_pe <= 0) else _score_linear(stock.forward_pe, 46.0, 10.0)
    peg_used = pg.forward_peg if (pg and pg.forward_peg is not None) else (pg.historical_peg if (pg and pg.historical_peg is not None) else (pg.vendor_peg if pg else stock.peg_ratio))
    peg_src = "Forward PEG (分析員共識)" if (pg and pg.forward_peg is not None) else ("Historical PEG (3Y GAAP EPS)" if (pg and pg.historical_peg is not None) else "Yahoo Vendor PEG")
    peg_s = 20.0 if (peg_used is not None and peg_used <= 0) else _score_linear(peg_used, 3.5, 0.75)
    fcf_y = cf.fcf_yield if (cf and cf.fcf_yield is not None) else stock.fcf_yield
    fcf_y_s = _score_linear(fcf_y, 0.5, 6.0)

    v_metrics = [
        _m(
            "pe_ratio", "本益比 (P/E TTM)", stock.pe_ratio,
            f"{stock.pe_ratio:.1f}x" if stock.pe_ratio is not None else "",
            0.25, "11x 滿分 → 55x 零分",
            pe_s,
            f"本益比 ({stock.pe_ratio:.1f}x) 高於 28x 合理估值帶" if stock.pe_ratio is not None else None,
            "Yahoo Finance 即時報價", "TTM", upd,
        ),
        _m(
            "forward_pe", "預估本益比 (Forward P/E)", stock.forward_pe,
            f"{stock.forward_pe:.1f}x" if stock.forward_pe is not None else "",
            0.25, "10x 滿分 → 46x 零分",
            fpe_s,
            f"Forward P/E ({stock.forward_pe:.1f}x) 偏高" if stock.forward_pe is not None else None,
            "Yahoo Finance 分析員共識", "Forward 12M", upd,
        ),
        _m(
            "peg_ratio", "本益成長比 (PEG)", peg_used,
            f"{peg_used:.2f}" if peg_used is not None else "",
            0.25, "0.75 滿分 → 3.5 零分",
            peg_s,
            f"PEG ({peg_used:.2f}) 高於 1.5，成長性未能充分消化估值" if peg_used is not None else None,
            peg_src, "Forward / 3Y", upd,
        ),
        _m(
            "fcf_yield", "自由現金流殖利率 (FCF Yield)", fcf_y,
            f"{fcf_y:.2f}%" if fcf_y is not None else "",
            0.25, "0.5% → 6.0% 線性滿分",
            fcf_y_s,
            f"FCF 殖利率 ({fcf_y:.2f}%) 低於 3.5% 具吸引力水準" if fcf_y is not None else None,
            fin_src, fy_period, upd,
        ),
    ]
    v_block = _eval_pillar("valuation", "估值合理性", PILLAR_WEIGHTS["valuation"], v_metrics)

    # ==========================================================
    # 4. Financial Health (財務安全性 — 16%)
    # ==========================================================
    de_s = _score_linear(stock.debt_to_equity, 3.8 if is_fin else 2.8, 0.4 if is_fin else 0.1)
    cr_s = None if is_fin else _score_linear(stock.current_ratio, 0.6, 2.0)
    fcf_val = cf.annual_fcf if (cf and cf.annual_fcf is not None) else stock.free_cash_flow
    fcf_pos_s = None if fcf_val is None else (round(_clamp(72.0 + (fcf_y or 2.0) * 5.0, 72.0, 98.0), 1) if fcf_val > 0 else 20.0)
    f_score_val = stock.quality.f_score if (stock.quality and stock.quality.f_score is not None) else None
    f_score_max = stock.quality.f_score_max if stock.quality else 9
    f_s = round((f_score_val / max(1, f_score_max)) * 100.0, 1) if f_score_val is not None else None

    h_metrics = [
        _m(
            "debt_to_equity", "負債權益比 (D/E 倍數)", stock.debt_to_equity,
            f"{stock.debt_to_equity:.2f}x" if stock.debt_to_equity is not None else "",
            0.35, "0.1x 滿分 → 2.8x 零分 (金融業放寬)",
            de_s,
            f"負債權益比 ({stock.debt_to_equity:.2f}x) 槓桿偏高" if stock.debt_to_equity is not None else None,
            fin_src, fy_period, upd,
        ),
        _m(
            "current_ratio", "流動比率 (Current Ratio)", None if is_fin else stock.current_ratio,
            f"{stock.current_ratio:.2f}x" if (not is_fin and stock.current_ratio is not None) else "",
            0.20, "0.6x → 2.0x 線性滿分（金融業不適用）",
            cr_s,
            f"流動比率 ({stock.current_ratio:.2f}x) 低於 1.2x 緩衝區" if (not is_fin and stock.current_ratio is not None) else None,
            fin_src, fy_period, upd,
        ),
        _m(
            "fcf_positive", "年度自由現金流正負與保護", fcf_val,
            f"${fcf_val / 1e9:.2f}B" if fcf_val is not None else "",
            0.25, "FCF > 0 給 72–98 分；負值給 20 分",
            fcf_pos_s,
            "自由現金流為負，資金仰賴外部融資或消耗現金" if (fcf_val is not None and fcf_val <= 0) else None,
            fin_src, fy_period, upd,
        ),
        _m(
            "piotroski_f", "Piotroski F-Score (財務實力)", f_score_val,
            f"{f_score_val} / {f_score_max}" if f_score_val is not None else "",
            0.20, "依 9 項通過比例換算 0–100 分",
            f_s,
            f"F-Score ({f_score_val}/{f_score_max}) 反映部分財務指標轉弱" if f_score_val is not None else None,
            fin_src, fy_period, upd,
        ),
    ]
    h_block = _eval_pillar("health", "財務安全性", PILLAR_WEIGHTS["health"], h_metrics)

    # ==========================================================
    # 5. Shareholder Return (股東回報 — 12%) — Dividends + Buybacks + Dilution!
    # ==========================================================
    div_y = sh.dividend_yield if (sh and sh.dividend_yield is not None) else stock.dividend_yield
    buyback_y = sh.net_buyback_yield if sh else None
    tot_sh_y = sh.total_shareholder_yield if sh else None
    dil_1y = sh.share_dilution_1y if sh else None
    payout = sh.payout_ratio if (sh and sh.payout_ratio is not None) else stock.payout_ratio

    # Total Shareholder Yield (Div + Net Buyback) scored fairly: 0% -> 25, 4.5%+ -> 100
    tshy_s = _score_linear(tot_sh_y, -1.0, 4.5)
    # Dilution check: shrinking shares (-3% -> 100), flat (0% -> 75), diluting (+4% -> 15)
    dil_s = _score_linear(dil_1y, 5.0, -3.0)
    # Payout sustainability: 0–65% healthy (75–95), >85% risky (<45)
    payout_s = None
    if payout is not None:
        if payout <= 65.0:
            payout_s = round(_clamp(92.0 - max(0.0, payout - 30.0) * 0.4, 70.0, 95.0), 1)
        else:
            payout_s = _score_linear(payout, 115.0, 55.0)
    reinvest_s = _score_linear(roic_val, 5.0, 25.0)

    s_metrics = [
        _m(
            "total_shareholder_yield", "總股東回報率 (股息 + 淨回購)", tot_sh_y,
            f"{tot_sh_y:+.2f}%" if tot_sh_y is not None else "",
            0.40, "-1% → +4.5% 線性滿分（含庫藏股回購）",
            tshy_s,
            f"總股東回報率 ({tot_sh_y:.2f}%) 偏低（股息 {div_y or 0:.2f}% + 淨回購 {buyback_y or 0:.2f}%）" if tot_sh_y is not None else None,
            fin_src, fy_period, upd,
        ),
        _m(
            "share_dilution", "股本變化 / 稀釋率 (1Y)", dil_1y,
            f"{dil_1y:+.2f}%" if dil_1y is not None else "",
            0.25, "負值（回購縮股）高分；增發稀釋扣分",
            dil_s,
            f"稀釋股數年增 {dil_1y:+.2f}%，存在股權稀釋" if (dil_1y is not None and dil_1y > 1.0) else None,
            fin_src, fy_period, upd,
        ),
        _m(
            "payout_ratio", "盈餘配息率 (Payout Ratio)", payout,
            f"{payout:.1f}%" if payout is not None else "",
            0.15, "≤ 65% 具安全空間；> 80% 扣分",
            payout_s,
            f"配息率 ({payout:.1f}%) 偏高，股息安全邊際較薄" if (payout is not None and payout > 75) else None,
            fin_src, fy_period, upd,
        ),
        _m(
            "reinvestment_roic", "保留盈餘再投資效率 (ROIC)", roic_val,
            f"{roic_val:.1f}%" if roic_val is not None else "",
            0.20, "5% → 25% 線性滿分（低股息複利股保護）",
            reinvest_s,
            f"再投資 ROIC ({roic_val:.1f}%) 偏低" if roic_val is not None else None,
            fin_src, fy_period, upd,
        ),
    ]
    s_block = _eval_pillar("shareholder", "股東回報", PILLAR_WEIGHTS["shareholder"], s_metrics)

    blocks = [p_block, g_block, v_block, h_block, s_block]
    total = round(sum(b.score * b.weight for b in blocks), 1)
    grade = _grade_from_score(total)

    formula_explanation = (
        f"總分 = 獲利 {p_block.score}×28% ({p_block.weighted_contribution}) "
        f"+ 成長 {g_block.score}×24% ({g_block.weighted_contribution}) "
        f"+ 估值 {v_block.score}×20% ({v_block.weighted_contribution}) "
        f"+ 安全 {h_block.score}×16% ({h_block.weighted_contribution}) "
        f"+ 回報 {s_block.score}×12% ({s_block.weighted_contribution}) = {total}"
    )

    strengths: List[str] = []
    risks: List[str] = []
    if (roic_val or 0) >= 18:
        strengths.append(f"高投入資本報酬率（ROIC {roic_val:.1f}%），長期複利護城河明確")
    if (stock.gross_margin or 0) >= 48:
        strengths.append(f"高毛利率（{stock.gross_margin:.1f}%），具強大定價權")
    if (rev_1y or 0) >= 15:
        strengths.append(f"年度營收高成長（1Y +{rev_1y:.2f}%），核心業務動能強勁")
    if (tot_sh_y or 0) >= 2.0:
        strengths.append(f"重視股東回報（總股東回報率 {tot_sh_y:.2f}%，含股息與淨回購）")
    if stock.quality and stock.quality.f_score is not None and stock.quality.f_score >= 7:
        strengths.append(f"Piotroski F-Score 達 {stock.quality.f_score}/{stock.quality.f_score_max}，財務體質強健")

    if (stock.pe_ratio is not None) and stock.pe_ratio > 35:
        risks.append(f"本益比偏高（P/E {stock.pe_ratio:.1f}x），須留意成長放緩之估值壓縮風險")
    if (peg_used is not None) and peg_used > 2.2:
        risks.append(f"PEG 偏高（{peg_used:.2f}），目前股價已提前反映未來成長")
    if (rev_1y is not None) and rev_1y < 3:
        risks.append(f"年度營收成長偏緩（1Y {rev_1y:+.1f}%），缺乏短期業績爆發力")
    if (fcf_val is not None) and fcf_val <= 0:
        risks.append("年度自由現金流為負，須關注資本開支回收週期與融資需求")
    if (stock.debt_to_equity is not None) and stock.debt_to_equity > 1.8 and not is_fin:
        risks.append(f"財務槓桿偏高（D/E {stock.debt_to_equity:.2f}x），對利率環境較敏感")
    if (dil_1y is not None) and dil_1y > 2.0:
        risks.append(f"過去一年稀釋股數增加 {dil_1y:+.1f}%，存在股權稀釋壓力")

    if not strengths:
        strengths.append("主要基本面指標維持產業中位數水準")
    if not risks:
        risks.append("目前未偵測到重大財務紅旗，仍須持續追蹤季報與分析員預測修正")

    if total >= 80:
        summary = "基本面極具競爭力，資本效率與財務品質優異，適合納入核心研究名單。"
    elif total >= 68:
        summary = "整體基本面良好，兼具獲利品質或成長動能，建議配合估值安全邊際評估。"
    elif total >= 55:
        summary = "基本面表現中等，部分維度存在權衡（如估值偏高或成長趨緩），請點開各評分明細檢視扣分項。"
    else:
        summary = "基本面分數偏弱，獲利、成長或估值存在明顯風險，建議審慎檢視財報明細。"

    return ScoreBreakdown(
        version=ALPHALENS_SCORE_VERSION,
        total=total,
        grade=grade,
        pillars=PillarScores(
            profitability=p_block.score,
            growth=g_block.score,
            valuation=v_block.score,
            health=h_block.score,
            shareholder=s_block.score,
        ),
        pillar_details=blocks,
        strengths=strengths[:4],
        risks=risks[:4],
        summary=summary,
        formula_explanation=formula_explanation,
    )
