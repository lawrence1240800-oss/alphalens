from __future__ import annotations

import math
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import yfinance as yf

from . import consensus_store, db_adapter
from .gics import normalize_gics_sector
from .market_cap import MULTI_CLASS_ISSUERS, resolve_market_cap
from .models import (
    AnalystRevisionData,
    CashFlowMetrics,
    DataQualitySummary,
    EpsGrowthMetrics,
    FieldProvenance,
    HistoricalYear,
    MarketCapDetail,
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
    get_meta,
    increment_data_version,
    list_analyst_snapshots,
    load_all_cached_stocks,
    load_cached_stock,
    load_universe_registry,
    record_update_log,
    save_analyst_snapshot,
    save_stock_cache,
    set_meta,
    upsert_universe_entry,
)

CACHE_TTL_SECONDS = 60 * 60 * 6  # 6 hours

_FX_LOCK = threading.Lock()
_FX_CACHE: Dict[str, Tuple[float, float]] = {}

_SYNC_LOCK = threading.Lock()
_SYNC_STATE: Dict[str, Any] = {
    "in_progress": False,
    "completed": 0,
    "total": 0,
    "last_completed_at": None,
    "data_version": 1,
}


def get_sync_state() -> Dict[str, Any]:
    with _SYNC_LOCK:
        st = dict(_SYNC_STATE)
    # Hydrate persistent version & last completed timestamp from database so restarts never reset to v1
    db_ver = get_meta("data_version")
    if db_ver and db_ver.isdigit():
        st["data_version"] = max(int(st.get("data_version", 1)), int(db_ver))
    db_last = get_meta("last_sync_completed_at")
    if db_last and not st.get("last_completed_at"):
        st["last_completed_at"] = db_last
    return st


def _bump_data_version() -> None:
    try:
        nxt = increment_data_version()
    except Exception:
        nxt = int(_SYNC_STATE.get("data_version", 1)) + 1
    with _SYNC_LOCK:
        _SYNC_STATE["data_version"] = nxt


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


def _classify_exception(exc: Exception) -> str:
    msg = str(exc).lower()
    if "429" in msg or "too many requests" in msg or "rate limit" in msg:
        return "rate_limited"
    if "401" in msg or "403" in msg or "crumb" in msg or "unauthorized" in msg:
        return "unauthorized"
    if "timeout" in msg or "timed out" in msg:
        return "timeout"
    if "json" in msg or "keyerror" in msg or "parse" in msg:
        return "format_changed"
    return "missing_field"


def _retry_call(fn: Callable[[], Any], retries: int = 2, base_delay: float = 0.5) -> Tuple[Any, Optional[str], Optional[str]]:
    """Run provider call with backoff + jitter; returns (result, failure_type, sanitized_error)."""
    last_exc: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            res = fn()
            return res, None, None
        except Exception as exc:
            last_exc = exc
            ftype = _classify_exception(exc)
            if attempt < retries and ftype in ("rate_limited", "timeout", "unauthorized"):
                time.sleep(base_delay * (attempt + 1) + random.uniform(0.05, 0.25))
                continue
            return None, ftype, str(exc)[:180]
    return None, _classify_exception(last_exc) if last_exc else "missing_field", str(last_exc)[:180] if last_exc else None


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
    fin, _, _ = _retry_call(lambda: t.financials, retries=1)
    cf, _, _ = _retry_call(lambda: t.cashflow, retries=1)
    bs, _, _ = _retry_call(lambda: t.balance_sheet, retries=1)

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
        ca = _df_lookup(bs, ["Current Assets"], col) if (bs is not None and col in bs.columns) else None
        cl = _df_lookup(bs, ["Current Liabilities"], col) if (bs is not None and col in bs.columns) else None

        gm = round((gp / rev) * 100.0, 2) if (gp is not None and rev and rev > 0) else None
        om = round((op_inc / rev) * 100.0, 2) if (op_inc is not None and rev and rev > 0) else None
        nm = round((ni / rev) * 100.0, 2) if (ni is not None and rev and rev > 0) else None
        fcf_m = round((fcf / rev) * 100.0, 2) if (fcf is not None and rev and rev > 0) else None
        roe = round((ni / eq) * 100.0, 2) if (ni is not None and eq and eq > 0) else None
        roa = round((ni / ta) * 100.0, 2) if (ni is not None and ta and ta > 0) else None
        de = round(tot_debt / eq, 4) if (tot_debt is not None and eq and eq > 0) else None
        cr = round(ca / cl, 2) if (ca is not None and cl and cl > 0) else None

        # Compute standardized ROIC on Yahoo statements when SEC annuals are absent (e.g. XOM redomiciliation)
        roic_y = None
        if op_inc is not None and eq is not None:
            nopat = op_inc * 0.79
            exc_cash = max(0.0, (cash or 0.0) - (rev or 0.0) * 0.02)
            ic = eq + (tot_debt or 0.0) - exc_cash
            if ic > 0:
                roic_y = round(max(-100.0, min(200.0, (nopat / ic) * 100.0)), 2)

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
                roic=roic_y,
                gross_margin=gm,
                operating_margin=om,
                net_margin=nm,
                fcf_margin=fcf_m,
                current_ratio=cr,
                debt_to_equity=de,
                dividends_paid=round(abs(div_paid) * fx, 2) if div_paid is not None else None,
                share_buybacks=round(abs(buybacks) * fx, 2) if buybacks is not None else None,
                source="Yahoo Finance Financials",
            )
    return [years_map[y] for y in sorted(years_map.keys())]


def _extract_yahoo_quarterly(t: yf.Ticker, fx: float = 1.0, is_adr: bool = False) -> Tuple[List[QuarterlyPeriod], Optional[float], Optional[float]]:
    periods: List[QuarterlyPeriod] = []
    qfin, _, _ = _retry_call(lambda: t.quarterly_financials, retries=1)
    qcf, _, _ = _retry_call(lambda: t.quarterly_cashflow, retries=1)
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


def _safe_revision_pct(curr: Optional[float], prev: Optional[float]) -> Tuple[Optional[float], Optional[str]]:
    if curr is None or prev is None:
        return None, "資料不足"
    if prev == 0:
        return None, "N/M（基期為零）"
    if prev < 0 and curr > 0:
        return None, "N/M（預期由虧轉盈）"
    if prev > 0 and curr < 0:
        return None, "N/M（預期由盈轉虧）"
    if prev < 0 and curr < 0:
        return None, "N/M（基期與當期皆為負）"
    return round(((curr / prev) - 1.0) * 100.0, 2), None


