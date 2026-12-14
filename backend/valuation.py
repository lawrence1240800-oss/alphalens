from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from .gics import is_financial_sector, normalize_gics_sector
from .models import DCFRequest, DCFScenario, StockMetrics, ValuationSummary

SECTOR_TARGET_PE: Dict[str, float] = {
    "Information Technology": 27.0,
    "Communication Services": 23.0,
    "Consumer Discretionary": 22.0,
    "Consumer Staples": 21.0,
    "Health Care": 20.0,
    "Financials": 14.0,
    "Industrials": 19.0,
    "Energy": 12.0,
    "Utilities": 17.0,
    "Real Estate": 18.0,
    "Materials": 15.0,
}


def default_dcf_assumptions(stock: StockMetrics) -> DCFRequest:
    # Conservative starting growth blending 3Y CAGR, 1Y Annual, and Forward Revenue growth
    rg = stock.revenue_growth_detail
    candidates = [x for x in [
        rg.annual_1y if rg else stock.revenue_growth,
        rg.cagr_3y if rg else None,
        rg.forward_growth if rg else None,
    ] if x is not None]
    raw_g = (sum(candidates) / len(candidates)) if candidates else 8.0
    fcf_g = max(2.0, min(22.0, round(raw_g * 0.85, 1)))

    beta = stock.beta if (stock.beta is not None and 0.4 <= stock.beta <= 2.4) else 1.05
    # Cost of Equity = Rf(4.2%) + Beta * ERP(4.5%); WACC slightly lower for debt tax shield
    ke = 4.2 + beta * 4.5
    wacc = round(max(7.2, min(12.5, ke * 0.96)), 1)

    gics = normalize_gics_sector(stock.gics_sector or stock.sector)
    target_pe = SECTOR_TARGET_PE.get(gics, 20.0)
    if (stock.roic or 0) >= 20 and (raw_g >= 10):
        target_pe += 3.0

    tg = 3.0 if (stock.roic or 0) < 20 else 3.2

    return DCFRequest(
        model_type="FCFF",
        fcf_growth_rate=fcf_g,
        terminal_growth_rate=tg,
        discount_rate=wacc,
        projection_years=5,
        target_pe=round(target_pe, 1),
    )


def _run_dcf_single(
    model_type: str,
    start_cf: float,
    growth_pct: float,
    discount_pct: float,
    terminal_pct: float,
    years: int,
    shares: float,
    excess_cash: float,
    total_debt: float,
    price: float,
    fcf_margin: Optional[float],
    name: str,
    label: str,
) -> DCFScenario:
    g0 = growth_pct / 100.0
    tg = terminal_pct / 100.0
    r = discount_pct / 100.0
    if r <= tg + 0.01:
        r = tg + 0.015

    # Linear growth fade-down when initial growth > 15% so extreme hyper-growth tapers realistically
    pv_sum = 0.0
    cf = start_cf
    for yr in range(1, years + 1):
        if g0 > 0.15 and years > 1:
            fade_target = max(tg + 0.03, g0 * 0.55)
            yr_g = g0 - ((g0 - fade_target) * (yr - 1) / max(1, years - 1))
        else:
            yr_g = g0
        cf = cf * (1.0 + yr_g)
        pv_sum += cf / ((1.0 + r) ** yr)

    tv = (cf * (1.0 + tg)) / (r - tg)
    pv_tv = tv / ((1.0 + r) ** years)
    present_val = pv_sum + pv_tv

    if model_type.upper() == "FCFE":
        # FCFE directly discounts equity cash flows at Cost of Equity -> Equity Value (no extra debt subtraction)
        ev = None
        equity_val = present_val
    else:
        # FCFF discounted at WACC -> Enterprise Value + Excess Cash - Total Debt = Equity Value
        ev = present_val
        equity_val = ev + excess_cash - total_debt

    fv = round(equity_val / shares, 2) if (shares > 0 and equity_val > 0) else None
    upside = round(((fv - price) / price) * 100.0, 1) if (fv is not None and price > 0) else None
    mos = round(((fv - price) / fv) * 100.0, 1) if (fv is not None and fv > 0 and price > 0) else None

    return DCFScenario(
        name=name,
        label=label,
        starting_cash_flow=round(start_cf, 2),
        revenue_growth_rate=round(growth_pct, 1),
        fcf_margin=fcf_margin,
        forecast_years=years,
        discount_rate=round(r * 100.0, 2),
        terminal_growth_rate=round(tg * 100.0, 2),
        terminal_value=round(tv, 2),
        enterprise_value=round(ev, 2) if ev is not None else None,
        equity_value=round(equity_val, 2),
        fair_value=fv,
        upside_pct=upside,
        margin_of_safety_pct=mos,
    )


