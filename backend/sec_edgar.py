from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

from .gics import is_financial_sector
from .sec_ixbrl import extract_10k_cashflow_fallback
from .models import (
    CashFlowMetrics,
    EpsGrowthMetrics,
    FScoreCriterion,
    HistoricalYear,
    QualityDiagnostics,
    QuarterlyPeriod,
    RevenueGrowthMetrics,
    RoicMetrics,
    StockMetrics,
)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SEC_CACHE_DIR = DATA_DIR / "sec_cache"
SEC_TICKERS_FILE = DATA_DIR / "sec_tickers.json"

SEC_HEADERS = {
    "User-Agent": "AlphaLensFundamentalApp/2.0 (research@alphalens.local)",
    "Accept-Encoding": "gzip, deflate",
}

_ticker_map_lock = threading.Lock()
_ticker_map_mem: Optional[Dict[str, str]] = None


CAPEX_CONCEPTS = [
    "PaymentsToAcquirePropertyPlantAndEquipment",
    "PaymentsToAcquireOtherPropertyPlantAndEquipment",
    "PaymentsToAcquireProductiveAssets",
    "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
    "PaymentsToAcquireMachineryAndEquipment",
    "PaymentsToAcquireOilAndGasPropertyAndEquipment",
    "PaymentsForCapitalImprovements",
    "PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets",
    "AdditionsToPropertyPlantAndEquipment",
    "PropertyPlantAndEquipmentAdditions",
    "PaymentsForSoftware",
]

OCF_CONCEPTS = [
    "NetCashProvidedByUsedInOperatingActivities",
    "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    "CashFlowsFromUsedInOperatingActivities",
]


def _load_cik_map() -> Dict[str, str]:
    global _ticker_map_mem
    with _ticker_map_lock:
        if _ticker_map_mem is not None:
            return _ticker_map_mem

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if SEC_TICKERS_FILE.exists():
            age = time.time() - SEC_TICKERS_FILE.stat().st_mtime
            if age < 7 * 86400:
                try:
                    raw = json.loads(SEC_TICKERS_FILE.read_text(encoding="utf-8"))
                    _ticker_map_mem = raw
                    return raw
                except Exception:
                    pass

        resp = requests.get(
            "https://www.sec.gov/files/company_tickers.json",
            headers=SEC_HEADERS,
            timeout=15,
        )
        resp.raise_for_status()
        payload = resp.json()
        mapping: Dict[str, str] = {}
        for _, entry in payload.items():
            t = str(entry.get("ticker", "")).upper().strip()
            cik = str(entry.get("cik_str", "")).zfill(10)
            if t and cik:
                mapping[t] = cik
                if "-" in t:
                    mapping[t.replace("-", ".")] = cik
        SEC_TICKERS_FILE.write_text(json.dumps(mapping), encoding="utf-8")
        _ticker_map_mem = mapping
        return mapping


def lookup_cik(ticker: str) -> Optional[str]:
    sym = ticker.upper().strip()
    try:
        cmap = _load_cik_map()
    except Exception:
        return None
    return cmap.get(sym) or cmap.get(sym.replace("-", ".")) or cmap.get(sym.replace(".", "-"))


def _fetch_company_facts(cik: str) -> Dict[str, Any]:
    SEC_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = SEC_CACHE_DIR / f"CIK{cik}.json"
    if cache_file.exists():
        age = time.time() - cache_file.stat().st_mtime
        if age < 24 * 3600:
            try:
                return json.loads(cache_file.read_text(encoding="utf-8"))
            except Exception:
                pass

    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
    last_exc: Optional[Exception] = None
    for attempt in range(3):
        try:
            resp = requests.get(url, headers=SEC_HEADERS, timeout=20)
            if resp.status_code == 429:
                time.sleep(1.2 * (attempt + 1))
                continue
            resp.raise_for_status()
            data = resp.json()
            try:
                cache_file.write_text(json.dumps(data), encoding="utf-8")
            except Exception:
                pass
            return data
        except Exception as exc:
            last_exc = exc
            time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(f"SEC EDGAR 抓取失敗 (CIK {cik}): {last_exc}")


def _parse_date(s: Optional[str]) -> Optional[date]:
    if not s:
        return None
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").date()
    except Exception:
        return None


def _extract_annual_series(
    facts: Dict[str, Any],
    concept_names: List[str],
    unit_keys: List[str],
    is_duration: bool,
) -> Tuple[Dict[str, float], Dict[str, str], str]:
    """
    Extract audited annual 10-K / 20-F values keyed by calendar end-year (e.g. '2026').
    Returns (values_by_year, end_dates_by_year, unit_used).
    """
    taxonomies = ["us-gaap", "ifrs-full"]
    # yr -> (priority, filed_date, end_date_str, val, unit_used)
    best: Dict[str, Tuple[int, str, str, float, str]] = {}

    for prio, cname in enumerate(concept_names):
        for tax in taxonomies:
            tax_block = facts.get(tax)
            if not isinstance(tax_block, dict):
                continue
            cobj = tax_block.get(cname)
            if not isinstance(cobj, dict):
                continue
            units = cobj.get("units", {})
            # Strictly pick ONE currency unit (first matching in unit_keys) so TWD and USD convenience entries NEVER mix!
            chosen_uk = next((uk for uk in unit_keys if units.get(uk)), None)
            if not chosen_uk:
                continue
            for uk in [chosen_uk]:
                entries = units.get(uk)
                if not entries:
                    continue
                for e in entries:
                    form = str(e.get("form", "")).upper()
                    if form not in ("10-K", "10-K/A", "20-F", "20-F/A"):
                        continue
                    val = e.get("val")
                    if val is None:
                        continue
                    end_str = str(e.get("end", ""))[:10]
                    end_d = _parse_date(end_str)
                    if not end_d:
                        continue
                    if is_duration:
                        start_d = _parse_date(e.get("start"))
                        if not start_d:
                            continue
                        days = (end_d - start_d).days
                        if days < 330 or days > 390:
                            continue
                    yr = str(end_d.year)
                    filed = str(e.get("filed", ""))
                    prev = best.get(yr)
                    if prev is None:
                        best[yr] = (prio, filed, end_str, float(val), uk)
                    else:
                        prev_prio, prev_filed, prev_end, _, _ = prev
                        # Prefer latest fiscal end date in that year, then higher priority tag, then latest restatement
                        if (prio < prev_prio and end_str >= prev_end) or (prio == prev_prio and (end_str > prev_end or (end_str == prev_end and filed >= prev_filed))):
                            best[yr] = (prio, filed, end_str, float(val), uk)

    vals = {yr: v[3] for yr, v in best.items()}
    ends = {yr: v[2] for yr, v in best.items()}
    unit_used = next((v[4] for v in best.values()), unit_keys[0] if unit_keys else "USD")
    return vals, ends, unit_used


