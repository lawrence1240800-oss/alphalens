from __future__ import annotations

import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import yfinance as yf

from .gics import normalize_gics_sector
from .models import (
    AnalystRevisionData,
    CashFlowMetrics,
    DataQualitySummary,
    EpsGrowthMetrics,
    FieldProvenance,
    HistoricalYear,
    PegMetrics,
    QuarterlyPeriod,
    RevenueGrowthMetrics,
    RoicMetrics,
    ShareholderReturnMetrics,
    StockMetrics,
)
from .sec_edgar import fallback_quality_diagnostics, fetch_sec_edgar_bundle
from .seed_data import SEED_STOCKS, ZH_NAME_MAP
from .storage import (
    get_update_logs,
    list_analyst_snapshots,
    load_all_cached_stocks,
    load_cached_stock,
    record_update_log,
    save_analyst_snapshot,
    save_stock_cache,
)

CACHE_TTL_SECONDS = 60 * 60 * 6  # 6 hours

_FX_LOCK = threading.Lock()
_FX_CACHE: Dict[str, Tuple[float, float]] = {}

IR_URL_MAP: Dict[str, str] = {
    "AAPL": "https://investor.apple.com",
    "MSFT": "https://www.microsoft.com/en-us/investor",
    "NVDA": "https://investor.nvidia.com",
    "GOOGL": "https://abc.xyz/investor",
    "AMZN": "https://ir.aboutamazon.com",
    "META": "https://investor.atmeta.com",
    "TSLA": "https://ir.tesla.com",
    "TSM": "https://investor.tsmc.com",
    "AVGO": "https://investors.broadcom.com",
    "UNH": "https://www.unitedhealthgroup.com/investors.html",
    "JPM": "https://www.jpmorganchase.com/ir",
    "COST": "https://investor.costco.com",
    "V": "https://investor.visa.com",
    "MA": "https://investor.mastercard.com",
    "LLY": "https://investor.lilly.com",
    "JNJ": "https://www.investor.jnj.com",
    "PG": "https://www.pginvestor.com",
    "KO": "https://investors.coca-colacompany.com",
    "XOM": "https://investor.exxonmobil.com",
    "BRK-B": "https://www.berkshirehathaway.com",
}


def _safe_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except (TypeError, ValueError):
        return None


def _safe_int(val: Any) -> Optional[int]:
    f = _safe_float(val)
    return int(round(f)) if f is not None else None


def _pct(val: Any) -> Optional[float]:
    f = _safe_float(val)
    if f is None:
        return None
    return round(f * 100.0, 2)


def _normalize_symbol(ticker: str) -> str:
    sym = ticker.upper().strip().lstrip("$")
    if "." in sym and len(sym.split(".")[-1]) == 1:
        sym = sym.replace(".", "-")
    return sym


def _get_fx_rate_to_usd(currency: str) -> float:
    ccy = (currency or "USD").upper().strip()
    if ccy == "USD":
        return 1.0
    now = time.time()
    with _FX_LOCK:
        cached = _FX_CACHE.get(ccy)
        if cached and (now - cached[0]) < 6 * 3600:
            return cached[1]
    rate = None
    try:
        t = yf.Ticker(f"{ccy}USD=X")
        h = t.history(period="5d")
        if h is not None and not h.empty:
            rate = _safe_float(h["Close"].iloc[-1])
    except Exception:
        rate = None
    if not rate or rate <= 0:
        try:
            t2 = yf.Ticker(f"USD{ccy}=X")
            h2 = t2.history(period="5d")
            if h2 is not None and not h2.empty:
                inv = _safe_float(h2["Close"].iloc[-1])
                if inv and inv > 0:
                    rate = 1.0 / inv
        except Exception:
            rate = None
    if rate and rate > 0:
        with _FX_LOCK:
            _FX_CACHE[ccy] = (now, rate)
        return rate
    return 1.0


def _df_lookup(df: Any, candidates: List[str], col: Any) -> Optional[float]:
    if df is None or getattr(df, "empty", True):
        return None
    idx_map = {str(k).strip().lower(): k for k in df.index}
    for name in candidates:
        key = idx_map.get(name.lower())
        if key is not None and col in df.columns:
            v = _safe_float(df.loc[key, col])
            if v is not None:
                return v
    return None