def _extract_analyst_revisions(
    t: yf.Ticker,
    ticker: str,
    fx: float = 1.0,
    trading_ccy: str = "USD",
    diag_log: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[Optional[AnalystRevisionData], Optional[str]]:
    """Fetch real analyst consensus with retry & diagnostics; NEVER fabricates or substitutes historical EPS."""
    now_iso = datetime.now(timezone.utc).isoformat()
    ee, ee_ft, ee_err = _retry_call(lambda: t.earnings_estimate, retries=2, base_delay=0.6)
    re_df, re_ft, re_err = _retry_call(lambda: t.revenue_estimate, retries=1, base_delay=0.5)
    et, et_ft, et_err = _retry_call(lambda: t.eps_trend, retries=2, base_delay=0.6)
    er, er_ft, er_err = _retry_call(lambda: t.eps_revisions, retries=1, base_delay=0.5)

    for tag, ft, err in [("earnings_estimate", ee_ft, ee_err), ("eps_trend", et_ft, et_err)]:
        if ft and diag_log is not None:
            diag_log.append({"stage": f"yahoo_{tag}", "status": ft, "detail": err})

    def df_val(df: Any, row_key: str, col_key: str) -> Optional[float]:
        if df is None or getattr(df, "empty", True):
            return None
        if row_key in df.index and col_key in df.columns:
            return _safe_float(df.loc[row_key, col_key])
        return None

    period_key = "0y"
    fy_label = "Current FY (0y)"
    curr_est = df_val(et, period_key, "current") or df_val(ee, period_key, "avg")
    d7 = df_val(et, period_key, "7daysAgo")
    d30 = df_val(et, period_key, "30daysAgo")
    d60 = df_val(et, period_key, "60daysAgo")
    d90 = df_val(et, period_key, "90daysAgo")

    num_an = _safe_int(df_val(ee, period_key, "numberOfAnalysts"))
    up7 = _safe_int(df_val(er, period_key, "upLast7days"))
    up30 = _safe_int(df_val(er, period_key, "upLast30days"))
    dn7 = _safe_int(df_val(er, period_key, "downLast7Days"))
    dn30 = _safe_int(df_val(er, period_key, "downLast30days"))

    fwd_rev = df_val(re_df, "0y", "avg")
    fwd_rev_g = _pct(df_val(re_df, "0y", "growth"))
    fwd_eps = df_val(ee, "0y", "avg")
    fwd_eps_g = _pct(df_val(ee, "0y", "growth"))
    next_eps = df_val(ee, "+1y", "avg")
    next_eps_g = _pct(df_val(ee, "+1y", "growth"))

    if all(x is None for x in (curr_est, fwd_rev, fwd_eps, num_an)):
        reason = ee_ft or et_ft or "missing_field"
        return None, reason

    r7, _ = _safe_revision_pct(curr_est, d7)
    r30, r30_note = _safe_revision_pct(curr_est, d30)
    r60, _ = _safe_revision_pct(curr_est, d60)
    r90, _ = _safe_revision_pct(curr_est, d90)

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

    # If provider didn't return 30d/60d/90d history, check our own real daily snapshots (same fiscal year only!)
    if d30 is None and len(snaps) >= 2:
        # Look for a snapshot >= 25 days older in the same fiscal_year
        today_dt = datetime.now(timezone.utc).date()
        for sn in snaps:
            if sn.get("fiscal_year") != fy_label or sn.get("current_estimate") is None:
                continue
            try:
                sd = datetime.strptime(sn["snapshot_date"], "%Y-%m-%d").date()
                delta = (today_dt - sd).days
                if 25 <= delta <= 40 and d30 is None:
                    d30 = float(sn["current_estimate"])
                    r30, r30_note = _safe_revision_pct(curr_est, d30)
            except Exception:
                continue

    return (
        AnalystRevisionData(
            fiscal_year_label=fy_label,
            currency=trading_ccy,
            current_estimate=round(curr_est, 3) if curr_est is not None else None,
            days_7_ago=round(d7, 3) if d7 is not None else None,
            days_30_ago=round(d30, 3) if d30 is not None else None,
            days_60_ago=round(d60, 3) if d60 is not None else None,
            days_90_ago=round(d90, 3) if d90 is not None else None,
            rev_7d_pct=r7,
            rev_30d_pct=r30,
            rev_60d_pct=r60,
            rev_90d_pct=r90,
            rev_30d_note=r30_note,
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
            data_date=now_iso[:10],
            retrieved_at=now_iso,
            age_days=0,
            stale=False,
            snapshot_count=len(snaps),
            snapshots=snaps,
        ),
        None,
    )


def _extract_splits_after(t: yf.Ticker, as_of_date: Optional[str]) -> List[Dict[str, Any]]:
    if not as_of_date:
        return []
    try:
        sp = t.splits
        if sp is None or getattr(sp, "empty", True):
            return []
        out = []
        for idx, val in sp.items():
            dt_s = idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(idx)[:10]
            if dt_s > as_of_date and float(val) != 0:
                out.append({"date": dt_s, "ratio": round(float(val), 4)})
        return out
    except Exception:
        return []


def _build_data_quality(
    stock: StockMetrics,
    sec_url: Optional[str],
    yahoo_url: str,
    discrepancies: List[str],
    consensus_fail_type: Optional[str] = None,
) -> DataQualitySummary:
    now_iso = stock.updated_at or datetime.now(timezone.utc).isoformat()
    fy_lbl = f"FY{stock.historical[-1].year}" if stock.historical else None
    sec_ok = bool(stock.quality and stock.quality.sec_verified)
    fin_src = "SEC EDGAR 10-K/20-F" if sec_ok else ("Yahoo Finance Financials" if stock.historical else "資料不足")
    fin_url = sec_url if sec_ok else yahoo_url

    mc_det = stock.market_cap_detail
    mc_src = mc_det.source if mc_det else "資料不足"
    mc_formula = mc_det.formula if mc_det else "Direct Market Cap 或 Price × Verified SEC Common Shares"
    mc_status = mc_det.status if mc_det else ("verified" if stock.market_cap else "insufficient")
    mc_note = (mc_det.note or mc_det.failure_reason) if mc_det else None

    ar = stock.analyst_revisions
    ar_stale = bool(ar and ar.stale)
    ar_status_eps = "recheck" if ar_stale else ("verified" if (ar and ar.forward_eps is not None) else "insufficient")
    ar_status_rev = "recheck" if ar_stale else ("verified" if (ar and ar.rev_30d_pct is not None) else "insufficient")

    eps_1y_turn = bool(
        stock.eps_growth_detail
        and (
            stock.eps_growth_detail.annual_1y_classification == "turnaround"
            or (stock.eps_growth_detail.annual_1y is None and stock.eps_growth_detail.annual_1y_note and "虧轉盈" in stock.eps_growth_detail.annual_1y_note)
        )
    )
    eps_3y_turn = bool(
        stock.eps_growth_detail
        and (
            stock.eps_growth_detail.cagr_3y_classification == "turnaround"
            or (stock.eps_growth_detail.cagr_3y is None and stock.eps_growth_detail.cagr_3y_note and "虧轉盈" in stock.eps_growth_detail.cagr_3y_note)
        )
    )

    checks = [
        ("price", "最新股價", stock.price, "Yahoo Finance 市場報價", yahoo_url, stock.trade_date or "最新交易日", stock.trading_currency, "Last Trade / Official Close", "verified" if stock.price else "failed", False, None, None),
        ("market_cap", f"總市值（{mc_det.label if mc_det else '資料不足'}）", stock.market_cap, mc_src, sec_url if (mc_det and mc_det.method == "derived") else yahoo_url, mc_det.shares_as_of_date if (mc_det and mc_det.shares_as_of_date) else (stock.trade_date or "最新交易日"), stock.trading_currency, mc_formula, mc_status, bool(mc_det and mc_det.stale), None, mc_note),
        ("revenue_1y", "年度營收成長 (1Y)", stock.revenue_growth_detail.annual_1y if stock.revenue_growth_detail else None, fin_src, fin_url, fy_lbl, "%", "(Current FY Rev / Prev FY Rev - 1) × 100", "verified" if (sec_ok and stock.revenue_growth_detail and stock.revenue_growth_detail.annual_1y is not None) else ("recheck" if (stock.revenue_growth_detail and stock.revenue_growth_detail.annual_1y is not None) else "insufficient"), False, None, None),
        ("revenue_cagr_3y", "營收 3 年 CAGR", stock.revenue_growth_detail.cagr_3y if stock.revenue_growth_detail else None, fin_src, fin_url, fy_lbl, "%", "[(FY Rev / FY-3 Rev)^(1/3) - 1] × 100", "verified" if (sec_ok and stock.revenue_growth_detail and stock.revenue_growth_detail.cagr_3y is not None) else ("recheck" if (stock.revenue_growth_detail and stock.revenue_growth_detail.cagr_3y is not None) else "insufficient"), False, None, None),
        ("revenue_cagr_5y", "營收 5 年 CAGR", stock.revenue_growth_detail.cagr_5y if stock.revenue_growth_detail else None, fin_src, fin_url, fy_lbl, "%", "[(FY Rev / FY-5 Rev)^(1/5) - 1] × 100", "verified" if (sec_ok and stock.revenue_growth_detail and stock.revenue_growth_detail.cagr_5y is not None) else "insufficient", False, None, None),
        ("eps_1y", "年度 EPS 成長 (GAAP Diluted)", "Turnaround" if eps_1y_turn else (stock.eps_growth_detail.annual_1y if stock.eps_growth_detail else None), fin_src, fin_url, fy_lbl, "%", "(Current FY Diluted EPS / Prev FY Diluted EPS - 1) × 100", "verified" if (sec_ok and (eps_1y_turn or (stock.eps_growth_detail and stock.eps_growth_detail.annual_1y is not None))) else ("recheck" if (eps_1y_turn or (stock.eps_growth_detail and stock.eps_growth_detail.annual_1y is not None)) else "insufficient"), False, None, "Turnaround（虧轉盈）" if eps_1y_turn else (stock.eps_growth_detail.annual_1y_note if stock.eps_growth_detail else None)),
        ("eps_cagr_3y", "EPS 3 年 CAGR (GAAP Diluted)", "Turnaround" if eps_3y_turn else (stock.eps_growth_detail.cagr_3y if stock.eps_growth_detail else None), fin_src, fin_url, fy_lbl, "%", "[(FY Diluted EPS / FY-3 Diluted EPS)^(1/3) - 1] × 100", "verified" if (sec_ok and (eps_3y_turn or (stock.eps_growth_detail and stock.eps_growth_detail.cagr_3y is not None))) else ("recheck" if (eps_3y_turn or (stock.eps_growth_detail and stock.eps_growth_detail.cagr_3y is not None)) else "insufficient"), False, None, "Turnaround（基期虧損，虧轉盈）" if eps_3y_turn else (stock.eps_growth_detail.cagr_3y_note if stock.eps_growth_detail else None)),
        ("fcf_annual", "年度自由現金流 (OCF − CapEx)", stock.cash_flow_detail.annual_fcf if stock.cash_flow_detail else None, fin_src, fin_url, fy_lbl, "USD", "統一年度標準口徑：Operating Cash Flow − Cash Capital Expenditure", "verified" if (sec_ok and stock.cash_flow_detail and stock.cash_flow_detail.annual_fcf is not None) else ("recheck" if (stock.cash_flow_detail and stock.cash_flow_detail.annual_fcf is not None) else "insufficient"), False, None, stock.cash_flow_detail.vendor_diff_note if stock.cash_flow_detail else None),
        ("roic_3y", "ROIC 3 年平均", stock.roic_detail.avg_3y if stock.roic_detail else None, fin_src, fin_url, fy_lbl, "%", "Mean(NOPAT / Avg Invested Capital) over 3 FYs", "verified" if (sec_ok and stock.roic_detail and stock.roic_detail.avg_3y is not None) else ("recheck" if (stock.roic_detail and stock.roic_detail.avg_3y is not None) else "insufficient"), False, None, None),
        ("roa", "資產報酬率 (ROA)", stock.roa, fin_src, fin_url, fy_lbl, "%", "Net Income / Average Total Assets × 100", "verified" if (sec_ok and stock.roa is not None) else ("recheck" if stock.roa is not None else "insufficient"), False, None, None),
        ("debt_to_equity", "負債權益比 (D/E)", stock.debt_to_equity, fin_src, fin_url, fy_lbl, "x", "Total Interest-Bearing Debt / Shareholders' Equity", "verified" if (sec_ok and stock.debt_to_equity is not None) else ("recheck" if stock.debt_to_equity is not None else "insufficient"), False, None, None),
        ("forward_eps", "分析員預估 EPS (0y)", ar.forward_eps if ar else None, "Yahoo Finance 分析員共識" if ar else "資料不足", yahoo_url, ar.fiscal_year_label if ar else "Current FY (0y)", stock.trading_currency, "Consensus Mean EPS (0y)", ar_status_eps, ar_stale, consensus_fail_type if not ar else None, ar.stale_note if ar_stale else (f"供應商未回傳 ({consensus_fail_type})" if (not ar and consensus_fail_type) else None)),
        ("eps_rev_30d", "30 日盈利預測修正", ar.rev_30d_pct if ar else None, "Yahoo Finance 分析員共識" if ar else "資料不足", yahoo_url, ar.fiscal_year_label if ar else "Current FY (0y)", "%", "(Current Est / 30d Ago Est - 1) × 100", ar_status_rev, ar_stale, consensus_fail_type if not ar else None, ar.stale_note if ar_stale else (ar.rev_30d_note if ar else None)),
    ]

    prov_list: List[FieldProvenance] = []
    missing_fields: List[str] = []
    counts = {"verified": 0, "recheck": 0, "discrepancy": 0, "failed": 0, "insufficient": 0}

    for fkey, flbl, fval, fsrc, furl, fper, funit, fform, fstat, is_stale, ftype, fnote in checks:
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
                last_attempt_at=now_iso,
                last_success_at=now_iso if (fval is not None and not is_stale) else (stock.updated_at if is_stale else None),
                market_data_timestamp=stock.market_data_timestamp,
                trade_date=stock.trade_date,
                formula=fform,
                status=fstat,
                stale=is_stale,
                failure_type=ftype,
                note=fnote,
            )
        )

    completeness = round(((len(checks) - len(missing_fields)) / len(checks)) * 100.0, 1)
    if counts["failed"] > 0:
        overall = "failed"
    elif discrepancies:
        overall = "discrepancy"
    elif sec_ok and completeness >= 80 and counts["recheck"] == 0:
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
    diag_log: List[Dict[str, Any]] = []

    # Load previous LIVE cached record for safe field-level preservation (NEVER use seed template as live!)
    cached_row = load_cached_stock(symbol)
    prev_live: Optional[StockMetrics] = None
    if cached_row and cached_row.get("is_live") and not getattr(cached_row["stock"], "is_seed_template", False):
        prev_live = cached_row["stock"]

    t = yf.Ticker(symbol)

    # 1. Fetch Yahoo quoteSummary (info) + fast_info + 1Y price history independently with retry & diagnostics
    info_raw, info_ft, info_err = _retry_call(lambda: t.info, retries=2, base_delay=0.6)
    info: Dict[str, Any] = info_raw if isinstance(info_raw, dict) else {}
    if not info:
        diag_log.append({"stage": "yahoo_info", "status": info_ft or "missing_field", "detail": info_err or "quoteSummary returned empty dict"})

    fi_raw, fi_ft, fi_err = _retry_call(lambda: dict(t.fast_info) if t.fast_info is not None else {}, retries=1, base_delay=0.4)
    fast_info: Dict[str, Any] = fi_raw if isinstance(fi_raw, dict) else {}
    if not fast_info:
        # Try attribute access fallback on fast_info object
        try:
            fi_obj = t.fast_info
            if fi_obj is not None:
                fast_info = {
                    "marketCap": _safe_float(getattr(fi_obj, "market_cap", None)),
                    "shares": _safe_float(getattr(fi_obj, "shares", None)),
                    "lastPrice": _safe_float(getattr(fi_obj, "last_price", None)),
                    "previousClose": _safe_float(getattr(fi_obj, "previous_close", None)),
                    "yearHigh": _safe_float(getattr(fi_obj, "year_high", None)),
                    "yearLow": _safe_float(getattr(fi_obj, "year_low", None)),
                    "currency": getattr(fi_obj, "currency", None),
                }
        except Exception as exc:
            diag_log.append({"stage": "yahoo_fast_info", "status": _classify_exception(exc), "detail": str(exc)[:160]})

    hist_1y, hist_ft, hist_err = _retry_call(lambda: t.history(period="1y"), retries=2, base_delay=0.5)
    if hist_1y is None or getattr(hist_1y, "empty", True):
        hist_1y, _, _ = _retry_call(lambda: t.history(period="5d"), retries=1, base_delay=0.4)

    # Extract actual market close price, previous close, 52W range, and ACTUAL trading date (never Sunday fetch time!)
    hist_price = None
    hist_prev_close = None
    hist_trade_date: Optional[str] = None
    hist_trade_ts: Optional[str] = None
    hist_52h = None
    hist_52l = None
    if hist_1y is not None and not getattr(hist_1y, "empty", True):
        hist_price = _safe_float(hist_1y["Close"].iloc[-1])
        if len(hist_1y) >= 2:
            hist_prev_close = _safe_float(hist_1y["Close"].iloc[-2])
        last_idx = hist_1y.index[-1]
        if hasattr(last_idx, "strftime"):
            hist_trade_date = last_idx.strftime("%Y-%m-%d")
            # Market close timestamp on actual trading day (not weekend retrieval time!)
            hist_trade_ts = f"{hist_trade_date}T21:00:00+00:00"
        hist_52h = _safe_float(hist_1y["High"].max()) if "High" in hist_1y.columns else None
        hist_52l = _safe_float(hist_1y["Low"].min()) if "Low" in hist_1y.columns else None

    price = (
        _safe_float(info.get("currentPrice") or info.get("regularMarketPrice"))
        or _safe_float(fast_info.get("lastPrice") or fast_info.get("last_price"))
        or hist_price
        or _safe_float(info.get("previousClose"))
    )
    if price is None or price <= 0:
        record_update_log(symbol, ok=False, error=f"找不到 {symbol} 的有效報價 ({info_ft or hist_ft or 'empty'})")
        raise ValueError(f"找不到美股代號 {symbol} 的有效報價資料")

    quote_source = (
        "Yahoo Finance (quoteSummary)" if info.get("currentPrice") or info.get("regularMarketPrice")
        else ("Yahoo Finance (fast_info)" if fast_info.get("lastPrice") or fast_info.get("last_price") else "Yahoo Finance (Historical Close)")
    )

    prev_close = (
        _safe_float(info.get("previousClose") or info.get("regularMarketPreviousClose"))
        or _safe_float(fast_info.get("previousClose") or fast_info.get("previous_close"))
        or hist_prev_close
    )
    change_pct = round(((price - prev_close) / prev_close) * 100.0, 2) if (prev_close and prev_close > 0) else None

    reg_time = info.get("regularMarketTime")
    if isinstance(reg_time, (int, float)) and reg_time > 0:
        dt_reg = datetime.fromtimestamp(reg_time, tz=timezone.utc)
        market_ts = dt_reg.isoformat()
        trade_date = dt_reg.strftime("%Y-%m-%d")
    else:
        trade_date = hist_trade_date or (prev_live.trade_date if prev_live else None)
        market_ts = hist_trade_ts or (prev_live.market_data_timestamp if prev_live else None)

    trading_ccy = str(info.get("currency") or fast_info.get("currency") or (prev_live.trading_currency if prev_live else "USD")).upper()
    fin_ccy = str(info.get("financialCurrency") or (prev_live.financial_currency if prev_live else trading_ccy)).upper()
    is_adr = (
        (fin_ccy != trading_ccy)
        or ("adr" in str(info.get("longName") or "").lower())
        or (symbol in ("TSM", "BABA", "NVO", "ASML", "SONY", "SAP", "SHOP"))
        or (prev_live.is_adr if prev_live else False)
    )
    is_multi_class = symbol in MULTI_CLASS_ISSUERS
    fx_rate = _get_fx_rate_to_usd(fin_ccy) if fin_ccy != "USD" else 1.0

    direct_info_mcap = _safe_float(info.get("marketCap"))
    direct_fast_mcap = _safe_float(fast_info.get("marketCap") or fast_info.get("market_cap"))
    shares_out = _safe_float(info.get("sharesOutstanding")) or _safe_float(fast_info.get("shares"))

    raw_sector = str(
        info.get("sector")
        or (prev_live.gics_sector if prev_live else None)
        or (SEED_STOCKS[symbol].sector if symbol in SEED_STOCKS else "Information Technology")
    )
    gics_sec = normalize_gics_sector(raw_sector)
    beta_val = (
        round(_safe_float(info.get("beta")), 2)
        if _safe_float(info.get("beta")) is not None
        else (prev_live.beta if prev_live else None)
    )
    est_wacc = round(max(7.0, min(12.5, 4.0 + (beta_val if beta_val and 0.4 <= beta_val <= 2.4 else 1.05) * 4.5)), 2)

    # 2. Fetch SEC EDGAR first (so we ALSO have verified SEC common shares outstanding for Market Cap resolution!)
    provisional_mcap = direct_info_mcap or direct_fast_mcap or (prev_live.market_cap if prev_live else None)
    sec_bundle = fetch_sec_edgar_bundle(
        symbol,
        gics_sec,
        provisional_mcap,
        wacc_pct=est_wacc,
        financial_currency=fin_ccy,
        fx_rate_to_usd=fx_rate,
        is_adr=is_adr,
    )
    sec_common_shares = sec_bundle.get("sec_common_shares") if sec_bundle else None
    splits_after = _extract_splits_after(t, sec_common_shares.get("as_of_date")) if sec_common_shares else []

    mcap_failures: List[str] = []
    if direct_info_mcap is None:
        mcap_failures.append(f"Yahoo quoteSummary marketCap 缺失 ({info_ft or 'empty'})")
    if direct_fast_mcap is None:
        mcap_failures.append(f"Yahoo fast_info marketCap 缺失 ({fi_ft or 'empty'})")

    mcap_detail = resolve_market_cap(
        ticker=symbol,
        price=price,
        price_currency=trading_ccy,
        trading_currency=trading_ccy,
        quote_timestamp=market_ts,
        trade_date=trade_date,
        quote_source=quote_source,
        direct_info_mcap=direct_info_mcap,
        direct_fast_info_mcap=direct_fast_mcap,
        sec_common_shares=sec_common_shares,
        is_adr=is_adr,
        is_multi_class=is_multi_class,
        splits_after_shares_date=splits_after,
        prev_live_mcap=prev_live.market_cap if prev_live else None,
        prev_live_mcap_detail=prev_live.market_cap_detail if prev_live else None,
        prev_live_updated_at=prev_live.updated_at if prev_live else None,
        failure_reasons=mcap_failures,
    )
    market_cap = mcap_detail.value
    if shares_out is None and mcap_detail.shares_used:
        shares_out = mcap_detail.shares_used

    # If Market Cap was newly derived and SEC Z-score had no provisional mcap, recompute Z-score cleanly
    if sec_bundle and not sec_bundle.get("partial_only") and market_cap and provisional_mcap is None:
        sec_bundle = fetch_sec_edgar_bundle(
            symbol, gics_sec, market_cap, wacc_pct=est_wacc,
            financial_currency=fin_ccy, fx_rate_to_usd=fx_rate, is_adr=is_adr,
        ) or sec_bundle

    # 3. Yahoo statements + Analyst Consensus (with field-level stale preservation!)
    yh_hist = _extract_yahoo_historical(t, fx=fx_rate, is_adr=is_adr)
    yh_quarterly, yh_ttm_fcf, yh_ttm_rev = _extract_yahoo_quarterly(t, fx=fx_rate, is_adr=is_adr)
    analyst_rev, consensus_fail_type = _extract_analyst_revisions(t, symbol, fx=fx_rate, trading_ccy=trading_ccy, diag_log=diag_log)

    if analyst_rev is not None:
        # Persist fresh verified consensus into Last Known Good (LKG) store
        try:
            consensus_store.upsert_lkg_consensus(
                symbol,
                analyst_rev,
                forward_pe=_safe_float(info.get("forwardPE")),
                forward_peg=_safe_float(info.get("pegRatio") or info.get("trailingPegRatio")),
            )
        except Exception:
            pass
    else:
        # Check synced LKG consensus store first (e.g., local-to-cloud synced snapshot on Render)
        lkg = consensus_store.get_lkg_consensus(symbol)
        if lkg:
            try:
                analyst_rev = AnalystRevisionData.model_validate(lkg)
                diag_log.append({
                    "stage": "consensus_lkg",
                    "status": "ok",
                    "data_date": analyst_rev.data_date,
                    "age_days": analyst_rev.age_days,
                    "stale": analyst_rev.stale,
                })
            except Exception:
                analyst_rev = None

    if analyst_rev is None and prev_live and prev_live.analyst_revisions:
        preserved_ar = prev_live.analyst_revisions.model_copy(deep=True)
        preserved_ar.stale = True
        preserved_ar.stale_note = f"本次共識抓取失敗（{consensus_fail_type or 'missing_field'}），暫保留前次有效快照（{prev_live.updated_at or '未知'}）供參考"
        analyst_rev = preserved_ar

    discrepancies: List[str] = []
    sec_url: Optional[str] = sec_bundle["sec_url"] if sec_bundle else None
    historical: List[HistoricalYear] = []
    quarterly: List[QuarterlyPeriod] = []

    rev_detail: Optional[RevenueGrowthMetrics] = None
    eps_detail: Optional[EpsGrowthMetrics] = None
    cf_detail: Optional[CashFlowMetrics] = None
    roic_detail: Optional[RoicMetrics] = None
    quality_diag = None
    data_source_label = "Yahoo Finance 市場與財報數據"

    if sec_bundle and not sec_bundle.get("partial_only"):
        historical = sec_bundle["historical"]
        quarterly = sec_bundle["quarterly"] or yh_quarterly
        rev_detail = sec_bundle["revenue_growth_detail"]
        eps_detail = sec_bundle["eps_growth_detail"]
        cf_detail = sec_bundle["cash_flow_detail"]
        roic_detail = sec_bundle["roic_detail"]
        quality_diag = sec_bundle["diagnostics"]
        data_source_label = "SEC EDGAR 官方財報 + Yahoo 市場數據"

        yh_by_yr = {h.year: h for h in yh_hist}
        for sh in historical:
            yh = yh_by_yr.get(sh.year)
            if yh:
                for attr in ("share_buybacks", "dividends_paid", "free_cash_flow", "operating_cash_flow", "capex", "revenue", "net_income"):
                    if getattr(sh, attr) is None:
                        setattr(sh, attr, getattr(yh, attr))
    else:
        historical = yh_hist or (prev_live.historical if prev_live else [])
        quarterly = yh_quarterly or (prev_live.quarterly if prev_live else [])
        if sec_bundle and sec_bundle.get("partial_only"):
            data_source_label = "Yahoo 財報 + SEC 10-Q 股數"

    if is_adr and shares_out and shares_out > 0:
        for h in historical:
            if h.eps is None and h.net_income is not None:
                h.eps = round(h.net_income / shares_out, 2)

    latest_h = historical[-1] if historical else None
    prev_h = historical[-2] if len(historical) >= 2 else None

    # --- Revenue Growth ---
    yh_q_rev_g = _pct(info.get("revenueGrowth"))
    if rev_detail is None:
        rev_detail = RevenueGrowthMetrics(quarterly_yoy=yh_q_rev_g, ttm_revenue=yh_ttm_rev)
        if latest_h and prev_h and latest_h.revenue and prev_h.revenue and prev_h.revenue > 0:
            rev_detail.annual_1y = round((latest_h.revenue / prev_h.revenue - 1.0) * 100.0, 2)
            rev_detail.current_fy = latest_h.year
            rev_detail.prev_fy = prev_h.year
            rev_detail.current_fy_revenue = latest_h.revenue
            rev_detail.prev_fy_revenue = prev_h.revenue
        if len(historical) >= 4 and historical[-1].revenue and historical[-4].revenue and historical[-4].revenue > 0:
            rev_detail.cagr_3y = round(((historical[-1].revenue / historical[-4].revenue) ** (1.0 / 3.0) - 1.0) * 100.0, 2)
        if len(historical) >= 6 and historical[-1].revenue and historical[-6].revenue and historical[-6].revenue > 0:
            rev_detail.cagr_5y = round(((historical[-1].revenue / historical[-6].revenue) ** (1.0 / 5.0) - 1.0) * 100.0, 2)
    else:
        if rev_detail.quarterly_yoy is None:
            rev_detail.quarterly_yoy = yh_q_rev_g
        if rev_detail.ttm_revenue is None:
            rev_detail.ttm_revenue = yh_ttm_rev
    if analyst_rev and analyst_rev.forward_revenue_growth is not None:
        rev_detail.forward_growth = analyst_rev.forward_revenue_growth

    # --- EPS Growth ---
    yh_q_eps_g = _pct(info.get("earningsGrowth"))
    if eps_detail is None:
        eps_detail = EpsGrowthMetrics(quarterly_yoy=yh_q_eps_g)
        if latest_h and prev_h and latest_h.eps is not None and prev_h.eps is not None:
            if prev_h.eps > 0 and latest_h.eps > 0:
                eps_detail.annual_1y = round((latest_h.eps / prev_h.eps - 1.0) * 100.0, 2)
                eps_detail.annual_1y_classification = "normal"
            elif prev_h.eps <= 0 and latest_h.eps > 0:
                eps_detail.annual_1y_note = "Turnaround（虧轉盈）"
                eps_detail.annual_1y_classification = "turnaround"
                eps_detail.is_turnaround = True
            elif prev_h.eps > 0 and latest_h.eps <= 0:
                eps_detail.annual_1y_note = "N/M（盈轉虧）"
                eps_detail.annual_1y_classification = "profit_to_loss"
            else:
                eps_detail.annual_1y_note = "N/M（持續虧損）"
                eps_detail.annual_1y_classification = "persistent_loss"
            eps_detail.current_fy_eps = latest_h.eps
            eps_detail.prev_fy_eps = prev_h.eps
        if len(historical) >= 4 and historical[-1].eps is not None and historical[-4].eps is not None:
            if historical[-1].eps > 0 and historical[-4].eps > 0:
                eps_detail.cagr_3y = round(((historical[-1].eps / historical[-4].eps) ** (1.0 / 3.0) - 1.0) * 100.0, 2)
                eps_detail.cagr_3y_classification = "normal"
            elif historical[-4].eps <= 0 and historical[-1].eps > 0:
                eps_detail.cagr_3y_note = "Turnaround（基期虧損，虧轉盈）"
                eps_detail.cagr_3y_classification = "turnaround"
                eps_detail.is_turnaround = True
            elif historical[-4].eps > 0 and historical[-1].eps <= 0:
                eps_detail.cagr_3y_note = "N/M（當期為負，盈轉虧）"
                eps_detail.cagr_3y_classification = "profit_to_loss"
            else:
                eps_detail.cagr_3y_note = "N/M（基期與當期皆為負）"
                eps_detail.cagr_3y_classification = "persistent_loss"
    else:
        if eps_detail.quarterly_yoy is None:
            eps_detail.quarterly_yoy = yh_q_eps_g
        if is_adr and latest_h and latest_h.eps is not None:
            eps_detail.current_fy_eps = latest_h.eps
            eps_detail.prev_fy_eps = prev_h.eps if prev_h else None
    if analyst_rev and analyst_rev.forward_eps_growth is not None:
        eps_detail.forward_growth = analyst_rev.forward_eps_growth

    # --- ROIC Detail fallback when SEC 10-K absent (e.g. XOM 2026 CIK) ---
    if roic_detail is None and historical:
        r_vals = [h.roic for h in historical[-3:] if h.roic is not None]
        avg_3 = round(sum(r_vals) / len(r_vals), 2) if len(r_vals) == 3 else None
        lat_r = latest_h.roic if latest_h else None
        roic_detail = RoicMetrics(
            latest_fy=lat_r,
            avg_3y=avg_3,
            wacc=est_wacc,
            roic_minus_wacc=round(lat_r - est_wacc, 2) if lat_r is not None else None,
            status="優異" if (avg_3 or lat_r or 0) >= 15 else ("良好" if (avg_3 or lat_r or 0) >= 10 else ("資料不足" if lat_r is None else "普通")),
        )

    # --- Free Cash Flow (Strictly Unified: Annual OCF - CapEx for screening) ---
    yh_levered_fcf_raw = _safe_float(info.get("freeCashflow"))
    yh_levered_fcf = round(yh_levered_fcf_raw * fx_rate, 2) if yh_levered_fcf_raw is not None else None
    if cf_detail is None:
        ann_ocf = latest_h.operating_cash_flow if latest_h else None
        ann_capex = abs(latest_h.capex) if (latest_h and latest_h.capex is not None) else None
        ann_fcf = round(ann_ocf - ann_capex, 2) if (ann_ocf is not None and ann_capex is not None) else (latest_h.free_cash_flow if latest_h else None)
        cf_detail = CashFlowMetrics(
            annual_fcf=ann_fcf,
            annual_ocf=ann_ocf,
            annual_capex=ann_capex,
            fcf_margin=round((ann_fcf / latest_h.revenue) * 100.0, 2) if (ann_fcf is not None and latest_h and latest_h.revenue and latest_h.revenue > 0) else (latest_h.fcf_margin if latest_h else None),
            fcf_yield=round((ann_fcf / market_cap) * 100.0, 2) if (ann_fcf is not None and market_cap and market_cap > 0) else None,
            fcf_basis="年度標準 FCF (OCF − CapEx)",
        )
    else:
        if cf_detail.annual_ocf is not None and cf_detail.annual_capex is not None:
            cf_detail.annual_fcf = round(cf_detail.annual_ocf - abs(cf_detail.annual_capex), 2)
        cf_detail.fcf_basis = "年度標準 FCF (OCF − CapEx)"
        if cf_detail.annual_fcf is not None and market_cap and market_cap > 0:
            cf_detail.fcf_yield = round((cf_detail.annual_fcf / market_cap) * 100.0, 2)
    cf_detail.ttm_fcf = yh_ttm_fcf
    cf_detail.levered_fcf = yh_levered_fcf
    if cf_detail.annual_fcf is not None and yh_levered_fcf is not None and abs(cf_detail.annual_fcf) > 1e6:
        if abs(cf_detail.annual_fcf - yh_levered_fcf) / abs(cf_detail.annual_fcf) >= 0.10:
            # Keep strictly informational note; DO NOT flag as discrepancy because unified screening basis is Annual OCF - CapEx!
            cf_detail.vendor_diff_note = (
                f"本系統已統一採用標準年度 FCF (OCF − CapEx = ${cf_detail.annual_fcf/1e9:.2f}B) 作為初篩與評分口徑；"
                f"Yahoo Levered FCF (${yh_levered_fcf/1e9:.2f}B) 僅作外部參考，不列為異常差異。"
            )

    # --- Ratios (SEC first, strictly consistent; preserve live ratios if quoteSummary empty) ---
    sec_ok = bool(sec_bundle and not sec_bundle.get("partial_only"))
    sec_roe = latest_h.roe if (latest_h and sec_ok) else None
    sec_roa = latest_h.roa if (latest_h and sec_ok) else None
    yh_roa = _pct(info.get("returnOnAssets"))
    if sec_roa is not None and yh_roa is not None and abs(sec_roa - yh_roa) >= 4.0:
        discrepancies.append(f"ROA 口徑差異：SEC 平均總資產 ROA ({sec_roa:.1f}%) vs Yahoo ROA ({yh_roa:.1f}%，Yahoo 採 EBIT 口徑)")

    de_sec = latest_h.debt_to_equity if (latest_h and latest_h.debt_to_equity is not None) else None
    de_yh_raw = _safe_float(info.get("debtToEquity"))
    de_yh = round(de_yh_raw / 100.0, 4) if de_yh_raw is not None else None
    debt_to_equity = de_sec if de_sec is not None else (de_yh if de_yh is not None else (prev_live.debt_to_equity if prev_live else None))

    current_ratio = latest_h.current_ratio if (latest_h and latest_h.current_ratio is not None) else None
    if current_ratio is None:
        cr_yh = _safe_float(info.get("currentRatio"))
        current_ratio = round(cr_yh, 2) if cr_yh is not None else (prev_live.current_ratio if prev_live else None)

    gross_margin = (latest_h.gross_margin if (latest_h and latest_h.gross_margin is not None) else _pct(info.get("grossMargins")))
    operating_margin = (latest_h.operating_margin if (latest_h and latest_h.operating_margin is not None) else _pct(info.get("operatingMargins")))
    net_margin = (latest_h.net_margin if (latest_h and latest_h.net_margin is not None) else _pct(info.get("profitMargins")))
    roe = sec_roe if sec_roe is not None else (latest_h.roe if (latest_h and latest_h.roe is not None) else _pct(info.get("returnOnEquity")))
    roa = sec_roa if sec_roa is not None else (latest_h.roa if (latest_h and latest_h.roa is not None) else yh_roa)

    # --- P/E, Forward P/E, PEG ---
    eps_ttm = _safe_float(info.get("trailingEps")) or (latest_h.eps if latest_h else None) or (prev_live.eps_ttm if prev_live else None)
    pe = _safe_float(info.get("trailingPE"))
    if pe is None and eps_ttm and eps_ttm > 0:
        pe = price / eps_ttm
    fpe = _safe_float(info.get("forwardPE"))
    if fpe is None and analyst_rev and analyst_rev.forward_eps and analyst_rev.forward_eps > 0:
        fpe = price / analyst_rev.forward_eps
    elif fpe is None and prev_live:
        fpe = prev_live.forward_pe

    vendor_peg = _safe_float(info.get("pegRatio") or info.get("trailingPegRatio"))
    hist_peg = round(pe / eps_detail.cagr_3y, 2) if (pe and pe > 0 and eps_detail.cagr_3y and eps_detail.cagr_3y > 1.0) else None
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

    # --- Shareholder Return ---
    div_rate = _safe_float(info.get("dividendRate"))
    div_raw = _safe_float(info.get("dividendYield"))
    dividend_yield: Optional[float] = None
    if div_rate is not None and price > 0:
        dividend_yield = round((div_rate / price) * 100.0, 2)
    elif div_raw is not None:
        dividend_yield = round(div_raw if div_raw > 0.25 else div_raw * 100.0, 2)
    elif latest_h and latest_h.dividends_paid and market_cap and market_cap > 0:
        dividend_yield = round((latest_h.dividends_paid / market_cap) * 100.0, 2)
    elif prev_live:
        dividend_yield = prev_live.dividend_yield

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

    total_sh_yield = round((dividend_yield or 0.0) + (net_buyback_yield or 0.0), 2) if (dividend_yield is not None or net_buyback_yield is not None) else None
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

    w52h = _safe_float(info.get("fiftyTwoWeekHigh")) or _safe_float(fast_info.get("yearHigh") or fast_info.get("year_high")) or hist_52h
    w52l = _safe_float(info.get("fiftyTwoWeekLow")) or _safe_float(fast_info.get("yearLow") or fast_info.get("year_low")) or hist_52l

    seed_ref = SEED_STOCKS.get(symbol)
    stock = StockMetrics(
        ticker=symbol,
        name=str(info.get("shortName") or info.get("longName") or (prev_live.name if prev_live else None) or (seed_ref.name if seed_ref else symbol)),
        zh_name=ZH_NAME_MAP.get(symbol) or (seed_ref.zh_name if seed_ref else None),
        sector=gics_sec,
        gics_sector=gics_sec,
        industry=str(info.get("industry") or (prev_live.industry if prev_live else None) or (seed_ref.industry if seed_ref else "Equity")),
        price=round(price, 2),
        change_pct=change_pct,
        market_cap=market_cap,
        trading_currency=trading_ccy,
        financial_currency=fin_ccy,
        fx_rate_to_usd=round(fx_rate, 6),
        is_adr=is_adr,
        is_multi_class=is_multi_class,
        is_seed_template=False,
        trade_date=trade_date,
        market_data_timestamp=market_ts,
        market_data_delayed_note="Yahoo Finance 市場報價（約延遲 15 分鐘／休市採最後收盤）",
        market_cap_detail=mcap_detail,
        diagnostics_log=diag_log,
        pe_ratio=round(pe, 2) if pe is not None else None,
        forward_pe=round(fpe, 2) if fpe is not None else None,
        peg_ratio=fwd_peg if fwd_peg is not None else (hist_peg if hist_peg is not None else peg_detail.vendor_peg),
        pb_ratio=round(_safe_float(info.get("priceToBook")), 2) if _safe_float(info.get("priceToBook")) is not None else (prev_live.pb_ratio if prev_live else None),
        ps_ratio=round(_safe_float(info.get("priceToSalesTrailing12Months")), 2) if _safe_float(info.get("priceToSalesTrailing12Months")) is not None else (prev_live.ps_ratio if prev_live else None),
        ev_ebitda=round(_safe_float(info.get("enterpriseToEbitda")), 2) if _safe_float(info.get("enterpriseToEbitda")) is not None else (prev_live.ev_ebitda if prev_live else None),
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
        eps_ttm=round(eps_ttm, 2) if eps_ttm is not None else None,
        book_value_per_share=round(_safe_float(info.get("bookValue")), 2) if _safe_float(info.get("bookValue")) is not None else (prev_live.book_value_per_share if prev_live else None),
        shares_outstanding=shares_out,
        diluted_shares=diluted_shares,
        total_debt=round(total_debt_usd, 2) if total_debt_usd is not None else None,
        total_cash=round(total_cash_usd, 2) if total_cash_usd is not None else None,
        week_52_high=round(w52h, 2) if w52h is not None else None,
        week_52_low=round(w52l, 2) if w52l is not None else None,
        beta=beta_val,
        description=str(info.get("longBusinessSummary") or (prev_live.description if prev_live else None) or (seed_ref.description if seed_ref else ""))[:560],
        ir_url=IR_URL_MAP.get(symbol) or (str(info.get("irWebsite")) if info.get("irWebsite") else (str(info.get("website")) if info.get("website") else (prev_live.ir_url if prev_live else None))),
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
        if sec_bundle and sec_bundle.get("cik"):
            stock.quality.sec_cik = sec_bundle["cik"]

    stock.data_quality = _build_data_quality(stock, sec_url, yahoo_url, discrepancies, consensus_fail_type=consensus_fail_type)
    # Sync verified GICS sector & detect conflict against imported historical sector (if any)
    reg_map = load_universe_registry()
    reg_entry = reg_map.get(symbol)
    conflict = False
    if reg_entry and reg_entry.get("source_sector"):
        src_gics = normalize_gics_sector(reg_entry["source_sector"])
        conflict = src_gics != stock.gics_sector
        stock.source_sector = reg_entry.get("source_sector")
        stock.source_rank = reg_entry.get("source_rank")
        stock.source_review_date = reg_entry.get("source_review_date")
        stock.source_updated_date = reg_entry.get("source_updated_date")
        stock.sector_conflict = conflict
    upsert_universe_entry(
        symbol,
        exchange=str(info.get("exchange") or ""),
        security_id=sec_bundle.get("cik", "") if sec_bundle else "",
        verified_gics_sector=stock.gics_sector,
        sector_conflict=conflict,
    )
    save_stock_cache(stock, is_live=True)
    _bump_data_version()
    record_update_log(symbol, ok=True, error=("；".join(d["detail"] for d in diag_log if d.get("detail"))[:220] if diag_log else None))
    return stock


def _mark_seed_template(raw: StockMetrics) -> StockMetrics:
    s = raw.model_copy(deep=True)
    s.gics_sector = normalize_gics_sector(s.sector)
    s.sector = s.gics_sector
    s.is_seed_template = True
    s.is_multi_class = s.ticker in MULTI_CLASS_ISSUERS
    s.data_source = "樣板預載（待同步）"
    s.market_cap_detail = MarketCapDetail(
        value=s.market_cap,
        method="seed_template",
        label="樣板預載（待同步）",
        source="預載基準樣板 (FY2024)",
        currency=s.trading_currency,
        unit=s.trading_currency,
        status="recheck",
        stale=True,
        note="預載 FY2024 樣板市值僅供畫面預覽，不可當作當期核實市值通過硬性初篩；請點同步取得真實或推算市值",
    )
    return s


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
        s.gics_sector = normalize_gics_sector(s.gics_sector or s.sector)
        s.sector = s.gics_sector
        return s

    if refresh or (symbol not in SEED_STOCKS and not cached):
        try:
            return fetch_stock_from_yahoo(symbol)
        except Exception as exc:
            record_update_log(symbol, ok=False, error=str(exc))
            if cached:
                s = cached["stock"]
                s.gics_sector = normalize_gics_sector(s.gics_sector or s.sector)
                s.sector = s.gics_sector
                if s.data_quality:
                    s.data_quality.last_error = str(exc)
                return s
            if symbol in SEED_STOCKS:
                return _mark_seed_template(SEED_STOCKS[symbol])
            raise ValueError(f"無法取得 {symbol} 的資料：{exc}") from exc

    if cached:
        s = cached["stock"]
        s.gics_sector = normalize_gics_sector(s.gics_sector or s.sector)
        s.sector = s.gics_sector
        return s

    return _mark_seed_template(SEED_STOCKS[symbol])


def _make_pending_placeholder(sym: str, reg: Dict[str, Any]) -> StockMetrics:
    """Honest placeholder for an imported ticker whose live financial fetch failed or is pending."""
    gics = normalize_gics_sector(reg.get("verified_gics_sector") or reg.get("source_sector") or "Information Technology")
    return StockMetrics(
        ticker=sym,
        name=sym,
        zh_name=ZH_NAME_MAP.get(sym),
        sector=gics,
        gics_sector=gics,
        industry="待抓取",
        price=None,
        market_cap=None,
        source_sector=reg.get("source_sector") or None,
        source_rank=reg.get("source_rank"),
        source_review_date=reg.get("source_review_date") or None,
        source_updated_date=reg.get("source_updated_date") or None,
        sector_conflict=bool(reg.get("sector_conflict")),
        is_seed_template=False,
        data_source="已匯入待抓取（尚未取得財報）",
        market_cap_detail=MarketCapDetail(
            value=None,
            method="insufficient",
            label="待抓取",
            source="資料不足",
            status="insufficient",
            failure_reason="此標的已儲存於研究池，尚未完成首次財報與報價抓取",
        ),
        data_quality=DataQualitySummary(
            completeness_pct=0.0,
            overall_status="insufficient",
            missing_fields=["股價", "總市值", "SEC 財報", "分析員共識"],
        ),
    )


def get_universe() -> List[StockMetrics]:
    """
    Production-safe universe loader:
    1. If real stocks exist in universe_registry or stock_cache, return ONLY those real stocks
       (NEVER re-injecting FY2024 seed templates or overwriting saved records).
    2. If BOTH universe_registry and stock_cache are completely empty:
       - In ALPHALENS_MODE=demo: return marked seed preview templates (never written to DB, never rankable).
       - In ALPHALENS_MODE=production: return [] so UI clearly shows empty-DB state instead of fake templates.
    """
    cached = load_all_cached_stocks()
    registered = load_universe_registry()

    if cached or registered:
        merged: Dict[str, StockMetrics] = {}
        all_syms = sorted(set(cached.keys()) | set(registered.keys()))
        for sym in all_syms:
            reg = registered.get(sym)
            if sym in cached:
                st = cached[sym]
                st.gics_sector = normalize_gics_sector(st.gics_sector or st.sector)
                st.sector = st.gics_sector
                if reg:
                    st.source_sector = reg.get("source_sector") or st.source_sector
                    st.source_rank = reg.get("source_rank") if reg.get("source_rank") is not None else st.source_rank
                    st.source_review_date = reg.get("source_review_date") or st.source_review_date
                    st.source_updated_date = reg.get("source_updated_date") or st.source_updated_date
                    st.sector_conflict = bool(reg.get("sector_conflict"))
                merged[sym] = st
            elif reg:
                merged[sym] = _make_pending_placeholder(sym, reg)
        return list(merged.values())

    if db_adapter.get_app_mode() == "demo":
        return [_mark_seed_template(s) for s in SEED_STOCKS.values()]

    return []


def refresh_universe(
    tickers: Optional[List[str]] = None,
    only_missing: bool = False,
    max_workers: int = 2,
) -> Tuple[List[str], List[Dict[str, str]]]:
    if tickers:
        targets = [_normalize_symbol(t) for t in tickers if t.strip()]
    else:
        universe = get_universe()
        if only_missing:
            targets = [
                s.ticker
                for s in universe
                if s.is_seed_template
                or s.market_cap is None
                or (s.market_cap_detail and s.market_cap_detail.stale)
                or s.analyst_revisions is None
                or (s.analyst_revisions and s.analyst_revisions.stale)
                or not (s.quality and s.quality.sec_verified)
                or (s.data_quality is None)
                or (s.data_quality.completeness_pct < 85.0)
            ]
        else:
            targets = [s.ticker for s in universe]

    with _SYNC_LOCK:
        _SYNC_STATE["in_progress"] = True
        _SYNC_STATE["completed"] = 0
        _SYNC_STATE["total"] = len(targets)

    succeeded: List[str] = []
    failed: List[Dict[str, str]] = []

    def _run_one(sym: str) -> str:
        # Gentle spacing to reduce Yahoo 429 bursts on cloud datacenter IPs
        time.sleep(random.uniform(0.15, 0.35))
        fetch_stock_from_yahoo(sym)
        return sym

    try:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(_run_one, sym): sym for sym in targets}
            for fut in as_completed(futures):
                sym = futures[fut]
                try:
                    fut.result()
                    succeeded.append(sym)
                except Exception as exc:
                    record_update_log(sym, ok=False, error=str(exc))
                    failed.append({"ticker": sym, "error": str(exc)})
                finally:
                    with _SYNC_LOCK:
                        _SYNC_STATE["completed"] += 1
    finally:
        done_iso = datetime.now(timezone.utc).isoformat()
        try:
            set_meta("last_sync_completed_at", done_iso)
            nxt_ver = increment_data_version()
        except Exception:
            nxt_ver = int(_SYNC_STATE.get("data_version", 1)) + 1
        with _SYNC_LOCK:
            _SYNC_STATE["in_progress"] = False
            _SYNC_STATE["last_completed_at"] = done_iso
            _SYNC_STATE["data_version"] = nxt_ver

    return sorted(succeeded), failed