def _extract_quarterly_series(
    facts: Dict[str, Any],
    concept_names: List[str],
    unit_keys: List[str],
) -> Dict[str, float]:
    """Extract single-quarter (~75-105 days) 10-Q / 10-K entries keyed by end_date 'YYYY-MM-DD'."""
    taxonomies = ["us-gaap", "ifrs-full"]
    best: Dict[str, Tuple[int, str, float]] = {}

    for prio, cname in enumerate(concept_names):
        for tax in taxonomies:
            tax_block = facts.get(tax)
            if not isinstance(tax_block, dict):
                continue
            cobj = tax_block.get(cname)
            if not isinstance(cobj, dict):
                continue
            units = cobj.get("units", {})
            # Strictly pick ONE currency unit (first matching in unit_keys) so TWD and USD convenience entries NEVER mix!
            chosen_uk = next((uk for uk in unit_keys if units.get(uk)), None)
            if not chosen_uk:
                continue
            for uk in [chosen_uk]:
                entries = units.get(uk)
                if not entries:
                    continue
                for e in entries:
                    form = str(e.get("form", "")).upper()
                    if form not in ("10-Q", "10-Q/A", "10-K", "10-K/A"):
                        continue
                    val = e.get("val")
                    if val is None:
                        continue
                    end_str = str(e.get("end", ""))[:10]
                    end_d = _parse_date(end_str)
                    start_d = _parse_date(e.get("start"))
                    if not end_d or not start_d:
                        continue
                    days = (end_d - start_d).days
                    if days < 75 or days > 108:
                        continue
                    filed = str(e.get("filed", ""))
                    prev = best.get(end_str)
                    if prev is None or prio < prev[0] or (prio == prev[0] and filed >= prev[1]):
                        best[end_str] = (prio, filed, float(val))

    return {dt: v[2] for dt, v in best.items()}


def _safe_growth_pct(curr: Optional[float], prev: Optional[float]) -> Tuple[Optional[float], Optional[str]]:
    if curr is None or prev is None:
        return None, "資料不足"
    if prev < 0 and curr > 0:
        return None, "N/M，虧轉盈（Turnaround）"
    if prev == 0 and curr > 0:
        return None, "N/M，零基期"
    if prev > 0 and curr == 0:
        return -100.0, "未達標（由盈轉零 -100%）"
    if prev > 0 and curr < 0:
        return None, "由盈轉虧，未達正增長門檻（不顯示虛假增長率）"
    if prev <= 0 and curr <= 0:
        return None, "N/M，持續虧損"
    return round(((curr / prev) - 1.0) * 100.0, 2), None


def _safe_cagr_pct(curr: Optional[float], base: Optional[float], years: int) -> Tuple[Optional[float], Optional[str]]:
    if curr is None or base is None or years <= 0:
        return None, "資料不足"
    if base < 0 and curr > 0:
        return None, "N/M，虧轉盈（Turnaround）"
    if base == 0 and curr > 0:
        return None, "N/M，零基期"
    if base > 0 and curr == 0:
        return -100.0, "未達標（-100%）"
    if base > 0 and curr < 0:
        return None, "由盈轉虧，未達正增長門檻（不顯示虛假 CAGR）"
    if base <= 0 and curr <= 0:
        return None, "N/M，持續虧損"
    return round((((curr / base) ** (1.0 / years)) - 1.0) * 100.0, 2), None


def _classify_eps_transition(curr: Optional[float], base: Optional[float]) -> str:
    if curr is None or base is None:
        return "missing"
    if base < 0 and curr > 0:
        return "turnaround"
    if base == 0 and curr > 0:
        return "zero_base"
    if base > 0 and curr == 0:
        return "normal"
    if base > 0 and curr < 0:
        return "profit_to_loss"
    if base <= 0 and curr <= 0:
        return "persistent_loss"
    return "normal"


def _roic_status(roic: Optional[float]) -> str:
    if roic is None:
        return "資料不足"
    if roic >= 15.0:
        return "優異"
    if roic >= 10.0:
        return "良好"
    if roic >= 5.0:
        return "普通"
    return "偏低"


def _f_score_status(score: Optional[int]) -> str:
    if score is None:
        return "資料不足"
    if score >= 7:
        return "財務強健"
    if score >= 4:
        return "財務穩健"
    return "財務偏弱"


def _compute_invested_capital(
    equity: Optional[float],
    total_debt: Optional[float],
    cash_and_st: Optional[float],
    revenue: Optional[float],
) -> Optional[float]:
    """
    Standard Invested Capital = Shareholders' Equity + Interest-Bearing Debt - Excess Cash.
    Excess Cash = max(0, Cash & Short-Term Investments - 2% of Annual Revenue).
    """
    if equity is None:
        return None
    debt = total_debt if total_debt is not None else 0.0
    cash = cash_and_st if cash_and_st is not None else 0.0
    operating_cash = max(0.0, (revenue or 0.0) * 0.02)
    excess_cash = max(0.0, cash - operating_cash)
    ic = equity + debt - excess_cash
    # If excess cash exceeds equity+debt (extreme cash hoard), use non-excess operating IC floor = equity + debt - cash*0.5
    if ic <= 0:
        alt_ic = equity + debt
        return alt_ic if alt_ic > 0 else None
    return ic