def _extract_yahoo_historical(t: yf.Ticker, fx: float = 1.0, is_adr: bool = False) -> List[HistoricalYear]:
    years_map: Dict[str, HistoricalYear] = {}
    try:
        fin = t.financials
    except Exception:
        fin = None
    try:
        cf = t.cashflow
    except Exception:
        cf = None
    try:
        bs = t.balance_sheet
    except Exception:
        bs = None

    cols: List[Any] = []
    if fin is not None and not getattr(fin, "empty", True):
        cols = list(fin.columns)
    elif cf is not None and not getattr(cf, "empty", True):
        cols = list(cf.columns)

    for col in cols[:5]:
        yr = str(col.year) if hasattr(col, "year") else str(col)[:4]
        end_dt = col.strftime("%Y-%m-%d") if hasattr(col, "strftime") else None
        rev = _df_lookup(fin, ["Total Revenue", "Operating Revenue", "Revenue"], col)
        ni = _df_lookup(fin, ["Net Income", "Net Income Common Stockholders", "Net Income Including Noncontrolling Interests"], col)
        gp = _df_lookup(fin, ["Gross Profit"], col)
        op_inc = _df_lookup(fin, ["Operating Income", "EBIT", "Total Operating Income As Reported"], col)
        eps = _df_lookup(fin, ["Diluted EPS", "Basic EPS"], col)
        shares = _df_lookup(fin, ["Diluted Average Shares", "Basic Average Shares"], col)
        if eps is None and ni is not None and shares and shares > 0:
            eps = ni / shares

        ocf = _df_lookup(cf, ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities"], col) if (cf is not None and col in cf.columns) else None
        capex_raw = _df_lookup(cf, ["Capital Expenditure", "Purchase Of PPE"], col) if (cf is not None and col in cf.columns) else None
        capex = abs(capex_raw) if capex_raw is not None else None
        fcf = (ocf - capex) if (ocf is not None and capex is not None) else (_df_lookup(cf, ["Free Cash Flow"], col) if (cf is not None and col in cf.columns) else None)
        buybacks = _df_lookup(cf, ["Repurchase Of Capital Stock"], col) if (cf is not None and col in cf.columns) else None
        div_paid = _df_lookup(cf, ["Cash Dividends Paid", "Common Stock Dividend Paid"], col) if (cf is not None and col in cf.columns) else None

        ta = _df_lookup(bs, ["Total Assets"], col) if (bs is not None and col in bs.columns) else None
        tl = _df_lookup(bs, ["Total Liabilities Net Minority Interest", "Total Liabilities"], col) if (bs is not None and col in bs.columns) else None
        eq = _df_lookup(bs, ["Stockholders Equity", "Common Stock Equity", "Total Equity Gross Minority Interest"], col) if (bs is not None and col in bs.columns) else None
        tot_debt = _df_lookup(bs, ["Total Debt"], col) if (bs is not None and col in bs.columns) else None
        cash = _df_lookup(bs, ["Cash Cash Equivalents And Short Term Investments", "Cash And Cash Equivalents"], col) if (bs is not None and col in bs.columns) else None

        gm = round((gp / rev) * 100.0, 2) if (gp is not None and rev and rev > 0) else None
        om = round((op_inc / rev) * 100.0, 2) if (op_inc is not None and rev and rev > 0) else None
        nm = round((ni / rev) * 100.0, 2) if (ni is not None and rev and rev > 0) else None
        fcf_m = round((fcf / rev) * 100.0, 2) if (fcf is not None and rev and rev > 0) else None
        roe = round((ni / eq) * 100.0, 2) if (ni is not None and eq and eq > 0) else None
        roa = round((ni / ta) * 100.0, 2) if (ni is not None and ta and ta > 0) else None
        de = round(tot_debt / eq, 4) if (tot_debt is not None and eq and eq > 0) else None

        if any(x is not None for x in (rev, ni, eps, fcf)):
            years_map[yr] = HistoricalYear(
                year=yr,
                fiscal_end_date=end_dt,
                revenue=round(rev * fx, 2) if rev is not None else None,
                gross_profit=round(gp * fx, 2) if gp is not None else None,
                operating_income=round(op_inc * fx, 2) if op_inc is not None else None,
                net_income=round(ni * fx, 2) if ni is not None else None,
                eps=round(eps * fx, 2) if (eps is not None and not is_adr) else None,
                operating_cash_flow=round(ocf * fx, 2) if ocf is not None else None,
                capex=round(capex * fx, 2) if capex is not None else None,
                free_cash_flow=round(fcf * fx, 2) if fcf is not None else None,
                total_assets=round(ta * fx, 2) if ta is not None else None,
                total_liabilities=round(tl * fx, 2) if tl is not None else None,
                stockholders_equity=round(eq * fx, 2) if eq is not None else None,
                total_debt=round(tot_debt * fx, 2) if tot_debt is not None else None,
                cash_and_equivalents=round(cash * fx, 2) if cash is not None else None,
                shares_diluted=shares,
                roe=roe,
                roa=roa,
                gross_margin=gm,
                operating_margin=om,
                net_margin=nm,
                fcf_margin=fcf_m,
                debt_to_equity=de,
                dividends_paid=round(abs(div_paid) * fx, 2) if div_paid is not None else None,
                share_buybacks=round(abs(buybacks) * fx, 2) if buybacks is not None else None,
                source="Yahoo Finance Financials",
            )
    return [years_map[y] for y in sorted(years_map.keys())]


def _extract_yahoo_quarterly(t: yf.Ticker, fx: float = 1.0, is_adr: bool = False) -> Tuple[List[QuarterlyPeriod], Optional[float], Optional[float]]:
    """Extract quarterly periods + TTM FCF & TTM Revenue from Yahoo quarterly statements."""
    periods: List[QuarterlyPeriod] = []
    try:
        qfin = t.quarterly_financials
    except Exception:
        qfin = None
    try:
        qcf = t.quarterly_cashflow
    except Exception:
        qcf = None

    if qfin is None or getattr(qfin, "empty", True):
        return periods, None, None

    cols = list(qfin.columns)[:8]
    for col in reversed(cols):
        dt = col.strftime("%Y-%m-%d") if hasattr(col, "strftime") else str(col)[:10]
        q_num = ((col.month - 1) // 3 + 1) if hasattr(col, "month") else 1
        rev = _df_lookup(qfin, ["Total Revenue", "Operating Revenue", "Revenue"], col)
        ni = _df_lookup(qfin, ["Net Income", "Net Income Common Stockholders"], col)
        gp = _df_lookup(qfin, ["Gross Profit"], col)
        op = _df_lookup(qfin, ["Operating Income", "EBIT"], col)
        eps = _df_lookup(qfin, ["Diluted EPS", "Basic EPS"], col)
        ocf = _df_lookup(qcf, ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities"], col) if (qcf is not None and col in qcf.columns) else None
        cap_raw = _df_lookup(qcf, ["Capital Expenditure", "Purchase Of PPE"], col) if (qcf is not None and col in qcf.columns) else None
        capex = abs(cap_raw) if cap_raw is not None else None
        fcf = (ocf - capex) if (ocf is not None and capex is not None) else None

        periods.append(
            QuarterlyPeriod(
                period=f"{dt[:4]}-Q{q_num}",
                end_date=dt,
                revenue=round(rev * fx, 2) if rev is not None else None,
                net_income=round(ni * fx, 2) if ni is not None else None,
                eps=round(eps * fx, 2) if (eps is not None and not is_adr) else None,
                operating_cash_flow=round(ocf * fx, 2) if ocf is not None else None,
                capex=round(capex * fx, 2) if capex is not None else None,
                free_cash_flow=round(fcf * fx, 2) if fcf is not None else None,
                gross_margin=round((gp / rev) * 100.0, 2) if (gp is not None and rev and rev > 0) else None,
                operating_margin=round((op / rev) * 100.0, 2) if (op is not None and rev and rev > 0) else None,
                net_margin=round((ni / rev) * 100.0, 2) if (ni is not None and rev and rev > 0) else None,
                source="Yahoo Finance Quarterly",
            )
        )

    last4_fcf = [p.free_cash_flow for p in periods[-4:] if p.free_cash_flow is not None]
    ttm_fcf = round(sum(last4_fcf), 2) if len(last4_fcf) == 4 else None
    last4_rev = [p.revenue for p in periods[-4:] if p.revenue is not None]
    ttm_rev = round(sum(last4_rev), 2) if len(last4_rev) == 4 else None
    return periods, ttm_fcf, ttm_rev


def _extract_analyst_revisions(t: yf.Ticker, ticker: str, fx: float = 1.0) -> Optional[AnalystRevisionData]:
    """Fetch real analyst consensus, forward revenue/EPS growth, and 7d/30d/60d/90d EPS revisions."""
    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        ee = t.earnings_estimate
    except Exception:
        ee = None
    try:
        re = t.revenue_estimate
    except Exception:
        re = None
    try:
        et = t.eps_trend
    except Exception:
        et = None
    try:
        er = t.eps_revisions
    except Exception:
        er = None

    def df_val(df: Any, row_key: str, col_key: str) -> Optional[float]:
        if df is None or getattr(df, "empty", True):
            return None
        if row_key in df.index and col_key in df.columns:
            return _safe_float(df.loc[row_key, col_key])
        return None

    # Use same fiscal year ('0y' = Current FY) consistently across trend, revisions, and estimates
    period_key = "0y"
    fy_label = "Current FY (0y)"
    curr_est = df_val(et, period_key, "current") or df_val(ee, period_key, "avg")
    d7 = df_val(et, period_key, "7daysAgo")
    d30 = df_val(et, period_key, "30daysAgo")
    d60 = df_val(et, period_key, "60daysAgo")
    d90 = df_val(et, period_key, "90daysAgo")

    def rev_pct(curr: Optional[float], prev: Optional[float]) -> Optional[float]:
        if curr is None or prev is None or prev <= 0:
            return None
        return round(((curr / prev) - 1.0) * 100.0, 2)

    num_an = _safe_int(df_val(ee, period_key, "numberOfAnalysts"))
    up7 = _safe_int(df_val(er, period_key, "upLast7days"))
    up30 = _safe_int(df_val(er, period_key, "upLast30days"))
    dn7 = _safe_int(df_val(er, period_key, "downLast7Days"))
    dn30 = _safe_int(df_val(er, period_key, "downLast30days"))

    fwd_rev = df_val(re, "0y", "avg")
    fwd_rev_g = _pct(df_val(re, "0y", "growth"))
    # Prefer Next FY (+1y) or Current FY (0y) forward growth
    fwd_eps = df_val(ee, "0y", "avg")
    fwd_eps_g = _pct(df_val(ee, "0y", "growth"))
    next_eps = df_val(ee, "+1y", "avg")
    next_eps_g = _pct(df_val(ee, "+1y", "growth"))

    if all(x is None for x in (curr_est, fwd_rev, fwd_eps, num_an)):
        return None

    # Persist real snapshot to SQLite (never synthetic!)
    save_analyst_snapshot(
        ticker=ticker,
        fiscal_year=fy_label,
        current_estimate=round(curr_est, 4) if curr_est is not None else None,
        days_7_ago=round(d7, 4) if d7 is not None else None,
        days_30_ago=round(d30, 4) if d30 is not None else None,
        days_60_ago=round(d60, 4) if d60 is not None else None,
        days_90_ago=round(d90, 4) if d90 is not None else None,
        num_analysts=num_an,
        up_30d=up30,
        down_30d=dn30,
    )
    snaps = list_analyst_snapshots(ticker)

    return AnalystRevisionData(
        fiscal_year_label=fy_label,
        current_estimate=round(curr_est, 3) if curr_est is not None else None,
        days_7_ago=round(d7, 3) if d7 is not None else None,
        days_30_ago=round(d30, 3) if d30 is not None else None,
        days_60_ago=round(d60, 3) if d60 is not None else None,
        days_90_ago=round(d90, 3) if d90 is not None else None,
        rev_7d_pct=rev_pct(curr_est, d7),
        rev_30d_pct=rev_pct(curr_est, d30),
        rev_60d_pct=rev_pct(curr_est, d60),
        rev_90d_pct=rev_pct(curr_est, d90),
        num_analysts=num_an,
        up_7d=up7,
        up_30d=up30,
        down_7d=dn7,
        down_30d=dn30,
        forward_revenue=round(fwd_rev * fx, 2) if fwd_rev is not None else None,
        forward_revenue_growth=fwd_rev_g,
        forward_eps=round(fwd_eps, 3) if fwd_eps is not None else None,
        forward_eps_growth=fwd_eps_g,
        next_fy_eps=round(next_eps, 3) if next_eps is not None else None,
        next_fy_eps_growth=next_eps_g,
        source="Yahoo Finance 分析員共識",
        retrieved_at=now_iso,
        snapshot_count=len(snaps),
        snapshots=snaps,
    )


def _build_data_quality(
    stock: StockMetrics,
    sec_url: Optional[str],
    yahoo_url: str,
    discrepancies: List[str],
) -> DataQualitySummary:
    now_iso = stock.updated_at or datetime.now(timezone.utc).isoformat()
    fy_lbl = f"FY{stock.historical[-1].year}" if stock.historical else None
    sec_ok = bool(stock.quality and stock.quality.sec_verified)
    fin_src = "SEC EDGAR 10-K/20-F" if sec_ok else ("Yahoo Finance Financials" if stock.historical else "資料不足")
    fin_url = sec_url if sec_ok else yahoo_url

    checks: List[Tuple[str, str, Any, str, Optional[str], Optional[str], str, Optional[str], str]] = [
        ("price", "最新股價", stock.price, "Yahoo Finance 即時市場報價", yahoo_url, "最新交易日", stock.trading_currency, "Market Quote", "verified" if stock.price else "failed"),
        ("market_cap", "總市值", stock.market_cap, "Yahoo Finance 即時市場報價", yahoo_url, "最新交易日", "USD", "Price × Shares Outstanding", "verified" if stock.market_cap else "insufficient"),
        ("revenue_1y", "年度營收成長 (1Y)", stock.revenue_growth_detail.annual_1y if stock.revenue_growth_detail else None, fin_src, fin_url, fy_lbl, "%", "(Current FY Rev / Prev FY Rev - 1) × 100", "verified" if (sec_ok and stock.revenue_growth_detail and stock.revenue_growth_detail.annual_1y is not None) else ("recheck" if (stock.revenue_growth_detail and stock.revenue_growth_detail.annual_1y is not None) else "insufficient")),
        ("revenue_cagr_3y", "營收 3 年 CAGR", stock.revenue_growth_detail.cagr_3y if stock.revenue_growth_detail else None, fin_src, fin_url, fy_lbl, "%", "[(FY Rev / FY-3 Rev)^(1/3) - 1] × 100", "verified" if (sec_ok and stock.revenue_growth_detail and stock.revenue_growth_detail.cagr_3y is not None) else "insufficient"),
        ("revenue_cagr_5y", "營收 5 年 CAGR", stock.revenue_growth_detail.cagr_5y if stock.revenue_growth_detail else None, fin_src, fin_url, fy_lbl, "%", "[(FY Rev / FY-5 Rev)^(1/5) - 1] × 100", "verified" if (sec_ok and stock.revenue_growth_detail and stock.revenue_growth_detail.cagr_5y is not None) else "insufficient"),
        ("eps_1y", "年度 EPS 成長 (GAAP Diluted)", stock.eps_growth_detail.annual_1y if stock.eps_growth_detail else None, fin_src, fin_url, fy_lbl, "%", "(Current FY Diluted EPS / Prev FY Diluted EPS - 1) × 100", "verified" if (sec_ok and stock.eps_growth_detail and stock.eps_growth_detail.annual_1y is not None) else "insufficient"),
        ("fcf_annual", "年度自由現金流 (FCF)", stock.cash_flow_detail.annual_fcf if stock.cash_flow_detail else None, fin_src, fin_url, fy_lbl, "USD", "Operating Cash Flow - Cash Capital Expenditure", "verified" if (sec_ok and stock.cash_flow_detail and stock.cash_flow_detail.annual_fcf is not None) else ("recheck" if (stock.cash_flow_detail and stock.cash_flow_detail.annual_fcf is not None) else "insufficient")),
        ("roic_3y", "ROIC 3 年平均", stock.roic_detail.avg_3y if stock.roic_detail else None, fin_src, fin_url, fy_lbl, "%", "Mean(NOPAT / Avg Invested Capital) over 3 FYs", "verified" if (sec_ok and stock.roic_detail and stock.roic_detail.avg_3y is not None) else "insufficient"),
        ("roa", "資產報酬率 (ROA)", stock.roa, fin_src, fin_url, fy_lbl, "%", "Net Income / Average Total Assets × 100", "verified" if (sec_ok and stock.roa is not None) else ("recheck" if stock.roa is not None else "insufficient")),
        ("debt_to_equity", "負債權益比 (D/E)", stock.debt_to_equity, fin_src, fin_url, fy_lbl, "x", "Total Interest-Bearing Debt / Shareholders' Equity", "verified" if (sec_ok and stock.debt_to_equity is not None) else ("recheck" if stock.debt_to_equity is not None else "insufficient")),
        ("forward_eps", "分析員預估 EPS (0y)", stock.analyst_revisions.forward_eps if stock.analyst_revisions else None, "Yahoo Finance 分析員共識", yahoo_url, "Current FY (0y)", stock.trading_currency, "Consensus Mean EPS", "verified" if (stock.analyst_revisions and stock.analyst_revisions.forward_eps is not None) else "insufficient"),
        ("eps_rev_30d", "30 日盈利預測修正", stock.analyst_revisions.rev_30d_pct if stock.analyst_revisions else None, "Yahoo Finance 分析員共識", yahoo_url, "Current FY (0y)", "%", "(Current Est / 30d Ago Est - 1) × 100", "verified" if (stock.analyst_revisions and stock.analyst_revisions.rev_30d_pct is not None) else "insufficient"),
    ]

    prov_list: List[FieldProvenance] = []
    missing_fields: List[str] = []
    counts = {"verified": 0, "recheck": 0, "discrepancy": 0, "failed": 0, "insufficient": 0}

    for fkey, flbl, fval, fsrc, furl, fper, funit, fform, fstat in checks:
        if fval is None and fstat != "failed":
            fstat = "insufficient"
            missing_fields.append(flbl)
        counts[fstat] = counts.get(fstat, 0) + 1
        prov_list.append(
            FieldProvenance(
                field=fkey,
                label=flbl,
                value=fval,
                source=fsrc if fval is not None else "資料不足",
                source_url=furl,
                fiscal_period=fper,
                currency=stock.trading_currency if funit == "USD" else funit,
                unit=funit,
                retrieved_at=now_iso,
                market_data_timestamp=stock.market_data_timestamp,
                formula=fform,
                status=fstat,
            )
        )

    completeness = round(((len(checks) - len(missing_fields)) / len(checks)) * 100.0, 1)
    if counts["failed"] > 0:
        overall = "failed"
    elif discrepancies:
        overall = "discrepancy"
        counts["discrepancy"] += len(discrepancies)
    elif sec_ok and completeness >= 80:
        overall = "verified"
    elif completeness >= 50:
        overall = "recheck"
    else:
        overall = "insufficient"

    return DataQualitySummary(
        completeness_pct=completeness,
        verified_count=counts["verified"],
        recheck_count=counts["recheck"],
        discrepancy_count=len(discrepancies),
        failed_count=counts["failed"],
        insufficient_count=counts["insufficient"],
        overall_status=overall,
        discrepancies=discrepancies,
        missing_fields=missing_fields,
        last_successful_update=now_iso,
        provenance=prov_list,
    )


def fetch_stock_from_yahoo(ticker: str) -> StockMetrics:
    symbol = _normalize_symbol(ticker)
    yahoo_url = f"https://finance.yahoo.com/quote/{symbol}"
    now_iso = datetime.now(timezone.utc).isoformat()

    t = yf.Ticker(symbol)
    info = t.info or {}

    price = _safe_float(
        info.get("currentPrice")
        or info.get("regularMarketPrice")
        or info.get("previousClose")
    )
    if price is None or price <= 0:
        hist = t.history(period="5d")
        if hist is not None and not hist.empty:
            price = _safe_float(hist["Close"].iloc[-1])
    if price is None or price <= 0:
        record_update_log(symbol, ok=False, error=f"找不到 {symbol} 的有效報價")
        raise ValueError(f"找不到美股代號 {symbol} 的有效報價資料")

    prev_close = _safe_float(info.get("previousClose") or info.get("regularMarketPreviousClose"))
    change_pct = round(((price - prev_close) / prev_close) * 100.0, 2) if (prev_close and prev_close > 0) else None

    reg_time = info.get("regularMarketTime")
    market_ts = datetime.fromtimestamp(reg_time, tz=timezone.utc).isoformat() if isinstance(reg_time, (int, float)) else now_iso

    trading_ccy = str(info.get("currency") or "USD").upper()
    fin_ccy = str(info.get("financialCurrency") or trading_ccy).upper()
    is_adr = (fin_ccy != trading_ccy) or ("adr" in str(info.get("longName") or "").lower()) or (symbol in ("TSM", "BABA", "NVO", "ASML", "SONY", "SAP", "SHOP"))
    fx_rate = _get_fx_rate_to_usd(fin_ccy) if fin_ccy != "USD" else 1.0

    market_cap = _safe_float(info.get("marketCap"))
    shares_out = _safe_float(info.get("sharesOutstanding"))

    raw_sector = str(info.get("sector") or (SEED_STOCKS[symbol].sector if symbol in SEED_STOCKS else "Information Technology"))
    gics_sec = normalize_gics_sector(raw_sector)
    beta_val = round(_safe_float(info.get("beta")), 2) if _safe_float(info.get("beta")) is not None else None
    est_wacc = round(max(7.0, min(12.5, 4.0 + (beta_val if beta_val and 0.4 <= beta_val <= 2.4 else 1.05) * 4.5)), 2)

    # 1. Fetch official audited US SEC EDGAR 10-K / 20-F / 10-Q
    sec_bundle = fetch_sec_edgar_bundle(
        symbol,
        gics_sec,
        market_cap,
        wacc_pct=est_wacc,
        financial_currency=fin_ccy,
        fx_rate_to_usd=fx_rate,
        is_adr=is_adr,
    )

    # 2. Fetch Yahoo historical & quarterly statements + analyst estimates/revisions
    yh_hist = _extract_yahoo_historical(t, fx=fx_rate, is_adr=is_adr)
    yh_quarterly, yh_ttm_fcf, yh_ttm_rev = _extract_yahoo_quarterly(t, fx=fx_rate, is_adr=is_adr)
    analyst_rev = _extract_analyst_revisions(t, symbol, fx=fx_rate)

    discrepancies: List[str] = []
    sec_url: Optional[str] = None
    historical: List[HistoricalYear] = []
    quarterly: List[QuarterlyPeriod] = []

    rev_detail: Optional[RevenueGrowthMetrics] = None
    eps_detail: Optional[EpsGrowthMetrics] = None
    cf_detail: Optional[CashFlowMetrics] = None
    roic_detail: Optional[RoicMetrics] = None
    quality_diag = None
    data_source_label = "Yahoo Finance 即時"

    if sec_bundle:
        sec_url = sec_bundle["sec_url"]
        historical = sec_bundle["historical"]
        quarterly = sec_bundle["quarterly"] or yh_quarterly
        rev_detail = sec_bundle["revenue_growth_detail"]
        eps_detail = sec_bundle["eps_growth_detail"]
        cf_detail = sec_bundle["cash_flow_detail"]
        roic_detail = sec_bundle["roic_detail"]
        quality_diag = sec_bundle["diagnostics"]
        data_source_label = "SEC EDGAR 官方財報 + Yahoo 即時"

        # Fill any missing annual buyback/dividend/FCF tags from Yahoo cashflow (never overwriting SEC!)
        yh_by_yr = {h.year: h for h in yh_hist}
        for sh in historical:
            yh = yh_by_yr.get(sh.year)
            if yh:
                if sh.share_buybacks is None:
                    sh.share_buybacks = yh.share_buybacks
                if sh.dividends_paid is None:
                    sh.dividends_paid = yh.dividends_paid
                if sh.free_cash_flow is None:
                    sh.free_cash_flow = yh.free_cash_flow
                if sh.operating_cash_flow is None:
                    sh.operating_cash_flow = yh.operating_cash_flow
                if sh.capex is None:
                    sh.capex = yh.capex
                if sh.revenue is None:
                    sh.revenue = yh.revenue
                if sh.net_income is None:
                    sh.net_income = yh.net_income
    else:
        historical = yh_hist
        quarterly = yh_quarterly

    # Ensure ADR annual EPS is represented in USD per ADR share when SEC/Yahoo had ordinary shares
    if is_adr and shares_out and shares_out > 0:
        for h in historical:
            if h.eps is None and h.net_income is not None:
                h.eps = round(h.net_income / shares_out, 2)

    latest_h = historical[-1] if historical else None
    prev_h = historical[-2] if len(historical) >= 2 else None

    # --- 3.1 Revenue Growth reconciliation ---
    yh_q_rev_g = _pct(info.get("revenueGrowth"))
    if rev_detail is None:
        rev_detail = RevenueGrowthMetrics(quarterly_yoy=yh_q_rev_g)
        if latest_h and prev_h and latest_h.revenue and prev_h.revenue and prev_h.revenue > 0:
            rev_detail.annual_1y = round((latest_h.revenue / prev_h.revenue - 1.0) * 100.0, 2)
            rev_detail.current_fy = latest_h.year
            rev_detail.prev_fy = prev_h.year
            rev_detail.current_fy_revenue = latest_h.revenue
            rev_detail.prev_fy_revenue = prev_h.revenue
        if len(historical) >= 4 and historical[-1].revenue and historical[-4].revenue and historical[-4].revenue > 0:
            rev_detail.cagr_3y = round(((historical[-1].revenue / historical[-4].revenue) ** (1.0 / 3.0) - 1.0) * 100.0, 2)
    else:
        if rev_detail.quarterly_yoy is None:
            rev_detail.quarterly_yoy = yh_q_rev_g
        if rev_detail.ttm_revenue is None:
            rev_detail.ttm_revenue = yh_ttm_rev
    if analyst_rev and analyst_rev.forward_revenue_growth is not None:
        rev_detail.forward_growth = analyst_rev.forward_revenue_growth

    # --- 3.2 EPS Growth reconciliation ---
    yh_q_eps_g = _pct(info.get("earningsGrowth"))
    if eps_detail is None:
        eps_detail = EpsGrowthMetrics(quarterly_yoy=yh_q_eps_g)
        if latest_h and prev_h and latest_h.eps is not None and prev_h.eps is not None:
            if prev_h.eps > 0 and latest_h.eps > 0:
                eps_detail.annual_1y = round((latest_h.eps / prev_h.eps - 1.0) * 100.0, 2)
            elif prev_h.eps <= 0 and latest_h.eps > 0:
                eps_detail.annual_1y_note = "N/M（虧轉盈）"
            elif prev_h.eps > 0 and latest_h.eps <= 0:
                eps_detail.annual_1y_note = "N/M（盈轉虧）"
            else:
                eps_detail.annual_1y_note = "N/M（持續虧損）"
            eps_detail.current_fy_eps = latest_h.eps
            eps_detail.prev_fy_eps = prev_h.eps
    else:
        if eps_detail.quarterly_yoy is None:
            eps_detail.quarterly_yoy = yh_q_eps_g
        if is_adr and latest_h and latest_h.eps is not None:
            eps_detail.current_fy_eps = latest_h.eps
            eps_detail.prev_fy_eps = prev_h.eps if prev_h else None
    if analyst_rev and analyst_rev.forward_eps_growth is not None:
        eps_detail.forward_growth = analyst_rev.forward_eps_growth

    # --- 3.3 Free Cash Flow reconciliation (Annual OCF - CapEx vs TTM vs Yahoo Levered FCF) ---
    yh_levered_fcf_raw = _safe_float(info.get("freeCashflow"))
    yh_levered_fcf = round(yh_levered_fcf_raw * fx_rate, 2) if yh_levered_fcf_raw is not None else None
    if cf_detail is None:
        ann_fcf = latest_h.free_cash_flow if latest_h else None
        cf_detail = CashFlowMetrics(
            annual_fcf=ann_fcf,
            annual_ocf=latest_h.operating_cash_flow if latest_h else None,
            annual_capex=latest_h.capex if latest_h else None,
            fcf_margin=latest_h.fcf_margin if latest_h else None,
            fcf_yield=round((ann_fcf / market_cap) * 100.0, 2) if (ann_fcf is not None and market_cap and market_cap > 0) else None,
        )
    cf_detail.ttm_fcf = yh_ttm_fcf
    cf_detail.levered_fcf = yh_levered_fcf
    if cf_detail.annual_fcf is not None and yh_levered_fcf is not None and abs(cf_detail.annual_fcf) > 1e6:
        diff_ratio = abs(cf_detail.annual_fcf - yh_levered_fcf) / abs(cf_detail.annual_fcf)
        if diff_ratio >= 0.10:
            cf_detail.vendor_diff_note = (
                f"SEC 年度 FCF (OCF − CapEx) 為 ${cf_detail.annual_fcf/1e9:.2f}B，"
                f"與 Yahoo Finance Levered FCF (${yh_levered_fcf/1e9:.2f}B) 存在口徑差異（Yahoo 額外調整營運資金與債務利息項目）；本系統預設採用 SEC 標準 FCF。"
            )
            discrepancies.append(f"FCF 口徑差異：SEC 年度 FCF (${cf_detail.annual_fcf/1e9:.1f}B) vs Yahoo Levered FCF (${yh_levered_fcf/1e9:.1f}B)")

    # --- 3.4 / 3.5 / 3.6 ROA, ROE, Margins, D/E, Current Ratio (SEC first, strictly consistent!) ---
    sec_roe = latest_h.roe if (latest_h and sec_bundle) else None
    sec_roa = latest_h.roa if (latest_h and sec_bundle) else None
    yh_roa = _pct(info.get("returnOnAssets"))
    if sec_roa is not None and yh_roa is not None and abs(sec_roa - yh_roa) >= 4.0:
        discrepancies.append(f"ROA 口徑差異：SEC 平均總資產 ROA ({sec_roa:.1f}%) vs Yahoo ROA ({yh_roa:.1f}%，Yahoo 採 EBIT 口徑)")

    # D/E strictly in ratio (x): e.g., 0.84x (NEVER %!)
    de_sec = latest_h.debt_to_equity if (latest_h and sec_bundle) else None
    de_yh_raw = _safe_float(info.get("debtToEquity"))
    # yfinance reports debtToEquity in % (e.g. 84.286 means 0.84286x)
    de_yh = round(de_yh_raw / 100.0, 4) if de_yh_raw is not None else None
    debt_to_equity = de_sec if de_sec is not None else de_yh

    current_ratio = (latest_h.current_ratio if (latest_h and sec_bundle and latest_h.current_ratio is not None) else None)
    if current_ratio is None:
        cr_yh = _safe_float(info.get("currentRatio"))
        current_ratio = round(cr_yh, 2) if cr_yh is not None else None

    gross_margin = (latest_h.gross_margin if (latest_h and sec_bundle and latest_h.gross_margin is not None) else _pct(info.get("grossMargins")))
    operating_margin = (latest_h.operating_margin if (latest_h and sec_bundle and latest_h.operating_margin is not None) else _pct(info.get("operatingMargins")))
    net_margin = (latest_h.net_margin if (latest_h and sec_bundle and latest_h.net_margin is not None) else _pct(info.get("profitMargins")))
    roe = sec_roe if sec_roe is not None else _pct(info.get("returnOnEquity"))
    roa = sec_roa if sec_roa is not None else yh_roa

    # --- 3.7 PEG Ratio (Historical vs Forward vs Vendor — NEVER mixed!) ---
    pe = _safe_float(info.get("trailingPE"))
    fpe = _safe_float(info.get("forwardPE"))
    eps_ttm = _safe_float(info.get("trailingEps"))
    if pe is None and eps_ttm and eps_ttm > 0:
        pe = price / eps_ttm
    vendor_peg = _safe_float(info.get("pegRatio") or info.get("trailingPegRatio"))
    hist_peg = round(pe / eps_detail.cagr_3y, 2) if (pe and pe > 0 and eps_detail.cagr_3y and eps_detail.cagr_3y > 1.0) else None
    # Forward PEG: Forward P/E / Forward EPS growth (use +1y if 0y is distorted or average 0y/+1y when both positive)
    fwd_g_for_peg = None
    fwd_basis = "Forward P/E ÷ Forward EPS Growth (Current FY 0y)"
    if analyst_rev:
        if analyst_rev.forward_eps_growth and analyst_rev.next_fy_eps_growth and analyst_rev.forward_eps_growth > 0 and analyst_rev.next_fy_eps_growth > 0:
            fwd_g_for_peg = round((analyst_rev.forward_eps_growth + analyst_rev.next_fy_eps_growth) / 2.0, 2)
            fwd_basis = "Forward P/E ÷ 2Y 平均預期 EPS 增長 (0y & +1y)"
        elif analyst_rev.next_fy_eps_growth and analyst_rev.next_fy_eps_growth > 0:
            fwd_g_for_peg = analyst_rev.next_fy_eps_growth
            fwd_basis = "Forward P/E ÷ Next FY (+1y) 預期 EPS 增長"
        elif analyst_rev.forward_eps_growth and analyst_rev.forward_eps_growth > 0:
            fwd_g_for_peg = analyst_rev.forward_eps_growth
    fwd_peg = round(fpe / fwd_g_for_peg, 2) if (fpe and fpe > 0 and fwd_g_for_peg and fwd_g_for_peg > 1.0) else None
    peg_detail = PegMetrics(
        historical_peg=hist_peg,
        forward_peg=fwd_peg,
        vendor_peg=round(vendor_peg, 2) if vendor_peg is not None else None,
        forward_basis=fwd_basis,
    )

    # --- Shareholder Return Metrics (Dividends + Net Share Buybacks!) ---
    div_rate = _safe_float(info.get("dividendRate"))
    div_raw = _safe_float(info.get("dividendYield"))
    dividend_yield: Optional[float] = None
    if div_rate is not None and price > 0:
        dividend_yield = round((div_rate / price) * 100.0, 2)
    elif div_raw is not None:
        dividend_yield = round(div_raw if div_raw > 0.25 else div_raw * 100.0, 2)
    elif latest_h and latest_h.dividends_paid and market_cap and market_cap > 0:
        dividend_yield = round((latest_h.dividends_paid / market_cap) * 100.0, 2)

    payout_ratio = _pct(info.get("payoutRatio"))
    if payout_ratio is None and latest_h and latest_h.dividends_paid and latest_h.net_income and latest_h.net_income > 0:
        payout_ratio = round((latest_h.dividends_paid / latest_h.net_income) * 100.0, 2)

    div_growth_1y = None
    if latest_h and prev_h and latest_h.dividends_paid and prev_h.dividends_paid and prev_h.dividends_paid > 0:
        div_growth_1y = round((latest_h.dividends_paid / prev_h.dividends_paid - 1.0) * 100.0, 2)

    buybacks = latest_h.share_buybacks if latest_h else None
    issuance = latest_h.share_issuance if latest_h else None
    net_buybacks = (buybacks - (issuance or 0.0)) if buybacks is not None else None
    net_buyback_yield = round((net_buybacks / market_cap) * 100.0, 2) if (net_buybacks is not None and market_cap and market_cap > 0) else None

    share_dilution_1y = None
    if latest_h and prev_h and latest_h.shares_diluted and prev_h.shares_diluted and prev_h.shares_diluted > 0:
        share_dilution_1y = round((latest_h.shares_diluted / prev_h.shares_diluted - 1.0) * 100.0, 2)

    total_sh_yield = None
    if dividend_yield is not None or net_buyback_yield is not None:
        total_sh_yield = round((dividend_yield or 0.0) + (net_buyback_yield or 0.0), 2)

    shareholder_detail = ShareholderReturnMetrics(
        dividend_yield=dividend_yield,
        dividend_growth_1y=div_growth_1y,
        payout_ratio=payout_ratio,
        net_buyback_yield=net_buyback_yield,
        share_dilution_1y=share_dilution_1y,
        total_shareholder_yield=total_sh_yield,
        buyback_amount=buybacks,
        dividends_paid=latest_h.dividends_paid if latest_h else None,
    )

    total_debt_usd = latest_h.total_debt if (latest_h and latest_h.total_debt is not None) else (_safe_float(info.get("totalDebt")) * fx_rate if _safe_float(info.get("totalDebt")) is not None else None)
    total_cash_usd = latest_h.cash_and_equivalents if (latest_h and latest_h.cash_and_equivalents is not None) else (_safe_float(info.get("totalCash")) * fx_rate if _safe_float(info.get("totalCash")) is not None else None)
    diluted_shares = latest_h.shares_diluted if (latest_h and latest_h.shares_diluted and not is_adr) else shares_out

    seed_ref = SEED_STOCKS.get(symbol)
    stock = StockMetrics(
        ticker=symbol,
        name=str(info.get("shortName") or info.get("longName") or (seed_ref.name if seed_ref else symbol)),
        zh_name=ZH_NAME_MAP.get(symbol) or (seed_ref.zh_name if seed_ref else None),
        sector=gics_sec,
        gics_sector=gics_sec,
        industry=str(info.get("industry") or (seed_ref.industry if seed_ref else "Equity")),
        price=round(price, 2),
        change_pct=change_pct,
        market_cap=market_cap,
        trading_currency=trading_ccy,
        financial_currency=fin_ccy,
        fx_rate_to_usd=round(fx_rate, 6),
        is_adr=is_adr,
        market_data_timestamp=market_ts,
        pe_ratio=round(pe, 2) if pe is not None else None,
        forward_pe=round(fpe, 2) if fpe is not None else None,
        peg_ratio=fwd_peg if fwd_peg is not None else (hist_peg if hist_peg is not None else peg_detail.vendor_peg),
        pb_ratio=round(_safe_float(info.get("priceToBook")), 2) if _safe_float(info.get("priceToBook")) is not None else None,
        ps_ratio=round(_safe_float(info.get("priceToSalesTrailing12Months")), 2) if _safe_float(info.get("priceToSalesTrailing12Months")) is not None else None,
        ev_ebitda=round(_safe_float(info.get("enterpriseToEbitda")), 2) if _safe_float(info.get("enterpriseToEbitda")) is not None else None,
        roe=roe,
        roa=roa,
        roic=roic_detail.latest_fy if roic_detail else None,
        gross_margin=gross_margin,
        operating_margin=operating_margin,
        net_margin=net_margin,
        revenue_growth=rev_detail.annual_1y,
        eps_growth=eps_detail.annual_1y,
        debt_to_equity=debt_to_equity,
        current_ratio=current_ratio,
        fcf_yield=cf_detail.fcf_yield,
        free_cash_flow=cf_detail.annual_fcf,
        dividend_yield=dividend_yield,
        payout_ratio=payout_ratio,
        eps_ttm=round(eps_ttm, 2) if eps_ttm is not None else (latest_h.eps if latest_h else None),
        book_value_per_share=round(_safe_float(info.get("bookValue")), 2) if _safe_float(info.get("bookValue")) is not None else None,
        shares_outstanding=shares_out,
        diluted_shares=diluted_shares,
        total_debt=round(total_debt_usd, 2) if total_debt_usd is not None else None,
        total_cash=round(total_cash_usd, 2) if total_cash_usd is not None else None,
        week_52_high=round(_safe_float(info.get("fiftyTwoWeekHigh")), 2) if _safe_float(info.get("fiftyTwoWeekHigh")) is not None else None,
        week_52_low=round(_safe_float(info.get("fiftyTwoWeekLow")), 2) if _safe_float(info.get("fiftyTwoWeekLow")) is not None else None,
        beta=beta_val,
        description=str(info.get("longBusinessSummary") or (seed_ref.description if seed_ref else ""))[:560],
        ir_url=IR_URL_MAP.get(symbol) or (str(info.get("irWebsite")) if info.get("irWebsite") else (str(info.get("website")) if info.get("website") else None)),
        historical=historical,
        quarterly=quarterly,
        revenue_growth_detail=rev_detail,
        eps_growth_detail=eps_detail,
        cash_flow_detail=cf_detail,
        roic_detail=roic_detail,
        peg_detail=peg_detail,
        shareholder_detail=shareholder_detail,
        analyst_revisions=analyst_rev,
        quality=quality_diag,
        data_source=data_source_label,
        updated_at=now_iso,
    )

    if stock.quality is None:
        stock.quality = fallback_quality_diagnostics(stock, wacc_pct=est_wacc)

    stock.data_quality = _build_data_quality(stock, sec_url, yahoo_url, discrepancies)
    save_stock_cache(stock, is_live=True)
    record_update_log(symbol, ok=True, error=None)
    return stock


def _is_fresh(updated_at: Optional[str]) -> bool:
    if not updated_at:
        return False
    try:
        dt = datetime.fromisoformat(updated_at)
        return (datetime.now(timezone.utc) - dt).total_seconds() < CACHE_TTL_SECONDS
    except Exception:
        return False


def get_stock(ticker: str, refresh: bool = False) -> StockMetrics:
    symbol = _normalize_symbol(ticker)
    cached = load_cached_stock(symbol)

    if not refresh and cached and cached["is_live"] and _is_fresh(cached["updated_at"]):
        s = cached["stock"]
        # Ensure GICS sector normalized even on legacy cached rows
        s.gics_sector = normalize_gics_sector(s.gics_sector or s.sector)
        s.sector = s.gics_sector
        return s

    if refresh or (symbol not in SEED_STOCKS and not cached):
        try:
            return fetch_stock_from_yahoo(symbol)
        except Exception as exc:
            record_update_log(symbol, ok=False, error=str(exc))
            # Never overwrite verified cached data on fetch failure!
            if cached:
                s = cached["stock"]
                s.gics_sector = normalize_gics_sector(s.gics_sector or s.sector)
                s.sector = s.gics_sector
                if s.data_quality:
                    s.data_quality.last_error = str(exc)
                return s
            if symbol in SEED_STOCKS:
                s = SEED_STOCKS[symbol].model_copy(deep=True)
                s.gics_sector = normalize_gics_sector(s.sector)
                s.sector = s.gics_sector
                return s
            raise ValueError(f"無法取得 {symbol} 的資料：{exc}") from exc

    if cached:
        s = cached["stock"]
        s.gics_sector = normalize_gics_sector(s.gics_sector or s.sector)
        s.sector = s.gics_sector
        return s

    s = SEED_STOCKS[symbol].model_copy(deep=True)
    s.gics_sector = normalize_gics_sector(s.sector)
    s.sector = s.gics_sector
    return s


def get_universe() -> List[StockMetrics]:
    """Return all stocks in the research universe: cached live stocks merged over baseline tickers."""
    merged: Dict[str, StockMetrics] = {}
    for sym, s in SEED_STOCKS.items():
        sc = s.model_copy(deep=True)
        sc.gics_sector = normalize_gics_sector(sc.sector)
        sc.sector = sc.gics_sector
        merged[sym] = sc
    cached = load_all_cached_stocks()
    for sym, stock in cached.items():
        stock.gics_sector = normalize_gics_sector(stock.gics_sector or stock.sector)
        stock.sector = stock.gics_sector
        merged[sym] = stock
    return list(merged.values())


def refresh_universe(
    tickers: Optional[List[str]] = None,
    only_missing: bool = False,
    max_workers: int = 3,
) -> Tuple[List[str], List[Dict[str, str]]]:
    if tickers:
        targets = [_normalize_symbol(t) for t in tickers if t.strip()]
    else:
        universe = get_universe()
        if only_missing:
            targets = [
                s.ticker
                for s in universe
                if not (s.quality and s.quality.sec_verified)
                or (s.data_quality is None)
                or (s.data_quality.completeness_pct < 85.0)
            ]
        else:
            targets = [s.ticker for s in universe]

    succeeded: List[str] = []
    failed: List[Dict[str, str]] = []

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(fetch_stock_from_yahoo, sym): sym for sym in targets}
        for fut in as_completed(futures):
            sym = futures[fut]
            try:
                fut.result()
                succeeded.append(sym)
            except Exception as exc:
                record_update_log(sym, ok=False, error=str(exc))
                failed.append({"ticker": sym, "error": str(exc)})

    return sorted(succeeded), failed