def compute_valuation(stock: StockMetrics, params: Optional[DCFRequest] = None) -> ValuationSummary:
    if params is None:
        params = default_dcf_assumptions(stock)

    price = stock.price if (stock.price is not None and stock.price > 0) else 0.0
    gics = normalize_gics_sector(stock.gics_sector or stock.sector)
    is_fin = is_financial_sector(gics)
    is_reit = gics == "Real Estate" or "reit" in (stock.industry or "").lower()
    warnings: List[str] = []
    if is_reit:
        warnings.append("REIT／房地產標的受大額不動產折舊影響，GAAP EPS 與傳統工業 FCF 口徑偏保守，建議搭配 FFO／AFFO 人工覆核（本系統維持原有統一門檻，不自行調降標準）。")
    if stock.is_multi_class:
        warnings.append("多股類結構標的（如 Class A/B/C），每股盈利與總市值口徑已依直接發行人口徑核對，必要時請人工覆核各股類股數。")

    # Consistent diluted shares in USD/ADR units
    implied_shares = (stock.market_cap / price) if (stock.market_cap and price > 0) else None
    if stock.is_adr:
        shares = stock.shares_outstanding or implied_shares
        warnings.append(f"ADR 標的（報表幣別 {stock.financial_currency} → USD，匯率 {stock.fx_rate_to_usd}），已使用 USD ADR 流通股數統一換算每股價值。")
    else:
        shares = stock.diluted_shares or stock.shares_outstanding or implied_shares
        if shares and implied_shares and abs(shares - implied_shares) / implied_shares > 0.15:
            shares = implied_shares
            warnings.append("SEC 稀釋股數與市值隱含股數差異超過 15%（可能涉及多類別股份或拆股），已改採市值/股價一致股數避免單位錯配。")

    # Target P/E & P/E Valuation Bands
    eps = stock.eps_ttm
    if (eps is None or eps <= 0) and stock.pe_ratio and stock.pe_ratio > 0 and price > 0:
        eps = price / stock.pe_ratio

    target_pe = params.target_pe or SECTOR_TARGET_PE.get(gics, 20.0)
    pe_fair_value: Optional[float] = None
    pe_bands: Dict[str, Optional[float]] = {
        "deep_value": None,
        "cheap": None,
        "fair": None,
        "expensive": None,
        "overheated": None,
    }
    if eps and eps > 0:
        pe_fair_value = round(eps * target_pe, 2)
        pe_bands = {
            "deep_value": round(eps * target_pe * 0.65, 2),
            "cheap": round(eps * target_pe * 0.82, 2),
            "fair": round(eps * target_pe, 2),
            "expensive": round(eps * target_pe * 1.22, 2),
            "overheated": round(eps * target_pe * 1.45, 2),
        }

    # Graham Number
    graham_number: Optional[float] = None
    if eps and eps > 0 and stock.book_value_per_share and stock.book_value_per_share > 0:
        graham_number = round(math.sqrt(22.5 * eps * stock.book_value_per_share), 2)

    # Check DCF Applicability
    model_type = (params.model_type or "FCFF").upper()
    if model_type not in ("FCFF", "FCFE"):
        model_type = "FCFF"

    cf_det = stock.cash_flow_detail
    annual_fcf = cf_det.annual_fcf if (cf_det and cf_det.annual_fcf is not None) else stock.free_cash_flow
    levered_fcf = cf_det.levered_fcf if cf_det else None
    start_cf = levered_fcf if (model_type == "FCFE" and levered_fcf is not None) else annual_fcf

    if params.discount_rate <= params.terminal_growth_rate + 1.0:
        warnings.append("折現率必須嚴格大於永續增長率至少 1%，系統已自動加上安全下限防止終值發散。")

    if params.fcf_growth_rate > 15.0:
        warnings.append(f"初始高增長率（{params.fcf_growth_rate:.1f}%）將於預測期內線性遞減，避免永久高增長高估合理價。")

    applicable = True
    applicability_note: Optional[str] = None
    if is_fin:
        applicable = False
        applicability_note = "銀行與保險等金融業以資本適足率及利差為核心，債務本身屬營運原料，傳統 FCFF/FCFE DCF 不適用；建議改採本益比（P/E）、股價淨值比（P/B）與 ROE 估值。"
    elif start_cf is None:
        applicable = False
        applicability_note = "缺少標準自由現金流（OCF − CapEx）資料，暫無法執行 DCF 估值。"
    elif start_cf <= 0:
        applicable = False
        applicability_note = f"最新年度自由現金流為負（${start_cf/1e9:.2f}B，可能因高資本開支或營運虧損），不適用傳統正現金流 DCF 模型。"

    dcf_fair_value: Optional[float] = None
    scenarios: List[DCFScenario] = []
    sensitivity_matrix: Dict[str, Any] = {}

    if applicable and price > 0 and start_cf and start_cf > 0 and shares and shares > 0:
        rev_latest = stock.historical[-1].revenue if stock.historical else None
        tot_cash = stock.total_cash or 0.0
        excess_cash = max(0.0, tot_cash - (rev_latest or 0.0) * 0.02)
        tot_debt = stock.total_debt or 0.0
        fcf_margin = cf_det.fcf_margin if cf_det else None

        # For FCFE, discount rate is Cost of Equity (Ke); for FCFF, WACC
        base_r = params.discount_rate
        if model_type == "FCFE":
            beta = stock.beta if (stock.beta is not None and 0.4 <= stock.beta <= 2.4) else 1.05
            ke_est = round(max(7.5, min(14.0, 4.2 + beta * 4.5)), 1)
            base_r = max(params.discount_rate, ke_est)

        bear = _run_dcf_single(
            model_type, start_cf,
            max(-5.0, params.fcf_growth_rate - 3.5),
            min(18.0, base_r + 1.0),
            max(1.5, params.terminal_growth_rate - 0.5),
            params.projection_years, shares, excess_cash, tot_debt, price, fcf_margin,
            "Bear Case", "保守情境 (Bear)",
        )
        base = _run_dcf_single(
            model_type, start_cf,
            params.fcf_growth_rate,
            base_r,
            params.terminal_growth_rate,
            params.projection_years, shares, excess_cash, tot_debt, price, fcf_margin,
            "Base Case", "基準情境 (Base)",
        )
        bull = _run_dcf_single(
            model_type, start_cf,
            min(35.0, params.fcf_growth_rate + 3.5),
            max(6.0, base_r - 0.8),
            min(4.5, params.terminal_growth_rate + 0.5),
            params.projection_years, shares, excess_cash, tot_debt, price, fcf_margin,
            "Bull Case", "樂觀情境 (Bull)",
        )
        scenarios = [bear, base, bull]
        dcf_fair_value = base.fair_value

        # 5x5 Sensitivity Matrix (Discount Rate rows x Terminal Growth cols)
        r_steps = [round(base_r + d, 1) for d in (-1.0, -0.5, 0.0, 0.5, 1.0)]
        tg_steps = [round(max(0.5, min(5.0, params.terminal_growth_rate + d)), 1) for d in (-1.0, -0.5, 0.0, 0.5, 1.0)]
        rows_mat = []
        for rv in r_steps:
            cells = []
            for tgv in tg_steps:
                if rv <= tgv + 0.8:
                    cells.append({"discount_rate": rv, "terminal_growth": tgv, "fair_value": None, "upside_pct": None})
                else:
                    sc = _run_dcf_single(
                        model_type, start_cf, params.fcf_growth_rate, rv, tgv,
                        params.projection_years, shares, excess_cash, tot_debt, price, fcf_margin,
                        "Grid", "Grid",
                    )
                    cells.append({
                        "discount_rate": rv,
                        "terminal_growth": tgv,
                        "fair_value": sc.fair_value,
                        "upside_pct": sc.upside_pct,
                    })
            rows_mat.append({"discount_rate": rv, "cells": cells})
        sensitivity_matrix = {
            "discount_rates": r_steps,
            "terminal_growth_rates": tg_steps,
            "rows": rows_mat,
        }

    # Blended Fair Value
    estimates = []
    if dcf_fair_value and dcf_fair_value > 0:
        estimates.append((dcf_fair_value, 0.55))
    if pe_fair_value and pe_fair_value > 0:
        estimates.append((pe_fair_value, 0.45 if dcf_fair_value else 1.0))

    blended_fair_value: Optional[float] = None
    if estimates:
        w_sum = sum(w for _, w in estimates)
        blended_fair_value = round(sum(v * w for v, w in estimates) / w_sum, 2)
    elif graham_number:
        blended_fair_value = graham_number

    upside_pct: Optional[float] = None
    margin_of_safety_pct: Optional[float] = None
    status = "資料不足"
    if blended_fair_value and price > 0:
        upside_pct = round(((blended_fair_value - price) / price) * 100.0, 1)
        margin_of_safety_pct = round(((blended_fair_value - price) / blended_fair_value) * 100.0, 1)
        if upside_pct >= 12.0:
            status = "低估"
        elif upside_pct <= -12.0:
            status = "偏貴"
        else:
            status = "合理"
    elif not applicable:
        status = "不適用"

    model_label = (
        "金融業 P/E 相對估值（傳統 DCF 不適用）"
        if is_fin
        else ("FCFE 股權自由現金流折現（Ke）" if model_type == "FCFE" else "FCFF 企業自由現金流折現（WACC → EV + 現金 − 負債）")
    )

    return ValuationSummary(
        model_type=model_label,
        applicable=applicable,
        applicability_note=applicability_note,
        dcf_fair_value=dcf_fair_value,
        pe_fair_value=pe_fair_value,
        graham_number=graham_number,
        blended_fair_value=blended_fair_value,
        upside_pct=upside_pct,
        margin_of_safety_pct=margin_of_safety_pct,
        status=status,
        pe_bands=pe_bands,
        assumptions={
            "model_type": model_type,
            "fcf_growth_rate": params.fcf_growth_rate,
            "terminal_growth_rate": params.terminal_growth_rate,
            "discount_rate": params.discount_rate,
            "projection_years": float(params.projection_years),
            "target_pe": float(target_pe),
            "shares_used": round(shares, 0) if shares else None,
        },
        scenarios=scenarios,
        sensitivity_matrix=sensitivity_matrix,
        warnings=warnings,
    )