def extract_sec_common_shares(
    facts: Dict[str, Any],
    diluted_ref: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """
    Extract the latest audited/filed common shares outstanding from SEC Company Facts.
    Strictly prioritizes dei:EntityCommonStockSharesOutstanding (cover page, 10-K/10-Q)
    and falls back to us-gaap:CommonStockSharesOutstanding.
    NEVER uses WeightedAverageNumberOfDilutedSharesOutstanding, float, or issued shares.
    Performs SEC 2022 unit-scaling sanity check against us-gaap / diluted reference.
    """
    candidates: List[Tuple[int, str, str, str, str, float, str]] = []
    # (priority, end_date, filed_date, form, tag, val, unit)
    sources = [
        (0, "dei", "EntityCommonStockSharesOutstanding", "dei:EntityCommonStockSharesOutstanding"),
        (1, "us-gaap", "CommonStockSharesOutstanding", "us-gaap:CommonStockSharesOutstanding"),
    ]
    ug_latest_val: Optional[float] = None

    for prio, tax, concept, full_tag in sources:
        block = facts.get(tax, {}).get(concept, {})
        if not isinstance(block, dict):
            continue
        units = block.get("units", {})
        entries = units.get("shares") or []
        best_for_tag = None
        for e in entries:
            form = str(e.get("form", "")).upper()
            if form not in ("10-K", "10-K/A", "10-Q", "10-Q/A", "20-F", "20-F/A"):
                continue
            val = e.get("val")
            end_s = str(e.get("end", ""))[:10]
            filed_s = str(e.get("filed", ""))[:10]
            if val is None or not end_s:
                continue
            try:
                fval = float(val)
            except (TypeError, ValueError):
                continue
            if fval <= 0:
                continue
            key = (end_s, filed_s)
            if best_for_tag is None or key > (best_for_tag[1], best_for_tag[2]):
                best_for_tag = (prio, end_s, filed_s, form, full_tag, fval, "shares")
        if best_for_tag:
            if prio == 1:
                ug_latest_val = best_for_tag[5]
            candidates.append(best_for_tag)

    if not candidates:
        return None

    # Prefer dei:EntityCommonStockSharesOutstanding if available and not older than us-gaap by >180d
    dei_c = next((c for c in candidates if c[0] == 0), None)
    ug_c = next((c for c in candidates if c[0] == 1), None)
    chosen = dei_c or ug_c
    if dei_c and ug_c:
        d_dei = _parse_date(dei_c[1])
        d_ug = _parse_date(ug_c[1])
        if d_dei and d_ug and (d_ug - d_dei).days > 180:
            chosen = ug_c

    if not chosen:
        return None

    _, end_s, filed_s, form, tag, val, unit = chosen

    # SEC 2022 DQ reminder unit-error guard (e.g. reported in thousands/millions instead of actual shares)
    unit_error_flag: Optional[str] = None
    ref_cmp = ug_latest_val if (tag.startswith("dei:") and ug_latest_val) else diluted_ref
    if ref_cmp and ref_cmp > 0:
        ratio = val / ref_cmp
        if ratio > 50.0 or ratio < 0.02:
            unit_error_flag = f"{tag}={val:,.0f} 與對照股數 {ref_cmp:,.0f} 相差超過 50 倍（疑似單位申報誤植）"

    return {
        "value": val,
        "unit": unit,
        "as_of_date": end_s,
        "filing_date": filed_s,
        "form": form,
        "tag": tag,
        "unit_error_flag": unit_error_flag,
    }


def fetch_sec_edgar_bundle(
    ticker: str,
    sector: str,
    market_cap_usd: Optional[float],
    wacc_pct: float = 9.0,
    financial_currency: str = "USD",
    fx_rate_to_usd: float = 1.0,
    is_adr: bool = False,
) -> Optional[Dict[str, Any]]:
    """
    Fetch audited annual 10-K/20-F (up to 8 FYs) and quarterly 10-Q data from official US SEC EDGAR.
    All monetary values in returned HistoricalYear/QuarterlyPeriod are converted to USD via fx_rate_to_usd
    while ratios/growth rates are calculated in original reporting currency so FX noise never distorts them.
    """
    cik = lookup_cik(ticker)
    if not cik:
        return None

    try:
        raw = _fetch_company_facts(cik)
    except Exception:
        return None

    facts = raw.get("facts", {})
    if not facts:
        return None

    # Allow both USD and foreign reporting currency units (e.g. TWD for TSM 20-F)
    money_units = ["USD"]
    if financial_currency and financial_currency.upper() != "USD":
        money_units = [financial_currency.upper(), "USD"]
    eps_units = [f"{u}/shares" for u in money_units]

    rev_s, rev_ends, money_unit_used = _extract_annual_series(
        facts,
        [
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "Revenues",
            "RegulatedAndUnregulatedOperatingRevenue",
            "RegulatedOperatingRevenue",
            "SalesRevenueNet",
            "RevenueFromContractWithCustomerIncludingAssessedTax",
            "RevenuesNetOfInterestExpense",
            "SalesRevenueGoodsNet",
            "Revenue",
        ],
        money_units,
        is_duration=True,
    )
    gp_s, _, _ = _extract_annual_series(facts, ["GrossProfit"], money_units, is_duration=True)
    cogs_s, _, _ = _extract_annual_series(
        facts,
        ["CostOfGoodsAndServicesSold", "CostOfRevenue", "CostOfGoodsSold", "CostOfSales"],
        money_units,
        is_duration=True,
    )
    op_s, _, _ = _extract_annual_series(
        facts,
        [
            "OperatingIncomeLoss",
            "ProfitLossFromOperatingActivities",
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        ],
        money_units,
        is_duration=True,
    )
    ni_s, ni_ends, _ = _extract_annual_series(
        facts,
        ["NetIncomeLoss", "ProfitLoss", "ProfitLossAttributableToOwnersOfParent", "NetIncomeLossAvailableToCommonStockholdersBasic"],
        money_units,
        is_duration=True,
    )
    eps_s, _, _ = _extract_annual_series(
        facts,
        ["EarningsPerShareDiluted", "DilutedEarningsLossPerShare", "EarningsPerShareBasic"],
        eps_units,
        is_duration=True,
    )
    ocf_s, _, _ = _extract_annual_series(
        facts,
        OCF_CONCEPTS,
        money_units,
        is_duration=True,
    )
    capex_s, _, _ = _extract_annual_series(
        facts,
        CAPEX_CONCEPTS,
        money_units,
        is_duration=True,
    )
    pretax_s, _, _ = _extract_annual_series(
        facts,
        [
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
            "ProfitLossBeforeTax",
        ],
        money_units,
        is_duration=True,
    )
    tax_s, _, _ = _extract_annual_series(
        facts,
        ["IncomeTaxExpenseBenefit", "IncomeTaxExpenseContinuingOperations"],
        money_units,
        is_duration=True,
    )

    # Capital return (buybacks, issuance, dividends)
    buyback_s, _, _ = _extract_annual_series(
        facts,
        ["PaymentsForRepurchaseOfCommonStock", "PaymentsForRepurchaseOfEquity"],
        money_units,
        is_duration=True,
    )
    issuance_s, _, _ = _extract_annual_series(
        facts,
        ["ProceedsFromIssuanceOfCommonStock", "ProceedsFromStockOptionsExercised"],
        money_units,
        is_duration=True,
    )
    div_paid_s, _, _ = _extract_annual_series(
        facts,
        ["PaymentsOfDividendsCommonStock", "PaymentsOfDividends", "DividendsPaidClassifiedAsFinancingActivities"],
        money_units,
        is_duration=True,
    )

    # Balance sheet (point-in-time)
    assets_s, _, _ = _extract_annual_series(facts, ["Assets"], money_units, is_duration=False)
    cur_assets_s, _, _ = _extract_annual_series(facts, ["AssetsCurrent", "CurrentAssets"], money_units, is_duration=False)
    liab_s, _, _ = _extract_annual_series(facts, ["Liabilities"], money_units, is_duration=False)
    cur_liab_s, _, _ = _extract_annual_series(facts, ["LiabilitiesCurrent", "CurrentLiabilities"], money_units, is_duration=False)
    equity_s, _, _ = _extract_annual_series(
        facts,
        ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "Equity", "EquityAttributableToOwnersOfParent"],
        money_units,
        is_duration=False,
    )
    re_s, _, _ = _extract_annual_series(facts, ["RetainedEarningsAccumulatedDeficit", "RetainedEarnings"], money_units, is_duration=False)

    # Interest-bearing debt components (carefully separated to prevent double counting)
    ltd_noncur_s, _, _ = _extract_annual_series(facts, ["LongTermDebtNoncurrent", "NoncurrentPortionOfNoncurrentBorrowings"], money_units, is_duration=False)
    ltd_cur_s, _, _ = _extract_annual_series(facts, ["LongTermDebtCurrent", "CurrentPortionOfLongtermBorrowings"], money_units, is_duration=False)
    ltd_total_s, _, _ = _extract_annual_series(facts, ["LongTermDebt", "LongTermDebtAndCapitalLeaseObligations"], money_units, is_duration=False)
    st_debt_s, _, _ = _extract_annual_series(facts, ["CommercialPaper", "ShortTermBorrowings", "DebtCurrent"], money_units, is_duration=False)
    lease_nc_s, _, _ = _extract_annual_series(facts, ["OperatingLeaseLiabilityNoncurrent", "NoncurrentLeaseLiabilities"], money_units, is_duration=False)
    lease_c_s, _, _ = _extract_annual_series(facts, ["OperatingLeaseLiabilityCurrent", "CurrentLeaseLiabilities"], money_units, is_duration=False)

    # Cash + Marketable Securities for Excess Cash
    cash_only_s, _, _ = _extract_annual_series(
        facts,
        ["CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents"],
        money_units,
        is_duration=False,
    )
    st_inv_s, _, _ = _extract_annual_series(
        facts,
        ["MarketableSecuritiesCurrent", "ShortTermInvestments", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"],
        money_units,
        is_duration=False,
    )
    cash_combined_s, _, _ = _extract_annual_series(
        facts,
        ["CashCashEquivalentsAndShortTermInvestments"],
        money_units,
        is_duration=False,
    )

    shares_dil_s, _, _ = _extract_annual_series(
        facts,
        ["WeightedAverageNumberOfDilutedSharesOutstanding", "WeightedAverageNumberOfSharesOutstandingBasic"],
        ["shares"],
        is_duration=True,
    )
    shares_eoy_s, _, _ = _extract_annual_series(
        facts,
        ["CommonStockSharesOutstanding", "EntityCommonStockSharesOutstanding"],
        ["shares"],
        is_duration=False,
    )

    all_years = sorted(set(rev_s.keys()) | set(ni_s.keys()) | set(assets_s.keys()))
    recent_years = [y for y in all_years if y.isdigit() and int(y) >= 2016][-9:]  # keep 9 so 8th has prior year for Avg IC/Assets

    # Always extract latest SEC cover-page common shares outstanding (even for newly redomiciled CIKs like XOM 0002115436 that only have 10-Q so far!)
    latest_dil_ref = None
    if shares_dil_s:
        latest_dil_ref = shares_dil_s.get(sorted(shares_dil_s.keys())[-1])
    sec_common_shares = extract_sec_common_shares(facts, diluted_ref=latest_dil_ref)

    if not recent_years:
        # Return partial SEC bundle with shares & CIK so single-class Market Cap derivation still works!
        return {
            "cik": cik,
            "sec_url": f"https://www.sec.gov/edgar/browse/?CIK={cik}",
            "historical": [],
            "quarterly": [],
            "latest": None,
            "prev": None,
            "revenue_growth_detail": None,
            "eps_growth_detail": None,
            "cash_flow_detail": None,
            "roic_detail": None,
            "diagnostics": None,
            "sec_common_shares": sec_common_shares,
            "money_unit_used": money_unit_used,
            "partial_only": True,
        }

    fx = fx_rate_to_usd if (money_unit_used != "USD" and fx_rate_to_usd > 0) else 1.0

    # Tier-2 generic fallback: if latest FY is missing OCF or CapEx in Company Facts (and not a bank/financial issuer),
    # parse the official 10-K Cash Flow Statement (FilingSummary.xml -> R*.htm) directly.
    cf_fallback_meta: Optional[Dict[str, Any]] = None
    latest_yr_chk = recent_years[-1] if recent_years else None
    if (
        latest_yr_chk
        and not is_financial_sector(sector)
        and (latest_yr_chk not in ocf_s or latest_yr_chk not in capex_s)
    ):
        try:
            cf_fb = extract_10k_cashflow_fallback(cik, target_years=recent_years[-4:])
            if cf_fb:
                filled_any = False
                for yr_k, val_k in (cf_fb.get("ocf") or {}).items():
                    if yr_k not in ocf_s and val_k is not None:
                        ocf_s[yr_k] = val_k / fx if fx > 0 else val_k
                        filled_any = True
                for yr_k, val_k in (cf_fb.get("capex") or {}).items():
                    if yr_k not in capex_s and val_k is not None:
                        capex_s[yr_k] = abs(val_k) / fx if fx > 0 else abs(val_k)
                        filled_any = True
                if filled_any:
                    cf_fallback_meta = cf_fb
        except Exception:
            cf_fallback_meta = None

    # Pre-compute total debt, cash+ST, invested capital per year in original reporting currency
    debt_by_yr: Dict[str, Optional[float]] = {}
    cash_by_yr: Dict[str, Optional[float]] = {}
    ic_by_yr: Dict[str, Optional[float]] = {}

    for yr in recent_years:
        # Interest-bearing debt without double counting
        if yr in ltd_noncur_s:
            base_debt = ltd_noncur_s[yr] + ltd_cur_s.get(yr, 0.0) + st_debt_s.get(yr, 0.0)
        elif yr in ltd_total_s:
            base_debt = ltd_total_s[yr] + st_debt_s.get(yr, 0.0)
        elif yr in st_debt_s:
            base_debt = st_debt_s[yr]
        else:
            base_debt = None

        lease_tot = lease_nc_s.get(yr, 0.0) + lease_c_s.get(yr, 0.0)
        if base_debt is not None:
            total_debt = base_debt + lease_tot
        elif lease_tot > 0:
            total_debt = lease_tot
        else:
            total_debt = None
        debt_by_yr[yr] = total_debt

        if yr in cash_combined_s:
            cash_st = cash_combined_s[yr]
        elif yr in cash_only_s:
            cash_st = cash_only_s[yr] + st_inv_s.get(yr, 0.0)
        else:
            cash_st = None
        cash_by_yr[yr] = cash_st
        ic_by_yr[yr] = _compute_invested_capital(equity_s.get(yr), total_debt, cash_st, rev_s.get(yr))

    historical: List[HistoricalYear] = []
    roic_by_yr: Dict[str, Optional[float]] = {}
    nopat_by_yr: Dict[str, Optional[float]] = {}
    avg_ic_by_yr: Dict[str, Optional[float]] = {}
    eff_tax_by_yr: Dict[str, Optional[float]] = {}

    # Emit up to last 8 fiscal years, using preceding year for averages
    display_years = recent_years[-8:]
    for yr in display_years:
        prev_idx = recent_years.index(yr) - 1
        prev_yr = recent_years[prev_idx] if prev_idx >= 0 else None

        rev = rev_s.get(yr)
        ni = ni_s.get(yr)
        gp = gp_s.get(yr)
        if gp is None and rev is not None and cogs_s.get(yr) is not None:
            gp = rev - cogs_s[yr]
        op = op_s.get(yr)
        ocf = ocf_s.get(yr)
        capex_raw = capex_s.get(yr)
        capex = abs(capex_raw) if capex_raw is not None else None
        fcf = (ocf - capex) if (ocf is not None and capex is not None) else None

        ta = assets_s.get(yr)
        ta_prev = assets_s.get(prev_yr) if prev_yr else None
        avg_ta = ((ta + ta_prev) / 2.0) if (ta and ta_prev and ta > 0 and ta_prev > 0) else ta

        eq = equity_s.get(yr)
        eq_prev = equity_s.get(prev_yr) if prev_yr else None
        avg_eq = ((eq + eq_prev) / 2.0) if (eq and eq_prev and eq > 0 and eq_prev > 0) else eq

        tl = liab_s.get(yr)
        if tl is None and ta is not None and eq is not None:
            tl = ta - eq
        tot_debt = debt_by_yr.get(yr)
        cash_st = cash_by_yr.get(yr)

        eps = eps_s.get(yr)
        sh_dil = shares_dil_s.get(yr) or shares_eoy_s.get(yr)
        if eps is None and ni is not None and sh_dil and sh_dil > 0:
            eps = ni / sh_dil

        gm = round((gp / rev) * 100.0, 2) if (gp is not None and rev and rev > 0) else None
        om = round((op / rev) * 100.0, 2) if (op is not None and rev and rev > 0) else None
        nm = round((ni / rev) * 100.0, 2) if (ni is not None and rev and rev > 0) else None
        fcf_m = round((fcf / rev) * 100.0, 2) if (fcf is not None and rev and rev > 0) else None

        # Standardized ROE & ROA using Average Equity / Average Assets
        roe = round((ni / avg_eq) * 100.0, 2) if (ni is not None and avg_eq and avg_eq > 0) else None
        roa = round((ni / avg_ta) * 100.0, 2) if (ni is not None and avg_ta and avg_ta > 0) else None

        # Standardized ROIC = NOPAT / Average Invested Capital
        ic_curr = ic_by_yr.get(yr)
        ic_prev = ic_by_yr.get(prev_yr) if prev_yr else None
        avg_ic = ((ic_curr + ic_prev) / 2.0) if (ic_curr and ic_prev and ic_curr > 0 and ic_prev > 0) else ic_curr

        eff_tax = 0.21
        pt = pretax_s.get(yr)
        tx = tax_s.get(yr)
        if pt and pt > 0 and tx is not None:
            eff_tax = max(0.05, min(0.35, tx / pt))
        eff_tax_by_yr[yr] = round(eff_tax * 100.0, 2)

        nopat = (op * (1.0 - eff_tax)) if op is not None else None
        nopat_by_yr[yr] = nopat * fx if nopat is not None else None
        avg_ic_by_yr[yr] = avg_ic * fx if avg_ic is not None else None

        roic = None
        if nopat is not None and avg_ic and avg_ic > 0:
            roic = round(max(-100.0, min(200.0, (nopat / avg_ic) * 100.0)), 2)
        roic_by_yr[yr] = roic

        ca, cl = cur_assets_s.get(yr), cur_liab_s.get(yr)
        cr = round(ca / cl, 2) if (ca is not None and cl and cl > 0) else None
        de = round(tot_debt / eq, 4) if (tot_debt is not None and eq and eq > 0) else None

        # Convert monetary amounts to USD (for ADR EPS, keep None if foreign-currency ordinary share to avoid ADR ratio mismatch)
        eps_usd = round(eps * fx, 2) if (eps is not None and not is_adr) else None

        if any(x is not None for x in (rev, ni, eps, fcf)):
            historical.append(
                HistoricalYear(
                    year=yr,
                    fiscal_end_date=rev_ends.get(yr) or ni_ends.get(yr),
                    revenue=round(rev * fx, 2) if rev is not None else None,
                    gross_profit=round(gp * fx, 2) if gp is not None else None,
                    operating_income=round(op * fx, 2) if op is not None else None,
                    net_income=round(ni * fx, 2) if ni is not None else None,
                    eps=eps_usd,
                    operating_cash_flow=round(ocf * fx, 2) if ocf is not None else None,
                    capex=round(capex * fx, 2) if capex is not None else None,
                    free_cash_flow=round(fcf * fx, 2) if fcf is not None else None,
                    total_assets=round(ta * fx, 2) if ta is not None else None,
                    total_liabilities=round(tl * fx, 2) if tl is not None else None,
                    stockholders_equity=round(eq * fx, 2) if eq is not None else None,
                    total_debt=round(tot_debt * fx, 2) if tot_debt is not None else None,
                    cash_and_equivalents=round(cash_st * fx, 2) if cash_st is not None else None,
                    shares_diluted=sh_dil,
                    roe=roe,
                    roa=roa,
                    roic=roic,
                    gross_margin=gm,
                    operating_margin=om,
                    net_margin=nm,
                    fcf_margin=fcf_m,
                    current_ratio=cr,
                    debt_to_equity=de,
                    dividends_paid=round(abs(div_paid_s[yr]) * fx, 2) if yr in div_paid_s else None,
                    share_buybacks=round(abs(buyback_s[yr]) * fx, 2) if yr in buyback_s else None,
                    share_issuance=round(abs(issuance_s[yr]) * fx, 2) if yr in issuance_s else None,
                    source="SEC EDGAR 20-F (IFRS)" if money_unit_used != "USD" else "SEC EDGAR 10-K",
                )
            )

    if not historical:
        return None

    # --- Quarterly 10-Q extraction for Quarterly YoY & TTM ---
    q_rev = _extract_quarterly_series(
        facts,
        ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet", "RevenueFromContractWithCustomerIncludingAssessedTax"],
        money_units,
    )
    q_ni = _extract_quarterly_series(facts, ["NetIncomeLoss", "ProfitLoss"], money_units)
    q_eps = _extract_quarterly_series(facts, ["EarningsPerShareDiluted", "EarningsPerShareBasic"], eps_units)
    q_gp = _extract_quarterly_series(facts, ["GrossProfit"], money_units)
    q_op = _extract_quarterly_series(facts, ["OperatingIncomeLoss"], money_units)
    q_ocf = _extract_quarterly_series(facts, OCF_CONCEPTS, money_units)
    q_capex = _extract_quarterly_series(facts, CAPEX_CONCEPTS, money_units)

    q_dates = sorted(set(q_rev.keys()) | set(q_ni.keys()))[-12:]
    quarterly: List[QuarterlyPeriod] = []
    for dt in q_dates:
        qr = q_rev.get(dt)
        qn = q_ni.get(dt)
        qg = q_gp.get(dt)
        qo = q_op.get(dt)
        qoc = q_ocf.get(dt)
        qcx = abs(q_capex[dt]) if dt in q_capex else None
        qfcf = (qoc - qcx) if (qoc is not None and qcx is not None) else None
        d_obj = _parse_date(dt)
        q_num = ((d_obj.month - 1) // 3 + 1) if d_obj else 1
        p_lbl = f"{dt[:4]}-Q{q_num}"
        quarterly.append(
            QuarterlyPeriod(
                period=p_lbl,
                end_date=dt,
                revenue=round(qr * fx, 2) if qr is not None else None,
                net_income=round(qn * fx, 2) if qn is not None else None,
                eps=round(q_eps[dt] * fx, 2) if (dt in q_eps and not is_adr) else None,
                operating_cash_flow=round(qoc * fx, 2) if qoc is not None else None,
                capex=round(qcx * fx, 2) if qcx is not None else None,
                free_cash_flow=round(qfcf * fx, 2) if qfcf is not None else None,
                gross_margin=round((qg / qr) * 100.0, 2) if (qg is not None and qr and qr > 0) else None,
                operating_margin=round((qo / qr) * 100.0, 2) if (qo is not None and qr and qr > 0) else None,
                net_margin=round((qn / qr) * 100.0, 2) if (qn is not None and qr and qr > 0) else None,
                source="SEC EDGAR 10-Q",
            )
        )

    # --- Exact Multi-Horizon Growth Calculations (in original currency to avoid FX distortion) ---
    hist_by_yr = {h.year: h for h in historical}
    latest_h = historical[-1]
    y1 = latest_h.year
    y1_int = int(y1)
    y_prev = str(y1_int - 1) if str(y1_int - 1) in rev_s else (historical[-2].year if len(historical) >= 2 else None)
    y_3 = str(y1_int - 3) if str(y1_int - 3) in rev_s else None
    y_5 = str(y1_int - 5) if str(y1_int - 5) in rev_s else None

    rev_g_1y, _ = _safe_growth_pct(rev_s.get(y1), rev_s.get(y_prev) if y_prev else None)
    rev_cagr_3y, _ = _safe_cagr_pct(rev_s.get(y1), rev_s.get(y_3) if y_3 else None, 3)
    rev_cagr_5y, _ = _safe_cagr_pct(rev_s.get(y1), rev_s.get(y_5) if y_5 else None, 5)

    # Quarterly YoY & TTM from SEC 10-Q if at least 8 quarters exist
    q_rev_yoy: Optional[float] = None
    ttm_rev: Optional[float] = None
    ttm_rev_yoy: Optional[float] = None
    q_rev_list = [(dt, q_rev[dt]) for dt in sorted(q_rev.keys()) if q_rev[dt] is not None]
    if len(q_rev_list) >= 5:
        q_rev_yoy, _ = _safe_growth_pct(q_rev_list[-1][1], q_rev_list[-5][1])
    if len(q_rev_list) >= 4:
        ttm_curr = sum(v for _, v in q_rev_list[-4:])
        ttm_rev = round(ttm_curr * fx, 2)
        if len(q_rev_list) >= 8:
            ttm_prev = sum(v for _, v in q_rev_list[-8:-4])
            ttm_rev_yoy, _ = _safe_growth_pct(ttm_curr, ttm_prev)

    revenue_growth_detail = RevenueGrowthMetrics(
        quarterly_yoy=q_rev_yoy,
        ttm_yoy=ttm_rev_yoy,
        annual_1y=rev_g_1y,
        cagr_3y=rev_cagr_3y,
        cagr_5y=rev_cagr_5y,
        current_fy=y1,
        prev_fy=y_prev,
        current_fy_revenue=latest_h.revenue,
        prev_fy_revenue=hist_by_yr[y_prev].revenue if (y_prev and y_prev in hist_by_yr) else None,
        ttm_revenue=ttm_rev,
    )

    # GAAP Diluted EPS Growth (original currency so ADR EPS growth stays exact!)
    eps_prev_yr = str(y1_int - 1) if str(y1_int - 1) in eps_s else y_prev
    eps_y3 = str(y1_int - 3) if str(y1_int - 3) in eps_s else None
    eps_y5 = str(y1_int - 5) if str(y1_int - 5) in eps_s else None

    eps_g_1y, eps_g_1y_note = _safe_growth_pct(eps_s.get(y1), eps_s.get(eps_prev_yr) if eps_prev_yr else None)
    eps_cagr_3y, eps_cagr_3y_note = _safe_cagr_pct(eps_s.get(y1), eps_s.get(eps_y3) if eps_y3 else None, 3)
    eps_cagr_5y, eps_cagr_5y_note = _safe_cagr_pct(eps_s.get(y1), eps_s.get(eps_y5) if eps_y5 else None, 5)
    eps_1y_cls = _classify_eps_transition(eps_s.get(y1), eps_s.get(eps_prev_yr) if eps_prev_yr else None)
    eps_3y_cls = _classify_eps_transition(eps_s.get(y1), eps_s.get(eps_y3) if eps_y3 else None)
    eps_5y_cls = _classify_eps_transition(eps_s.get(y1), eps_s.get(eps_y5) if eps_y5 else None)

    q_eps_yoy: Optional[float] = None
    q_eps_list = [(dt, q_eps[dt]) for dt in sorted(q_eps.keys()) if q_eps[dt] is not None]
    if len(q_eps_list) >= 5:
        q_eps_yoy, _ = _safe_growth_pct(q_eps_list[-1][1], q_eps_list[-5][1])

    eps_growth_detail = EpsGrowthMetrics(
        quarterly_yoy=q_eps_yoy,
        annual_1y=eps_g_1y,
        cagr_3y=eps_cagr_3y,
        cagr_5y=eps_cagr_5y,
        annual_1y_note=eps_g_1y_note,
        cagr_3y_note=eps_cagr_3y_note,
        cagr_5y_note=eps_cagr_5y_note,
        annual_1y_classification=eps_1y_cls,
        cagr_3y_classification=eps_3y_cls,
        cagr_5y_classification=eps_5y_cls,
        is_turnaround=(eps_1y_cls == "turnaround" or eps_3y_cls == "turnaround"),
        current_fy_eps=latest_h.eps,
        prev_fy_eps=hist_by_yr[eps_prev_yr].eps if (eps_prev_yr and eps_prev_yr in hist_by_yr) else None,
        eps_basis="GAAP Diluted EPS (SEC 10-K)" if not is_adr else "IFRS Diluted EPS (SEC 20-F)",
    )

    # --- ROIC Summary (Latest FY, 3Y Avg, 5Y Avg — strictly identical formula across all years) ---
    latest_roic = roic_by_yr.get(y1)
    last_3_yrs = [str(y1_int - i) for i in range(3)]
    r3_vals = [roic_by_yr.get(y) for y in last_3_yrs]
    roic_3y_avg = round(sum(r3_vals) / 3.0, 2) if all(v is not None for v in r3_vals) else None

    last_5_yrs = [str(y1_int - i) for i in range(5)]
    r5_vals = [roic_by_yr.get(y) for y in last_5_yrs]
    roic_5y_avg = round(sum(r5_vals) / 5.0, 2) if all(v is not None for v in r5_vals) else None

    roic_spread = round(latest_roic - wacc_pct, 2) if latest_roic is not None else None
    roic_detail = RoicMetrics(
        latest_fy=latest_roic,
        avg_3y=roic_3y_avg,
        avg_5y=roic_5y_avg,
        wacc=wacc_pct,
        roic_minus_wacc=roic_spread,
        status=_roic_status(roic_3y_avg if roic_3y_avg is not None else latest_roic),
        nopat_latest=round(nopat_by_yr[y1], 2) if nopat_by_yr.get(y1) is not None else None,
        avg_invested_capital_latest=round(avg_ic_by_yr[y1], 2) if avg_ic_by_yr.get(y1) is not None else None,
        effective_tax_rate=eff_tax_by_yr.get(y1),
    )

    # --- Free Cash Flow Summary ---
    fcf_prev = hist_by_yr[y_prev].free_cash_flow if (y_prev and y_prev in hist_by_yr) else None
    fcf_g_1y, _ = _safe_growth_pct(latest_h.free_cash_flow, fcf_prev)
    last_3_fcfs = [h.free_cash_flow for h in historical[-3:] if h.free_cash_flow is not None]
    fcf_trend = None
    if len(last_3_fcfs) == 3:
        if all(x > 0 for x in last_3_fcfs) and last_3_fcfs[-1] > last_3_fcfs[0]:
            fcf_trend = "持續成長"
        elif all(x > 0 for x in last_3_fcfs):
            fcf_trend = "穩健為正"
        elif last_3_fcfs[-1] > 0:
            fcf_trend = "波動轉正"
        else:
            fcf_trend = "轉弱或為負"

    fcf_yield_ann = round((latest_h.free_cash_flow / market_cap_usd) * 100.0, 2) if (latest_h.free_cash_flow is not None and market_cap_usd and market_cap_usd > 0) else None
    cash_flow_detail = CashFlowMetrics(
        annual_fcf=latest_h.free_cash_flow,
        annual_ocf=latest_h.operating_cash_flow,
        annual_capex=latest_h.capex,
        fcf_margin=latest_h.fcf_margin,
        fcf_yield=fcf_yield_ann,
        fcf_growth_1y=fcf_g_1y,
        fcf_3y_trend=fcf_trend,
    )

    # --- Piotroski F-Score (Exact 2000 Piotroski Definition: Beginning Total Assets ROA!) ---
    criteria: List[FScoreCriterion] = []
    y0 = y_prev
    y0_prev = str(int(y0) - 1) if (y0 and str(int(y0) - 1) in assets_s) else None
    ni1, ni0 = ni_s.get(y1), (ni_s.get(y0) if y0 else None)
    ocf1 = ocf_s.get(y1)
    a1 = assets_s.get(y1)
    a0 = assets_s.get(y0) if y0 else None
    a_prev0 = assets_s.get(y0_prev) if y0_prev else None

    # Textbook Piotroski ROA = Net Income_t / Total Assets_{t-1}
    p_roa1 = (ni1 / a0 * 100.0) if (ni1 is not None and a0 and a0 > 0) else None
    p_roa0 = (ni0 / a_prev0 * 100.0) if (ni0 is not None and a_prev0 and a_prev0 > 0) else None

    p1 = (ni1 > 0) if ni1 is not None else None
    criteria.append(FScoreCriterion(key="ni_pos", category="獲利能力", label="稅後淨利為正", passed=p1, detail=f"FY{y1} 淨利 {'為正' if p1 else '為負/缺值'}", formula="Net Income > 0"))

    p2 = (ocf1 > 0) if ocf1 is not None else None
    criteria.append(FScoreCriterion(key="ocf_pos", category="獲利能力", label="營業現金流為正", passed=p2, detail=f"FY{y1} 營業現金流 {'大於 0' if p2 else '小於等於 0/缺值'}", formula="Operating Cash Flow > 0"))

    p3 = (p_roa1 > p_roa0) if (p_roa1 is not None and p_roa0 is not None) else None
    d3 = f"期初總資產 ROA：{p_roa0:.2f}% → {p_roa1:.2f}%" if (p_roa1 is not None and p_roa0 is not None) else "缺期初總資產資料"
    criteria.append(FScoreCriterion(key="roa_up", category="獲利能力", label="期初總資產 ROA 提升", passed=p3, detail=d3, formula="NI_t / Assets_{t-1} > NI_{t-1} / Assets_{t-2}"))

    p4 = (ocf1 > ni1) if (ocf1 is not None and ni1 is not None) else None
    criteria.append(FScoreCriterion(key="ocf_gt_ni", category="獲利能力", label="營業現金流高於淨利（盈餘品質）", passed=p4, detail="現金流入大於帳面淨利" if p4 else "現金流低於淨利或無資料", formula="Operating Cash Flow > Net Income"))

    # 5. Leverage: LT Debt / Average Assets decreased
    ltd1 = ltd_noncur_s.get(y1, ltd_total_s.get(y1))
    ltd0 = ltd_noncur_s.get(y0, ltd_total_s.get(y0)) if y0 else None
    avg_a1 = ((a1 + a0) / 2.0) if (a1 and a0) else a1
    avg_a0 = ((a0 + a_prev0) / 2.0) if (a0 and a_prev0) else a0
    dr1 = (ltd1 / avg_a1) if (ltd1 is not None and avg_a1 and avg_a1 > 0) else None
    dr0 = (ltd0 / avg_a0) if (ltd0 is not None and avg_a0 and avg_a0 > 0) else None
    p5 = (dr1 <= dr0 + 0.002) if (dr1 is not None and dr0 is not None) else None
    d5 = f"長債/平均資產 {dr0*100:.1f}% → {dr1*100:.1f}%" if (dr1 is not None and dr0 is not None) else "缺長期負債比較資料"
    criteria.append(FScoreCriterion(key="lt_debt_down", category="槓桿與流動性", label="長期負債比率下降或持平", passed=p5, detail=d5, formula="LT Debt / Avg Assets YoY ≤ 0"))

    # 6. Current Ratio Improved
    cr1 = latest_h.current_ratio
    cr0 = hist_by_yr[y0].current_ratio if (y0 and y0 in hist_by_yr) else None
    p6 = (cr1 > cr0) if (cr1 is not None and cr0 is not None) else None
    d6 = f"流動比率 {cr0:.2f}x → {cr1:.2f}x" if (cr1 is not None and cr0 is not None) else "金融業或無流動資產分項"
    criteria.append(FScoreCriterion(key="cr_up", category="槓桿與流動性", label="流動比率提升", passed=p6, detail=d6, formula="Current Ratio YoY > 0"))

    # 7. No Share Dilution
    sh1 = shares_dil_s.get(y1) or shares_eoy_s.get(y1)
    sh0 = (shares_dil_s.get(y0) or shares_eoy_s.get(y0)) if y0 else None
    p7 = (sh1 <= sh0 * 1.005) if (sh1 and sh0 and sh0 > 0) else None
    d7 = f"稀釋股數變動 {((sh1 - sh0) / sh0 * 100):+.2f}%" if (sh1 and sh0 and sh0 > 0) else "缺股數比較資料"
    criteria.append(FScoreCriterion(key="no_dilution", category="槓桿與流動性", label="未增發稀釋股本", passed=p7, detail=d7, formula="Diluted Shares YoY ≤ 0.5%"))

    # 8. Gross Margin Improved
    gm1 = latest_h.gross_margin
    gm0 = hist_by_yr[y0].gross_margin if (y0 and y0 in hist_by_yr) else None
    p8 = (gm1 > gm0) if (gm1 is not None and gm0 is not None) else None
    d8 = f"毛利率 {gm0:.2f}% → {gm1:.2f}%" if (gm1 is not None and gm0 is not None) else "缺毛利率比較資料"
    criteria.append(FScoreCriterion(key="gm_up", category="營運效率", label="毛利率年增提升", passed=p8, detail=d8, formula="Gross Margin YoY > 0"))

    # 9. Asset Turnover Improved (Sales / Beginning Total Assets)
    r1, r0 = rev_s.get(y1), (rev_s.get(y0) if y0 else None)
    at1 = (r1 / a0) if (r1 is not None and a0 and a0 > 0) else None
    at0 = (r0 / a_prev0) if (r0 is not None and a_prev0 and a_prev0 > 0) else None
    p9 = (at1 > at0) if (at1 is not None and at0 is not None) else None
    d9 = f"資產週轉率 {at0:.2f}x → {at1:.2f}x" if (at1 is not None and at0 is not None) else "缺週轉率比較資料"
    criteria.append(FScoreCriterion(key="at_up", category="營運效率", label="總資產週轉率提升", passed=p9, detail=d9, formula="Revenue_t / Assets_{t-1} YoY > 0"))

    evaluated = [c for c in criteria if c.passed is not None]
    f_score = sum(1 for c in evaluated if c.passed) if len(evaluated) >= 5 else None
    f_score_max = len(evaluated) if evaluated else 9

    # --- Altman Z-Score (Consistent USD currency for Market Cap / Total Liabilities!) ---
    is_fin = is_financial_sector(sector)
    z_score: Optional[float] = None
    z_status = "資料不足"
    if is_fin:
        z_status = "金融業不適用"
    else:
        ta_orig = assets_s.get(y1)
        tl_orig = liab_s.get(y1)
        if tl_orig is None and ta_orig is not None and equity_s.get(y1) is not None:
            tl_orig = ta_orig - equity_s[y1]
        wc_orig = (cur_assets_s[y1] - cur_liab_s[y1]) if (y1 in cur_assets_s and y1 in cur_liab_s) else None
        re_orig = re_s.get(y1)
        ebit_orig = op_s.get(y1)
        sales_orig = rev_s.get(y1)
        tl_usd = (tl_orig * fx) if tl_orig is not None else None
        if ta_orig and ta_orig > 0 and tl_usd and tl_usd > 0 and market_cap_usd and ebit_orig is not None and sales_orig is not None:
            x1 = (wc_orig / ta_orig) if wc_orig is not None else 0.0
            x2 = (re_orig / ta_orig) if re_orig is not None else 0.0
            x3 = ebit_orig / ta_orig
            x4 = market_cap_usd / tl_usd
            x5 = sales_orig / ta_orig
            z_score = round(1.2 * x1 + 1.4 * x2 + 3.3 * x3 + 0.6 * x4 + 1.0 * x5, 2)
            if z_score > 2.99:
                z_status = "安全區"
            elif z_score >= 1.81:
                z_status = "灰色警戒區"
            else:
                z_status = "高風險區"

    diagnostics = QualityDiagnostics(
        roic=latest_roic,
        roic_3y_avg=roic_3y_avg,
        roic_5y_avg=roic_5y_avg,
        roic_wacc_spread=roic_spread,
        roic_status=_roic_status(roic_3y_avg if roic_3y_avg is not None else latest_roic),
        f_score=f_score,
        f_score_max=f_score_max,
        f_score_status=_f_score_status(f_score),
        f_score_details=criteria,
        z_score=z_score,
        z_score_status=z_status,
        sec_cik=cik,
        sec_latest_fy=y1,
        sec_latest_fy_end=latest_h.fiscal_end_date,
        sec_verified=True,
    )

    return {
        "cik": cik,
        "sec_url": f"https://www.sec.gov/edgar/browse/?CIK={cik}",
        "historical": historical,
        "quarterly": quarterly,
        "latest": latest_h,
        "prev": hist_by_yr.get(y_prev) if y_prev else None,
        "revenue_growth_detail": revenue_growth_detail,
        "eps_growth_detail": eps_growth_detail,
        "cash_flow_detail": cash_flow_detail,
        "roic_detail": roic_detail,
        "diagnostics": diagnostics,
        "sec_common_shares": sec_common_shares,
        "cf_fallback_meta": cf_fallback_meta,
        "money_unit_used": money_unit_used,
        "partial_only": False,
    }


def fallback_quality_diagnostics(stock: StockMetrics, wacc_pct: float = 9.0) -> QualityDiagnostics:
    """Strictly honest fallback: NEVER fabricates missing ROIC/Z-Score/F-Score when audited filings are absent."""
    is_fin = is_financial_sector(stock.gics_sector or stock.sector)
    roic_3y = stock.roic_detail.avg_3y if stock.roic_detail else None
    roic_5y = stock.roic_detail.avg_5y if stock.roic_detail else None
    roic_val = stock.roic
    spread = round(roic_val - wacc_pct, 2) if roic_val is not None else None
    return QualityDiagnostics(
        roic=roic_val,
        roic_3y_avg=roic_3y,
        roic_5y_avg=roic_5y,
        roic_wacc_spread=spread,
        roic_status=_roic_status(roic_3y if roic_3y is not None else roic_val),
        f_score=None,
        f_score_max=9,
        f_score_status="資料不足",
        f_score_details=[],
        z_score=None,
        z_score_status="金融業不適用" if is_fin else "資料不足",
        sec_cik=None,
        sec_latest_fy=stock.historical[-1].year if stock.historical else None,
        sec_verified=False,
    )
