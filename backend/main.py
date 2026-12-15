from __future__ import annotations

import csv
import io
import json
import os
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
import yfinance as yf
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from . import consensus_store, importer
from .ai_research import generate_ai_research_suggestion
from .fundamental_monitor import (
    build_biweekly_research_report,
    canonical_company_key,
    compute_fundamental_changes,
    deduplicate_company_rankings,
    detect_fundamental_red_flags,
    render_biweekly_report_markdown,
)
from .gics import GICS_SECTORS, GICS_ZH, normalize_gics_sector
from .lawrence_score import LAWRENCE_CONFIG, LAWRENCE_VERSION, _detect_eps_turnaround, _resolve_unified_annual_fcf, compute_lawrence_score
from .market_data import _bump_data_version, _normalize_symbol, get_stock, get_sync_state, get_universe, refresh_universe
from .models import (
    AnalystRevisionData,
    DCFRequest,
    DataQualitySummary,
    ResearchNoteUpdate,
    SavedFilterCreate,
    ScreenerFilter,
    StockAnalysis,
    StockMetrics,
    WatchlistItemCreate,
    WatchlistItemUpdate,
)
from .scoring import ALPHALENS_SCORE_VERSION, PILLAR_WEIGHTS, compute_fundamental_score
from .sec_edgar import fallback_quality_diagnostics
from .storage import (
    delete_saved_filter,
    export_full_db_backup,
    get_ai_suggestion,
    get_import_job,
    get_meta,
    get_private_research_link,
    get_research_note,
    get_storage_info,
    get_table_row_counts,
    get_update_logs,
    init_db,
    list_all_ai_suggestions,
    list_all_research_notes,
    list_biweekly_cycles,
    list_import_jobs,
    list_saved_filters,
    list_watchlist,
    load_cached_stock,
    load_cycle_snapshots,
    load_universe_registry,
    remove_watchlist,
    restore_full_db_backup,
    save_ai_suggestion,
    save_biweekly_cycle,
    save_custom_filter,
    save_stock_cache,
    set_meta,
    update_ai_suggestion_status,
    update_watchlist_item,
    upsert_research_note,
    upsert_watchlist,
    verify_persistence_roundtrip,
)
from .valuation import compute_valuation

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

app = FastAPI(
    title="AlphaLens 美股基本面分析與選股平台 API v2.2",
    version="2.2.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def no_cache_static_assets(request, call_next):
    resp = await call_next(request)
    p = request.url.path
    if p == "/" or p.startswith("/static/js/") or p.endswith(".css") or p == "/sw.js":
        resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp


@app.on_event("startup")
def on_startup() -> None:
    init_db()


def _compute_sector_medians(stocks: List[StockMetrics]) -> Dict[str, Dict[str, Optional[float]]]:
    by_sec: Dict[str, List[StockMetrics]] = {}
    for s in stocks:
        sec = normalize_gics_sector(s.gics_sector or s.sector)
        by_sec.setdefault(sec, []).append(s)

    medians: Dict[str, Dict[str, Optional[float]]] = {}
    for sec, group in by_sec.items():
        def med(vals: List[float]) -> Optional[float]:
            clean = [v for v in vals if v is not None and v > 0]
            return round(statistics.median(clean), 2) if len(clean) >= 2 else None

        medians[sec] = {
            "pe_ratio": med([x.pe_ratio for x in group if x.pe_ratio is not None]),
            "forward_pe": med([x.forward_pe for x in group if x.forward_pe is not None]),
            "ev_ebitda": med([x.ev_ebitda for x in group if x.ev_ebitda is not None]),
            "roic": med([x.roic for x in group if x.roic is not None]),
            "gross_margin": med([x.gross_margin for x in group if x.gross_margin is not None]),
            "count": len(group),
        }
    return medians


def _analyze(
    stock: StockMetrics,
    dcf_params: Optional[DCFRequest] = None,
    sector_medians: Optional[Dict[str, Optional[float]]] = None,
    research_note: Optional[Dict[str, Any]] = None,
    revision_window: str = "30d",
) -> StockAnalysis:
    stock = stock.model_copy(deep=True)
    stock.gics_sector = normalize_gics_sector(stock.gics_sector or stock.sector)
    stock.sector = stock.gics_sector

    # P0-5: Strictly unify Annual FCF (OCF - CapEx) even for previously cached records
    unified_fcf = _resolve_unified_annual_fcf(stock)
    if unified_fcf is not None:
        stock.free_cash_flow = unified_fcf
        if stock.cash_flow_detail:
            stock.cash_flow_detail.annual_fcf = unified_fcf
            stock.cash_flow_detail.fcf_basis = "年度標準 FCF (OCF − CapEx)"
            if stock.market_cap and stock.market_cap > 0:
                stock.cash_flow_detail.fcf_yield = round((unified_fcf / stock.market_cap) * 100.0, 2)
                stock.fcf_yield = stock.cash_flow_detail.fcf_yield

    # P0-1: Hydrate EPS Turnaround classification on cached records too
    t_1y, t_3y = _detect_eps_turnaround(stock)
    if stock.eps_growth_detail:
        if t_1y:
            stock.eps_growth_detail.annual_1y_classification = "turnaround"
            stock.eps_growth_detail.annual_1y_note = "Turnaround（虧轉盈）"
            stock.eps_growth_detail.is_turnaround = True
        if t_3y:
            stock.eps_growth_detail.cagr_3y_classification = "turnaround"
            stock.eps_growth_detail.cagr_3y_note = "Turnaround（基期虧損，虧轉盈）"
            stock.eps_growth_detail.is_turnaround = True

    valuation = compute_valuation(stock, dcf_params)
    wacc = float(valuation.assumptions.get("discount_rate", 9.0))
    quality = stock.quality if stock.quality is not None else fallback_quality_diagnostics(stock, wacc_pct=wacc)
    stock.quality = quality
    score = compute_fundamental_score(stock)

    if research_note is None:
        research_note = get_research_note(stock.ticker)

    lawrence = compute_lawrence_score(
        stock=stock,
        valuation=valuation,
        sector_medians=sector_medians,
        research_note=research_note,
        revision_window=revision_window,
    )

    dq = stock.data_quality.model_copy(deep=True) if stock.data_quality is not None else DataQualitySummary(
        completeness_pct=35.0 if stock.historical else 15.0,
        recheck_count=1,
        overall_status="recheck",
        missing_fields=["尚未同步 SEC EDGAR 官方財報與分析員共識"],
        last_successful_update=stock.updated_at,
    )

    # P0-4: Reclassify legacy Yahoo Levered FCF vendor definition differences as "不同口徑供參考"
    fcf_vendor_notes = [d for d in (dq.discrepancies or []) if d.startswith("FCF 口徑差異")]
    if fcf_vendor_notes and stock.cash_flow_detail and not stock.cash_flow_detail.vendor_diff_note:
        stock.cash_flow_detail.vendor_diff_note = f"不同口徑供參考：{fcf_vendor_notes[0]}"
    cleaned_disc = [d for d in (dq.discrepancies or []) if not d.startswith("FCF 口徑差異")]
    dq.discrepancies = cleaned_disc
    dq.discrepancy_count = len(cleaned_disc)
    if dq.overall_status == "discrepancy" and dq.discrepancy_count == 0:
        if dq.failed_count > 0:
            dq.overall_status = "failed"
        elif quality.sec_verified and dq.completeness_pct >= 80 and dq.recheck_count == 0:
            dq.overall_status = "verified"
        elif dq.completeness_pct >= 50:
            dq.overall_status = "recheck"
        else:
            dq.overall_status = "insufficient"

    # P0-2: Explicitly separate Data Completeness (%) vs Hard Screening Coverage (%)
    dq.screen_coverage_pct = lawrence.screen_coverage_pct
    dq.screen_covered_count = lawrence.screen_covered_count
    dq.screen_total_count = lawrence.total_hard_rules
    dq.screen_missing_fields = [f["label"] for f in lawrence.pending_missing_fields]

    # Feature 3: Fundamental Red Flags (review-only, NEVER modifies score weights)
    red_flags = detect_fundamental_red_flags(stock)
    comp_key = canonical_company_key(stock)

    data = stock.model_dump()
    if data.get("roic") is None:
        data["roic"] = quality.roic
    data["quality"] = quality
    data["data_quality"] = dq
    return StockAnalysis(
        **data,
        score=score,
        valuation=valuation,
        lawrence=lawrence,
        red_flags=red_flags,
        red_flag_count=len(red_flags),
        company_group_key=comp_key,
    )


def _analyze_universe(revision_window: str = "30d") -> List[StockAnalysis]:
    raw_stocks = get_universe()
    medians_map = _compute_sector_medians(raw_stocks)
    notes_map = list_all_research_notes()
    out: List[StockAnalysis] = []
    for s in raw_stocks:
        sec = normalize_gics_sector(s.gics_sector or s.sector)
        out.append(
            _analyze(
                s,
                sector_medians=medians_map.get(sec),
                research_note=notes_map.get(s.ticker),
                revision_window=revision_window,
            )
        )
    return out


PRESET_STRATEGIES: List[Dict[str, Any]] = [
    {
        "id": "all",
        "name": "全部研究股票池",
        "subtitle": "依 AlphaLens 五力綜合評分排序檢視全部美股",
        "filters": {"sort_by": "score", "sort_dir": "desc"},
    },
    {
        "id": "lawrence_qualified",
        "name": "Lawrence 雙週合資格",
        "subtitle": "通過全部 8 項硬性初篩（市值>50億、高成長、正FCF、3Y ROIC>10%）",
        "filters": {"lawrence_eligible_only": True, "sort_by": "lawrence_score", "sort_dir": "desc"},
    },
    {
        "id": "buffett_moat",
        "name": "巴菲特護城河",
        "subtitle": "ROIC ≥ 15%、毛利率 ≥ 40%、D/E ≤ 1.5x、P/E ≤ 35",
        "filters": {
            "min_roic": 15,
            "min_gross_margin": 40,
            "max_debt_to_equity": 1.5,
            "max_pe": 35,
            "sort_by": "score",
            "sort_dir": "desc",
        },
    },
    {
        "id": "garp_growth",
        "name": "GARP 合理成長",
        "subtitle": "年度營收增長 ≥ 10%、ROE ≥ 18%、P/E ≤ 40",
        "filters": {
            "min_revenue_growth": 10,
            "min_roe": 18,
            "max_pe": 40,
            "sort_by": "lawrence_score",
            "sort_dir": "desc",
        },
    },
    {
        "id": "deep_value",
        "name": "低估價值掘金",
        "subtitle": "P/E ≤ 24、基本面評分 ≥ 65，依估值安全邊際排序",
        "filters": {
            "max_pe": 24,
            "min_score": 65,
            "sort_by": "upside_pct",
            "sort_dir": "desc",
        },
    },
    {
        "id": "dividend_defense",
        "name": "高股息防禦",
        "subtitle": "股息殖利率 ≥ 2.0%、D/E ≤ 2.0x、基本面 ≥ 60",
        "filters": {
            "min_dividend_yield": 2.0,
            "min_score": 60,
            "sort_by": "dividend_yield",
            "sort_dir": "desc",
        },
    },
]


def _resolve_git_commit_sha() -> str:
    env_sha = (os.getenv("RENDER_GIT_COMMIT") or os.getenv("GIT_COMMIT_SHA") or "").strip()
    if env_sha:
        return env_sha[:12]
    try:
        import subprocess
        out = subprocess.check_output(
            ["git", "rev-parse", "--short=12", "HEAD"],
            cwd=str(Path(__file__).resolve().parent.parent),
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        return out.decode("utf-8", errors="ignore").strip() or "unknown"
    except Exception:
        return "unknown"


@app.get("/api/health")
def health() -> Dict[str, Any]:
    u = get_universe()
    reg = load_universe_registry()
    sec_c = sum(1 for s in u if s.quality and s.quality.sec_verified)
    mcap_c = sum(1 for s in u if s.market_cap is not None and not s.is_seed_template)
    seed_c = sum(1 for s in u if s.is_seed_template)
    live_c = sum(1 for s in u if not s.is_seed_template and s.price is not None)
    return {
        "status": "ok",
        "version": "2.4.0",
        "git_commit_sha": _resolve_git_commit_sha(),
        "universe_size": len(u),
        "registered_universe_count": len(reg),
        "live_stock_count": live_c,
        "seed_template_count": seed_c,
        "sec_verified_count": sec_c,
        "mcap_verified_count": mcap_c,
        "storage": get_storage_info(),
        "sync_state": get_sync_state(),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/presets")
def get_presets() -> List[Dict[str, Any]]:
    return PRESET_STRATEGIES


@app.get("/api/sectors")
def get_sectors() -> List[Dict[str, str]]:
    return [{"id": s, "label": GICS_ZH.get(s, s)} for s in GICS_SECTORS]


def _sort_value(item: StockAnalysis, key: str) -> float:
    mapping = {
        "score": item.score.total,
        "lawrence_score": item.lawrence.total_score,
        "profitability": item.score.pillars.profitability,
        "growth": item.score.pillars.growth,
        "valuation": item.score.pillars.valuation,
        "health": item.score.pillars.health,
        "shareholder": item.score.pillars.shareholder,
        "price": item.price,
        "change_pct": item.change_pct,
        "market_cap": item.market_cap,
        "pe_ratio": item.pe_ratio,
        "forward_pe": item.forward_pe,
        "roe": item.roe,
        "roic": item.roic,
        "f_score": item.quality.f_score,
        "z_score": item.quality.z_score,
        "revenue_growth": item.revenue_growth,
        "gross_margin": item.gross_margin,
        "dividend_yield": item.dividend_yield,
        "fcf_yield": item.fcf_yield,
        "upside_pct": item.valuation.upside_pct,
        "debt_to_equity": item.debt_to_equity,
        "eps_rev_30d": item.analyst_revisions.rev_30d_pct if item.analyst_revisions else None,
    }
    v = mapping.get(key)
    return float(v) if v is not None else -1e18


@app.post("/api/screener")
def run_screener(flt: ScreenerFilter) -> Dict[str, Any]:
    analyzed = _analyze_universe()
    results: List[StockAnalysis] = []

    q = (flt.query or "").strip().lower()
    for item in analyzed:
        if q:
            hay = f"{item.ticker} {item.name} {item.zh_name or ''} {item.gics_sector} {GICS_ZH.get(item.gics_sector, '')} {item.industry}".lower()
            if q not in hay:
                continue
        if flt.sector and flt.sector != "ALL" and item.gics_sector != flt.sector:
            continue
        mc_b = (item.market_cap or 0) / 1e9
        if flt.min_market_cap_b is not None and mc_b < flt.min_market_cap_b:
            continue
        if flt.max_market_cap_b is not None and mc_b > flt.max_market_cap_b:
            continue
        if flt.min_pe is not None and (item.pe_ratio is None or item.pe_ratio < flt.min_pe):
            continue
        if flt.max_pe is not None and (item.pe_ratio is None or item.pe_ratio <= 0 or item.pe_ratio > flt.max_pe):
            continue
        if flt.min_roe is not None and (item.roe is None or item.roe < flt.min_roe):
            continue
        if flt.min_roic is not None and (item.roic is None or item.roic < flt.min_roic):
            continue
        if flt.min_f_score is not None and (item.quality.f_score is None or item.quality.f_score < flt.min_f_score):
            continue
        if flt.min_revenue_growth is not None and (item.revenue_growth is None or item.revenue_growth < flt.min_revenue_growth):
            continue
        if flt.min_gross_margin is not None and (item.gross_margin is None or item.gross_margin < flt.min_gross_margin):
            continue
        if flt.max_debt_to_equity is not None and (item.debt_to_equity is None or item.debt_to_equity > flt.max_debt_to_equity):
            continue
        if flt.min_dividend_yield is not None and (item.dividend_yield is None or item.dividend_yield < flt.min_dividend_yield):
            continue
        if flt.min_score is not None and item.score.total < flt.min_score:
            continue
        if flt.min_lawrence_score is not None and item.lawrence.total_score < flt.min_lawrence_score:
            continue
        if flt.lawrence_eligible_only and not item.lawrence.eligible:
            continue
        if flt.valuation_status and flt.valuation_status != "ALL" and item.valuation.status != flt.valuation_status:
            continue
        results.append(item)

    reverse = flt.sort_dir.lower() != "asc"
    if flt.sort_by == "ticker":
        results.sort(key=lambda x: x.ticker, reverse=reverse)
    else:
        results.sort(key=lambda x: _sort_value(x, flt.sort_by), reverse=reverse)

    live_count = sum(1 for x in analyzed if not x.is_seed_template)
    sec_count = sum(1 for x in analyzed if x.quality.sec_verified)
    lawrence_eligible_count = sum(1 for x in analyzed if x.lawrence.eligible)
    pending_one_count = sum(1 for x in analyzed if x.lawrence.status_bucket == "待核實 1 項")
    return {
        "total_universe": len(analyzed),
        "live_count": live_count,
        "sec_count": sec_count,
        "lawrence_eligible_count": lawrence_eligible_count,
        "pending_one_count": pending_one_count,
        "sync_state": get_sync_state(),
        "matched": len(results),
        "items": [r.model_dump() for r in results],
    }


@app.get("/api/stock/{ticker}")
def get_stock_detail(
    ticker: str,
    refresh: bool = Query(False),
    revision_window: str = Query("30d"),
) -> Dict[str, Any]:
    try:
        stock = get_stock(ticker, refresh=refresh)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    medians = _compute_sector_medians(get_universe())
    sec = normalize_gics_sector(stock.gics_sector or stock.sector)
    note = get_research_note(stock.ticker)
    analysis = _analyze(
        stock,
        sector_medians=medians.get(sec),
        research_note=note,
        revision_window=revision_window,
    )
    out = analysis.model_dump()
    out["sector_medians"] = medians.get(sec) or {}
    out["research_note"] = note
    out["ai_suggestion"] = get_ai_suggestion(stock.ticker)
    out["sync_state"] = get_sync_state()
    return out


@app.post("/api/stock/{ticker}/valuation")
def recalculate_valuation(ticker: str, params: DCFRequest) -> Dict[str, Any]:
    try:
        stock = get_stock(ticker, refresh=False)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    valuation = compute_valuation(stock, params)
    return valuation.model_dump()


@app.post("/api/refresh")
def refresh_market_data(
    tickers: Optional[List[str]] = None,
    only_missing: bool = Query(False),
) -> Dict[str, Any]:
    succeeded, failed = refresh_universe(tickers=tickers, only_missing=only_missing)
    return {
        "refreshed_count": len(succeeded),
        "failed_count": len(failed),
        "succeeded": succeeded,
        "failed": failed,
    }


@app.post("/api/batch-add")
def batch_add_stocks(payload: Dict[str, Any]) -> Dict[str, Any]:
    raw_text = str(payload.get("tickers", ""))
    if not raw_text.strip():
        raise HTTPException(status_code=400, detail="請輸入至少一個美股代號")
    job = importer.execute_batch_import(
        raw_text,
        fetch_data=True,
        chunk_size=20,
        import_source="batch_add",
    )
    return {
        "job_id": job["job_id"],
        "requested": job["total_count"],
        "succeeded_count": job["succeeded_count"] + job["partial_count"],
        "partial_count": job["partial_count"],
        "failed_count": job["failed_count"],
        "succeeded": [x["ticker"] for x in job["items"] if x["fetch_status"] in ("succeeded", "partial")],
        "failed": [{"ticker": x["ticker"], "error": x["error"]} for x in job["items"] if x["fetch_status"] == "failed"],
    }


# =========================================================
# P1: GENERIC CSV / BATCH IMPORTER (DRY-RUN, AUTO-CHUNK, RESUME)
# =========================================================
@app.post("/api/import/dry-run")
def api_import_dry_run(payload: Dict[str, Any]) -> Dict[str, Any]:
    raw_text = str(payload.get("text") or payload.get("csv") or "")
    if not raw_text.strip():
        raise HTTPException(status_code=400, detail="請提供匯入名單或 CSV 內容")
    return importer.dry_run_import(
        raw_text,
        default_review_date=str(payload.get("review_date") or ""),
        default_updated_date=str(payload.get("updated_date") or ""),
        import_source=str(payload.get("import_source") or "batch_import"),
    )


@app.post("/api/import/run")
def api_import_run(
    payload: Dict[str, Any],
    x_private_token: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    raw_text = str(payload.get("text") or payload.get("csv") or "")
    if not raw_text.strip():
        raise HTTPException(status_code=400, detail="請提供匯入名單或 CSV 內容")
    priv_expected = os.environ.get("ALPHALENS_PRIVATE_TOKEN", "").strip()
    allow_private = bool(priv_expected and (x_private_token or "").strip() == priv_expected)
    return importer.execute_batch_import(
        raw_text,
        default_review_date=str(payload.get("review_date") or ""),
        default_updated_date=str(payload.get("updated_date") or ""),
        import_source=str(payload.get("import_source") or "batch_import"),
        fetch_data=bool(payload.get("fetch_data", True)),
        chunk_size=int(payload.get("chunk_size") or 20),
        allow_private_links=allow_private,
    )


@app.get("/api/import/jobs")
def api_list_import_jobs() -> Dict[str, Any]:
    return {"items": list_import_jobs(limit=15)}


@app.get("/api/import/jobs/{job_id}")
def api_get_import_job(job_id: str) -> Dict[str, Any]:
    job = get_import_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="找不到此匯入工作")
    return job


@app.post("/api/import/jobs/{job_id}/retry-failed")
def api_retry_import_job(job_id: str) -> Dict[str, Any]:
    job = importer.retry_failed_import_job(job_id, chunk_size=20)
    if not job:
        raise HTTPException(status_code=404, detail="找不到此匯入工作")
    return job


@app.get("/api/private-link/{ticker}")
def api_get_private_link(
    ticker: str,
    x_private_token: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    """Strictly access-gated private research link lookup (never exposed publicly)."""
    expected = os.environ.get("ALPHALENS_PRIVATE_TOKEN", "").strip()
    if not expected or (x_private_token or "").strip() != expected:
        raise HTTPException(status_code=403, detail="私人研究連結受權限保護，未授權請求無法讀取")
    link = get_private_research_link(_normalize_symbol(ticker))
    if not link:
        raise HTTPException(status_code=404, detail="無私人研究連結")
    return link


@app.get("/api/compare")
def compare_stocks(tickers: str = Query(...)) -> Dict[str, Any]:
    raw = [_normalize_symbol(t) for t in tickers.split(",") if t.strip()]
    unique: List[str] = []
    for t in raw:
        if t not in unique:
            unique.append(t)
    if not unique:
        raise HTTPException(status_code=400, detail="請提供至少一檔美股代號")
    medians = _compute_sector_medians(get_universe())
    items = []
    errors = []
    for sym in unique[:5]:
        try:
            st = get_stock(sym, refresh=False)
            sec = normalize_gics_sector(st.gics_sector or st.sector)
            items.append(_analyze(st, sector_medians=medians.get(sec)).model_dump())
        except ValueError as exc:
            errors.append({"ticker": sym, "error": str(exc)})
    return {"items": items, "errors": errors}


# =========================================================
# GICS INDUSTRY TOP 10 RANKINGS (Part 8)
# =========================================================
def _get_preferred_share_classes() -> Dict[str, str]:
    raw = get_meta("preferred_share_classes")
    if not raw:
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {}
    except Exception:
        return {}


def _build_prev_primary_map(analyzed: List[StockAnalysis], prev_snaps: Dict[str, Dict[str, Any]]) -> Dict[str, str]:
    """Map company_group_key -> previous cycle's primary ticker (for P0-3 representative continuity)."""
    out: Dict[str, str] = {}
    if not prev_snaps:
        return out
    by_ticker = {x.ticker: x for x in analyzed}
    for t, snap in prev_snaps.items():
        if t in by_ticker and snap.get("eligible"):
            ck = canonical_company_key(by_ticker[t])
            if ck not in out:
                out[ck] = t
    return out


@app.post("/api/company-primary-class")
def api_set_company_primary_class(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Allow user to designate preferred representative share class for a multi-class company."""
    company_key = str(payload.get("company_key") or "").strip()
    ticker = _normalize_symbol(str(payload.get("ticker") or ""))
    if not company_key or not ticker:
        raise HTTPException(status_code=400, detail="必須提供 company_key 與 ticker")
    prefs = _get_preferred_share_classes()
    prefs[company_key] = ticker
    set_meta("preferred_share_classes", json.dumps(prefs, ensure_ascii=False))
    return {"saved": True, "company_key": company_key, "primary_ticker": ticker, "preferred_share_classes": prefs}


@app.get("/api/industry-rankings")
def get_industry_rankings(revision_window: str = Query("30d")) -> Dict[str, Any]:
    analyzed = _analyze_universe(revision_window=revision_window)
    cycles = list_biweekly_cycles()
    prev_snaps = load_cycle_snapshots(cycles[0]["cycle_id"]) if cycles else {}
    user_prefs = _get_preferred_share_classes()
    prev_primary_map = _build_prev_primary_map(analyzed, prev_snaps)

    # Compute "if this truly retryable missing field is filled, how many stocks need verification" impact
    unlock_counts: Dict[str, Dict[str, Any]] = {}
    for x in analyzed:
        if x.lawrence.failed_count == 0 and x.lawrence.not_meaningful_count == 0 and x.lawrence.insufficient_count == 1 and x.lawrence.retryable_missing_fields:
            f_info = x.lawrence.retryable_missing_fields[0]
            fk = f_info["field"]
            entry = unlock_counts.setdefault(fk, {"field": fk, "label": f_info["label"], "count": 0, "tickers": []})
            entry["count"] += 1
            entry["tickers"].append(x.ticker)
    unlock_impact = sorted(unlock_counts.values(), key=lambda z: -z["count"])

    sectors_out: List[Dict[str, Any]] = []
    all_dedup_notes: List[Dict[str, Any]] = []
    for gics in GICS_SECTORS:
        raw_group = [x for x in analyzed if x.gics_sector == gics]
        # P0-3: Deduplicate same company across share classes (user pref > prior cycle > alphabetical)
        group, merged_map, sec_dedups, group_meta = deduplicate_company_rankings(
            raw_group,
            user_preferred=user_prefs,
            prev_primary_by_company=prev_primary_map,
        )
        all_dedup_notes.extend(sec_dedups)

        eligible = sorted([x for x in group if x.lawrence.eligible], key=lambda x: x.lawrence.total_score, reverse=True)
        turnaround_watch = sorted([x for x in group if x.lawrence.status_bucket == "Turnaround 觀察（待覆核）"], key=lambda x: x.lawrence.total_score, reverse=True)
        pending_one = sorted([x for x in group if x.lawrence.status_bucket == "待核實 1 項"], key=lambda x: x.lawrence.total_score, reverse=True)
        candidates = sorted([x for x in group if x.lawrence.status_bucket == "候選觀察名單"], key=lambda x: x.lawrence.total_score, reverse=True)
        failed = sorted([x for x in group if x.lawrence.status_bucket == "未通過初篩"], key=lambda x: x.lawrence.total_score, reverse=True)
        insuff = sorted([x for x in group if x.lawrence.status_bucket == "資料不足"], key=lambda x: x.data_quality.completeness_pct, reverse=True)
        recheck = [x for x in group if x.data_quality.overall_status in ("recheck", "discrepancy", "failed")]

        def to_row(x: StockAnalysis, rank: Optional[int]) -> Dict[str, Any]:
            # Match previous snapshot by primary ticker OR sibling share class so class switch != NEW/OUT
            prev = prev_snaps.get(x.ticker)
            if not prev:
                for sib in merged_map.get(x.ticker, []):
                    if sib in prev_snaps:
                        prev = prev_snaps[sib]
                        break
            prev_rank = prev.get("sector_rank") if (prev and prev.get("eligible")) else None
            rank_change = (prev_rank - rank) if (prev_rank is not None and rank is not None) else None
            if rank is not None:
                if not prev_snaps:
                    rank_status = "基準"
                elif prev_rank is None:
                    rank_status = "NEW"
                elif rank_change and rank_change > 0:
                    rank_status = "上升"
                elif rank_change and rank_change < 0:
                    rank_status = "下降"
                else:
                    rank_status = "持平"
            else:
                if prev_rank is not None and x.data_quality.overall_status != "failed" and x.lawrence.failed_count > 0:
                    rank_status = "OUT"
                elif prev_rank is not None and (x.data_quality.overall_status == "failed" or x.lawrence.insufficient_count > 0):
                    rank_status = "待核對"
                else:
                    rank_status = "—"
            dims = {d.key: (None if d.unrated else d.earned_points) for d in x.lawrence.dimensions}
            gm = group_meta.get(x.ticker, {})
            return {
                "rank": rank,
                "prev_rank": prev_rank,
                "rank_change": rank_change,
                "rank_status": rank_status,
                "ticker": x.ticker,
                "company_key": gm.get("company_key") or canonical_company_key(x),
                "selection_basis": gm.get("selection_basis", "單一股類"),
                "share_classes": gm.get("share_classes", []),
                "merged_tickers": merged_map.get(x.ticker, []),
                "name": x.name,
                "zh_name": x.zh_name,
                "source_sector": x.source_sector,
                "source_rank": x.source_rank,
                "sector_conflict": x.sector_conflict,
                "market_cap": x.market_cap,
                "market_cap_method": x.market_cap_detail.method if x.market_cap_detail else "insufficient",
                "market_cap_label": x.market_cap_detail.label if x.market_cap_detail else "資料不足",
                "price": x.price,
                "alphalens_score": x.score.total,
                "alphalens_grade": x.score.grade,
                "lawrence_score": x.lawrence.total_score,
                "lawrence_max_available": x.lawrence.max_available_score,
                "lawrence_covered_pct": x.lawrence.covered_weight_pct,
                "lawrence_missing_weight_label": x.lawrence.missing_weight_label,
                "lawrence_coverage_group": x.lawrence.coverage_group,
                "is_draft_rank": x.lawrence.is_draft_rank,
                "lawrence_grade": x.lawrence.grade,
                "passed_count": x.lawrence.passed_count,
                "failed_count": x.lawrence.failed_count,
                "not_meaningful_count": x.lawrence.not_meaningful_count,
                "insufficient_count": x.lawrence.insufficient_count,
                "turnaround_count": x.lawrence.turnaround_count,
                "is_turnaround": x.lawrence.is_turnaround,
                "screen_coverage_pct": x.lawrence.screen_coverage_pct,
                "screen_covered_count": x.lawrence.screen_covered_count,
                "passed_rules": (
                    f"{x.lawrence.passed_count}通/{x.lawrence.failed_count}未達/{x.lawrence.not_meaningful_count}N/M/{x.lawrence.insufficient_count}缺"
                    if x.lawrence.not_meaningful_count > 0
                    else f"{x.lawrence.passed_count}通/{x.lawrence.failed_count}未達/{x.lawrence.insufficient_count}缺"
                ),
                "pending_missing_fields": x.lawrence.pending_missing_fields,
                "retryable_missing_fields": x.lawrence.retryable_missing_fields,
                "turnaround_fields": x.lawrence.turnaround_fields,
                "not_meaningful_fields": x.lawrence.not_meaningful_fields,
                "failed_labels": x.lawrence.failed_labels,
                "status_bucket": x.lawrence.status_bucket,
                "growth_score": dims.get("growth"),
                "quality_score": dims.get("quality"),
                "valuation_score": dims.get("valuation"),
                "revision_score": dims.get("revision_catalyst"),
                "moat_score": dims.get("competitive_position"),
                "eps_rev_30d": x.analyst_revisions.rev_30d_pct if x.analyst_revisions else None,
                "fair_value": x.valuation.blended_fair_value,
                "margin_of_safety": x.valuation.margin_of_safety_pct,
                "completeness_pct": x.data_quality.completeness_pct,
                "quality_status": x.data_quality.overall_status,
                "red_flag_count": x.red_flag_count,
                "red_flags": [rf.model_dump() for rf in x.red_flags],
                "updated_at": x.updated_at,
            }

        top10 = [to_row(x, idx + 1) for idx, x in enumerate(eligible[:10])]
        sectors_out.append(
            {
                "sector": gics,
                "label": GICS_ZH.get(gics, gics),
                "total_in_sector": len(group),
                "raw_ticker_count": len(raw_group),
                "eligible_count": len(eligible),
                "turnaround_count": len(turnaround_watch),
                "pending_one_count": len(pending_one),
                "top10": top10,
                "turnaround_watch": [to_row(x, None) for x in turnaround_watch],
                "pending_one": [to_row(x, None) for x in pending_one],
                "candidates": [to_row(x, None) for x in candidates],
                "failed_screening": [to_row(x, None) for x in failed],
                "insufficient_data": [to_row(x, None) for x in insuff],
                "needs_recheck_count": len(recheck),
            }
        )

    unique_count = sum(s["total_in_sector"] for s in sectors_out)
    return {
        "universe_scope_note": f"目前研究股票池共 {len(analyzed)} 檔（同公司去重後 {unique_count} 間獨立公司）；同一公司僅佔 1 個排名，僅通過全部 8/8 項 Lawrence 硬性初篩者進入正式 Top 10。",
        "total_universe": len(analyzed),
        "unique_company_count": unique_count,
        "deduplicated_duplicates": all_dedup_notes,
        "revision_window": revision_window,
        "sync_state": get_sync_state(),
        "unlock_impact": unlock_impact,
        "last_cycle": cycles[0] if cycles else None,
        "sectors": sectors_out,
    }


# =========================================================
# DATA QUALITY CENTER (Part 9)
# =========================================================
@app.get("/api/data-quality")
def get_data_quality_center() -> Dict[str, Any]:
    analyzed = _analyze_universe()
    logs = get_update_logs()
    rows = []
    status_counts = {"verified": 0, "recheck": 0, "discrepancy": 0, "failed": 0, "insufficient": 0}

    for x in analyzed:
        dq = x.data_quality
        log = logs.get(x.ticker)
        st = dq.overall_status
        if log and log.get("last_status") == "failed":
            st = "failed"
        status_counts[st] = status_counts.get(st, 0) + 1
        rows.append(
            {
                "ticker": x.ticker,
                "name": x.zh_name or x.name,
                "gics_sector": x.gics_sector,
                "data_source": x.data_source,
                "sec_verified": x.quality.sec_verified,
                "sec_latest_fy": x.quality.sec_latest_fy,
                "completeness_pct": dq.completeness_pct,
                "screen_coverage_pct": dq.screen_coverage_pct,
                "screen_covered_count": dq.screen_covered_count,
                "screen_total_count": dq.screen_total_count,
                "screen_missing_fields": dq.screen_missing_fields,
                "is_turnaround": x.lawrence.is_turnaround,
                "fcf_basis": x.cash_flow_detail.fcf_basis if x.cash_flow_detail else "年度標準 FCF (OCF − CapEx)",
                "overall_status": st,
                "discrepancies": dq.discrepancies,
                "missing_fields": dq.missing_fields,
                "last_error": (log.get("last_error") if log else None) or dq.last_error,
                "last_successful_update": (log.get("last_success_at") if log else None) or dq.last_successful_update or x.updated_at,
                "market_data_timestamp": x.market_data_timestamp,
            }
        )

    unlock_counts: Dict[str, Dict[str, Any]] = {}
    for x in analyzed:
        if x.lawrence.failed_count == 0 and x.lawrence.insufficient_count == 1 and x.lawrence.pending_missing_fields:
            f_info = x.lawrence.pending_missing_fields[0]
            fk = f_info["field"]
            entry = unlock_counts.setdefault(fk, {"field": fk, "label": f_info["label"], "count": 0, "tickers": []})
            entry["count"] += 1
            entry["tickers"].append(x.ticker)

    rows.sort(key=lambda r: (r["screen_coverage_pct"], r["completeness_pct"], r["ticker"]))
    avg_comp = round(sum(r["completeness_pct"] for r in rows) / max(1, len(rows)), 1)
    avg_screen_cov = round(sum(r["screen_coverage_pct"] for r in rows) / max(1, len(rows)), 1)
    turnaround_cnt = sum(1 for r in rows if r["is_turnaround"])
    return {
        "total_universe": len(rows),
        "avg_completeness_pct": avg_comp,
        "avg_screen_coverage_pct": avg_screen_cov,
        "turnaround_count": turnaround_cnt,
        "status_counts": status_counts,
        "unlock_impact": sorted(unlock_counts.values(), key=lambda z: -z["count"]),
        "storage": get_storage_info(),
        "table_row_counts": get_table_row_counts(),
        "sync_state": get_sync_state(),
        "items": rows,
    }


# =========================================================
# BIWEEKLY RESEARCH MANAGEMENT & EXPORT (Part 10)
# =========================================================
@app.get("/api/biweekly")
def get_biweekly_dashboard() -> Dict[str, Any]:
    analyzed = _analyze_universe()
    notes = list_all_research_notes()
    cycles = list_biweekly_cycles()

    now = datetime.now(timezone.utc)
    if cycles:
        latest_c = cycles[0]
        start_date = latest_c["start_date"]
        next_date = latest_c["next_date"]
        prev_snaps = load_cycle_snapshots(cycles[1]["cycle_id"]) if len(cycles) >= 2 else load_cycle_snapshots(latest_c["cycle_id"])
    else:
        start_date = now.strftime("%Y-%m-%d")
        next_date = (now + timedelta(days=14)).strftime("%Y-%m-%d")
        prev_snaps = {}

    user_prefs = _get_preferred_share_classes()
    prev_primary_map = _build_prev_primary_map(analyzed, prev_snaps)
    deduped_all, _, _, _ = deduplicate_company_rankings(
        analyzed,
        user_preferred=user_prefs,
        prev_primary_by_company=prev_primary_map,
    )

    completed = sum(1 for x in deduped_all if notes.get(x.ticker, {}).get("status") == "已完成")
    in_prog = sum(1 for x in deduped_all if notes.get(x.ticker, {}).get("status") == "評估中")
    needs_review = sum(1 for x in deduped_all if notes.get(x.ticker, {}).get("status") == "需覆核")
    eligible_companies = [x for x in deduped_all if x.lawrence.eligible]
    eligible_reviewed = sum(1 for x in eligible_companies if notes.get(x.ticker, {}).get("status") == "已完成")
    screened_complete = sum(1 for x in analyzed if x.lawrence.insufficient_count == 0)
    avg_comp = round(sum(x.data_quality.completeness_pct for x in analyzed) / max(1, len(analyzed)), 1)

    sector_summary = []
    unfinished_sectors = []
    for gics in GICS_SECTORS:
        grp = [x for x in deduped_all if x.gics_sector == gics]
        elig = [x for x in grp if x.lawrence.eligible]
        done_elig = sum(1 for x in elig if notes.get(x.ticker, {}).get("status") == "已完成")
        done_all = sum(1 for x in grp if notes.get(x.ticker, {}).get("status") == "已完成")
        all_screened = all(x.lawrence.insufficient_count == 0 for x in grp) if grp else False
        if len(elig) == 0 and all_screened:
            sec_status_label = "今輪無合資格公司"
        elif len(elig) == 0:
            sec_status_label = "初篩尚有缺項"
        elif done_elig >= len(elig):
            sec_status_label = "合資格已覆核完成"
        else:
            sec_status_label = f"待覆核 {len(elig) - done_elig}/{len(elig)} 間合資格公司"
            unfinished_sectors.append(GICS_ZH.get(gics, gics))
        sector_summary.append(
            {
                "sector": gics,
                "label": GICS_ZH.get(gics, gics),
                "total": len(grp),
                "eligible": len(elig),
                "completed": done_all,
                "eligible_reviewed": done_elig,
                "all_screened": all_screened,
                "status_label": sec_status_label,
            }
        )

    new_entries = []
    dropped_out = []
    for x in analyzed:
        prev = prev_snaps.get(x.ticker)
        if x.lawrence.eligible and (not prev or not prev.get("eligible")):
            new_entries.append({"ticker": x.ticker, "name": x.zh_name or x.name, "lawrence_score": x.lawrence.total_score})
        if prev and prev.get("eligible") and not x.lawrence.eligible:
            dropped_out.append({"ticker": x.ticker, "name": x.zh_name or x.name, "reason": x.lawrence.status_bucket})

    up_revs = sorted(
        [
            {"ticker": x.ticker, "name": x.zh_name or x.name, "rev_30d_pct": x.analyst_revisions.rev_30d_pct, "up_30d": x.analyst_revisions.up_30d}
            for x in analyzed
            if x.analyst_revisions and x.analyst_revisions.rev_30d_pct is not None and x.analyst_revisions.rev_30d_pct > 0.5
        ],
        key=lambda r: r["rev_30d_pct"],
        reverse=True,
    )[:8]
    down_revs = sorted(
        [
            {"ticker": x.ticker, "name": x.zh_name or x.name, "rev_30d_pct": x.analyst_revisions.rev_30d_pct, "down_30d": x.analyst_revisions.down_30d}
            for x in analyzed
            if x.analyst_revisions and x.analyst_revisions.rev_30d_pct is not None and x.analyst_revisions.rev_30d_pct < -0.5
        ],
        key=lambda r: r["rev_30d_pct"],
    )[:8]

    # Priority next task recommendation
    unverified_cnt = sum(1 for x in analyzed if not x.quality.sec_verified)
    unscored_elig = [x.ticker for x in analyzed if x.lawrence.eligible and notes.get(x.ticker, {}).get("status") != "已完成"]
    if unverified_cnt > 0:
        next_priority = f"優先於「數據品質中心」補齊 {unverified_cnt} 檔尚未同步 SEC EDGAR 官方財報的股票，確保初篩零缺失。"
    elif unscored_elig:
        next_priority = f"優先完成已通過硬性初篩的合資格標的（{', '.join(unscored_elig[:5])}）之催化劑與護城河評估並標記「已完成」。"
    elif not cycles:
        next_priority = "點擊「封存本輪雙週快照」保存目前排名與評分版本，供下一輪 14 日對比排名變化。"
    else:
        next_priority = "檢查盈利預測上調/下調名單，並於下次研究日期前更新最新季報。"

    research_items = [
        {
            "ticker": x.ticker,
            "name": x.zh_name or x.name,
            "gics_sector": x.gics_sector,
            "eligible": x.lawrence.eligible,
            "status_bucket": x.lawrence.status_bucket,
            "alphalens_score": x.score.total,
            "lawrence_score": x.lawrence.total_score,
            "completeness_pct": x.data_quality.completeness_pct,
            "research_status": notes.get(x.ticker, {}).get("status", "未評估"),
            "catalyst_score": notes.get(x.ticker, {}).get("catalyst_score"),
            "catalyst_note": notes.get(x.ticker, {}).get("catalyst_note", ""),
            "moat_score": notes.get(x.ticker, {}).get("moat_score"),
            "moat_note": notes.get(x.ticker, {}).get("moat_note", ""),
        }
        for x in sorted(analyzed, key=lambda i: (not i.lawrence.eligible, -i.lawrence.total_score))
    ]

    baseline_cycle = cycles[1] if len(cycles) >= 2 else (cycles[0] if cycles else None)
    changes_payload = compute_fundamental_changes(analyzed, prev_snaps, baseline_cycle=baseline_cycle)
    red_flag_stocks = [
        {
            "ticker": x.ticker,
            "name": x.zh_name or x.name,
            "gics_sector": x.gics_sector,
            "sector_label": GICS_ZH.get(x.gics_sector, x.gics_sector),
            "lawrence_score": x.lawrence.total_score,
            "red_flag_count": x.red_flag_count,
            "red_flags": [rf.model_dump() for rf in x.red_flags],
        }
        for x in sorted([i for i in analyzed if i.red_flag_count > 0], key=lambda z: (-z.red_flag_count, z.ticker))
    ]

    return {
        "start_date": start_date,
        "next_date": next_date,
        "total_universe": len(analyzed),
        "unique_company_count": len(deduped_all),
        "screened_complete_count": screened_complete,
        "eligible_company_count": len(eligible_companies),
        "eligible_reviewed_count": eligible_reviewed,
        "completed_count": completed,
        "in_progress_count": in_prog,
        "needs_review_count": needs_review,
        "avg_completeness_pct": avg_comp,
        "unfinished_sectors": unfinished_sectors,
        "sector_summary": sector_summary,
        "new_entries": new_entries,
        "dropped_out": dropped_out,
        "upward_revisions": up_revs,
        "downward_revisions": down_revs,
        "fundamental_changes": changes_payload,
        "red_flag_stocks": red_flag_stocks[:20],
        "red_flag_total_stocks": len(red_flag_stocks),
        "next_priority": next_priority,
        "cycles": cycles,
        "items": research_items,
        "sync_state": get_sync_state(),
        "versions": {"alphalens": ALPHALENS_SCORE_VERSION, "lawrence": LAWRENCE_VERSION},
    }


@app.get("/api/fundamental-changes")
def api_fundamental_changes(cycle_id: Optional[str] = Query(default=None)) -> Dict[str, Any]:
    """Feature 2: Fundamental Change Monitor comparing current universe vs prior biweekly cycle."""
    analyzed = _analyze_universe()
    cycles = list_biweekly_cycles()
    baseline = None
    cid = cycle_id.strip() if isinstance(cycle_id, str) else ""
    if cid:
        baseline = next((c for c in cycles if c["cycle_id"] == cid), None)
    elif len(cycles) >= 2:
        baseline = cycles[1]
    elif cycles:
        baseline = cycles[0]
    prev_snaps = load_cycle_snapshots(baseline["cycle_id"]) if baseline else {}
    res = compute_fundamental_changes(analyzed, prev_snaps, baseline_cycle=baseline)
    res["available_cycles"] = cycles
    return res


@app.get("/api/red-flags")
def api_fundamental_red_flags() -> Dict[str, Any]:
    """Feature 3: Fundamental Red Flags across universe (review-only, never alters scoring weights)."""
    analyzed = _analyze_universe()
    deduped, merged_map, _, _ = deduplicate_company_rankings(analyzed, user_preferred=_get_preferred_share_classes())
    by_type: Dict[str, int] = {}
    flagged: List[Dict[str, Any]] = []
    for x in deduped:
        if x.red_flag_count <= 0:
            continue
        for rf in x.red_flags:
            by_type[rf.label] = by_type.get(rf.label, 0) + 1
        flagged.append(
            {
                "ticker": x.ticker,
                "name": x.zh_name or x.name,
                "gics_sector": x.gics_sector,
                "sector_label": GICS_ZH.get(x.gics_sector, x.gics_sector),
                "lawrence_score": x.lawrence.total_score,
                "alphalens_score": x.score.total,
                "status_bucket": x.lawrence.status_bucket,
                "red_flag_count": x.red_flag_count,
                "high_severity_count": sum(1 for f in x.red_flags if f.severity == "high"),
                "red_flags": [rf.model_dump() for rf in x.red_flags],
                "merged_tickers": merged_map.get(x.ticker, []),
            }
        )
    flagged.sort(key=lambda r: (-r["high_severity_count"], -r["red_flag_count"], r["ticker"]))
    return {
        "total_unique_companies": len(deduped),
        "flagged_count": len(flagged),
        "counts_by_type": by_type,
        "note": "所有基本面警報僅供研究員覆核，絕不擅自改動原有 AlphaLens / Lawrence 評分權重。",
        "items": flagged,
    }


@app.get("/api/biweekly/report")
def api_biweekly_report() -> Dict[str, Any]:
    """Feature 4: One-Click Biweekly Research Report (JSON)."""
    analyzed = _analyze_universe()
    rankings = get_industry_rankings("30d")
    cycles = list_biweekly_cycles()
    baseline = cycles[1] if len(cycles) >= 2 else (cycles[0] if cycles else None)
    prev_snaps = load_cycle_snapshots(baseline["cycle_id"]) if baseline else {}
    changes = compute_fundamental_changes(analyzed, prev_snaps, baseline_cycle=baseline)
    notes = list_all_research_notes()
    ai_sugs = list_all_ai_suggestions()
    report = build_biweekly_research_report(analyzed, rankings, changes, notes, ai_sugs)
    report["markdown"] = render_biweekly_report_markdown(report)
    return report


@app.get("/api/biweekly/report/export")
def api_export_biweekly_report(format: str = Query("markdown", description="markdown or json")) -> Response:
    """Feature 4: One-Click Downloadable Biweekly Research Report (.md or .json)."""
    report = api_biweekly_report()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    if format == "json":
        return Response(
            content=json.dumps(report, ensure_ascii=False, indent=2),
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="alphalens_biweekly_report_{stamp}.json"'},
        )
    md = report.get("markdown") or render_biweekly_report_markdown(report)
    return Response(
        content=md.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="alphalens_biweekly_report_{stamp}.md"'},
    )


# =========================================================
# P0-4: PERSISTENT STORAGE VERIFICATION & FULL BACKUP / RESTORE
# =========================================================
@app.get("/api/storage/status")
def api_storage_status() -> Dict[str, Any]:
    return {
        "storage": get_storage_info(),
        "table_row_counts": get_table_row_counts(),
        "sync_state": get_sync_state(),
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


@app.post("/api/storage/verify-roundtrip")
def api_storage_verify_roundtrip() -> Dict[str, Any]:
    """Run live non-destructive persistence + backup/restore roundtrip verification."""
    return verify_persistence_roundtrip()


@app.get("/api/backup/full")
def api_export_full_backup(download: bool = Query(False)) -> Response:
    backup = export_full_db_backup(include_private=False)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    headers = {}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="alphalens_full_db_backup_{stamp}.json"'
    return Response(
        content=json.dumps(backup, ensure_ascii=False, indent=2),
        media_type="application/json; charset=utf-8",
        headers=headers,
    )


@app.post("/api/backup/restore")
def api_restore_full_backup(payload: Dict[str, Any]) -> Dict[str, Any]:
    backup = payload.get("backup") if isinstance(payload.get("backup"), dict) else payload
    mode = str(payload.get("mode") or "merge").strip().lower()
    if mode not in ("merge", "replace"):
        mode = "merge"
    try:
        counts = restore_full_db_backup(backup, mode=mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _bump_data_version()
    return {
        "restored": True,
        "mode": mode,
        "restored_counts": counts,
        "table_row_counts": get_table_row_counts(),
    }


@app.post("/api/biweekly/snapshot")
def create_biweekly_snapshot(payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    body = payload or {}
    force_new = bool(body.get("force_new", False))
    rankings = get_industry_rankings("30d")
    rows = []
    for sec in rankings["sectors"]:
        for r in sec["top10"] + sec.get("turnaround_watch", []) + sec.get("pending_one", []) + sec["candidates"] + sec["failed_screening"] + sec["insufficient_data"]:
            rows.append(
                {
                    "ticker": r["ticker"],
                    "gics_sector": sec["sector"],
                    "sector_rank": r["rank"],
                    "eligible": r["status_bucket"] == "正式合資格",
                    "alphalens_score": r["alphalens_score"],
                    "lawrence_score": r["lawrence_score"],
                    "growth_score": r["growth_score"],
                    "quality_score": r["quality_score"],
                    "valuation_score": r["valuation_score"],
                    "revision_score": r["revision_score"],
                    "moat_score": r["moat_score"],
                    "fair_value": r["fair_value"],
                    "margin_of_safety": r["margin_of_safety"],
                    "completeness_pct": r["completeness_pct"],
                }
            )
    # P1-D Idempotency guard: within the same 14-day biweekly cycle window (start_date <= today < next_date),
    # cross-day retries AND post-data-sync retries MUST NOT accidentally create duplicate sealed cycles
    # unless the user explicitly passes force_new=True.
    as_of_date = str(body.get("as_of_date") or "").strip() or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    curr_dv = str(get_meta("data_version") or "0")
    existing_cycles = list_biweekly_cycles()
    if not force_new and existing_cycles:
        latest = existing_cycles[0]
        c_start = str(latest.get("start_date") or "")
        c_next = str(latest.get("next_date") or "")
        if c_start and c_next and (c_start <= as_of_date < c_next):
            return {
                **latest,
                "already_sealed": True,
                "note": f"目前日期 ({as_of_date}) 仍在已封存雙週週期內 ({c_start} 至 {c_next})，即使跨日或資料更新亦不重複封存；如需強制開新週期請明確傳入 force_new=true",
            }

    custom_cid = f"CYCLE-{as_of_date.replace('-', '')}-{datetime.now(timezone.utc).strftime('%H%M%S')}" if body.get("as_of_date") else None
    saved = save_biweekly_cycle(
        rows=rows,
        alphalens_version=ALPHALENS_SCORE_VERSION,
        lawrence_version=LAWRENCE_VERSION,
        weights={"alphalens": PILLAR_WEIGHTS, "lawrence": LAWRENCE_CONFIG},
        cycle_id=custom_cid,
    )
    set_meta("last_sealed_data_version", curr_dv)
    return {**saved, "already_sealed": False}


@app.patch("/api/research/{ticker}")
def api_update_research(ticker: str, payload: ResearchNoteUpdate) -> Dict[str, Any]:
    sym = _normalize_symbol(ticker)
    return upsert_research_note(
        ticker=sym,
        status=payload.status,
        catalyst_score=payload.catalyst_score,
        catalyst_note=payload.catalyst_note,
        moat_score=payload.moat_score,
        moat_note=payload.moat_note,
    )


# =========================================================
# P1: YAHOO DIAGNOSTICS & LKG CONSENSUS CLOUD SYNC
# =========================================================
@app.get("/api/diagnostics/yahoo")
def api_yahoo_diagnostics(ticker: str = Query("NVDA")) -> Dict[str, Any]:
    """Read-only sanitized probe capturing exact HTTP status & errors from this server's IP."""
    sym = _normalize_symbol(ticker)
    ua = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
    probes: Dict[str, Any] = {}

    # 1. Direct Yahoo v10 quoteSummary without crumb
    try:
        r = requests.get(
            f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{sym}?modules=earningsTrend,financialData",
            headers=ua,
            timeout=12,
        )
        probes["v10_quoteSummary_no_crumb"] = {
            "http_status": r.status_code,
            "body_snippet": r.text[:220],
        }
    except Exception as exc:
        probes["v10_quoteSummary_no_crumb"] = {"error": str(exc)[:220]}

    # 2. fc.yahoo.com cookie + v1/test/getcrumb + v10 with crumb
    try:
        sess = requests.Session()
        sess.headers.update(ua)
        r_fc = sess.get("https://fc.yahoo.com", timeout=10, allow_redirects=True)
        r_cr = sess.get("https://query1.finance.yahoo.com/v1/test/getcrumb", timeout=10)
        crumb = r_cr.text.strip() if r_cr.status_code == 200 else None
        probe_c: Dict[str, Any] = {
            "fc_status": r_fc.status_code,
            "crumb_status": r_cr.status_code,
            "crumb_obtained": bool(crumb and len(crumb) < 40 and "{" not in crumb),
            "crumb_snippet": r_cr.text[:120] if r_cr.status_code != 200 else "[redacted]",
        }
        if probe_c["crumb_obtained"]:
            r_qs = sess.get(
                f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{sym}?modules=earningsTrend,financialData&crumb={crumb}",
                timeout=12,
            )
            probe_c["v10_with_crumb_status"] = r_qs.status_code
            probe_c["v10_with_crumb_snippet"] = r_qs.text[:220]
        probes["crumb_flow"] = probe_c
    except Exception as exc:
        probes["crumb_flow"] = {"error": str(exc)[:220]}

    # 3. yfinance Ticker fast_info + earnings_estimate + eps_trend
    t = yf.Ticker(sym)
    try:
        fi = t.fast_info
        probes["yfinance_fast_info"] = {
            "ok": True,
            "last_price": fi.get("lastPrice"),
            "market_cap": fi.get("marketCap"),
        }
    except Exception as exc:
        probes["yfinance_fast_info"] = {"ok": False, "error": str(exc)[:220]}

    for attr in ("earnings_estimate", "eps_trend", "eps_revisions"):
        try:
            df = getattr(t, attr)
            probes[f"yfinance_{attr}"] = {
                "ok": df is not None and not getattr(df, "empty", True),
                "rows": int(len(df)) if df is not None else 0,
            }
        except Exception as exc:
            probes[f"yfinance_{attr}"] = {"ok": False, "error": str(exc)[:220]}

    return {
        "ticker": sym,
        "tested_at": datetime.now(timezone.utc).isoformat(),
        "probes": probes,
    }


@app.get("/api/consensus/snapshots")
def api_list_consensus_snapshots() -> Dict[str, Any]:
    snaps = consensus_store.list_all_lkg_consensus()
    summary = []
    for sym, rec in sorted(snaps.items()):
        lkg = consensus_store.get_lkg_consensus(sym) or rec
        summary.append(
            {
                "ticker": sym,
                "current_estimate": lkg.get("current_estimate"),
                "forward_revenue_growth": lkg.get("forward_revenue_growth"),
                "forward_eps_growth": lkg.get("forward_eps_growth"),
                "rev_30d_pct": lkg.get("rev_30d_pct"),
                "rev_60d_pct": lkg.get("rev_60d_pct"),
                "rev_90d_pct": lkg.get("rev_90d_pct"),
                "num_analysts": lkg.get("num_analysts"),
                "up_30d": lkg.get("up_30d"),
                "down_30d": lkg.get("down_30d"),
                "source": lkg.get("source"),
                "data_date": lkg.get("data_date"),
                "updated_at": lkg.get("retrieved_at"),
                "age_days": lkg.get("age_days"),
                "stale": bool(lkg.get("stale")),
            }
        )
    return {"count": len(summary), "items": summary}


@app.post("/api/consensus/sync")
def api_sync_consensus_snapshots(
    payload: Dict[str, Any],
    x_sync_token: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    expected_token = os.environ.get("ALPHALENS_SYNC_TOKEN", "").strip()
    if expected_token and (x_sync_token or "").strip() != expected_token:
        raise HTTPException(status_code=401, detail="Invalid X-Sync-Token")

    items = payload.get("items") or []
    if not isinstance(items, list) or not items:
        raise HTTPException(status_code=400, detail="items must be a non-empty list of consensus snapshots")

    res = consensus_store.bulk_import_lkg_snapshots(items)

    # Immediately hydrate cached live stocks so Screener, Detail, and Industry Top 10 reflect synced consensus
    updated_cache: List[str] = []
    for sym in res["imported"]:
        entry = load_cached_stock(sym)
        if not entry:
            continue
        st = entry["stock"]
        lkg = consensus_store.get_lkg_consensus(sym)
        if not lkg:
            continue
        try:
            ar = AnalystRevisionData.model_validate(lkg)
            st.analyst_revisions = ar
            if st.revenue_growth_detail and ar.forward_revenue_growth is not None:
                st.revenue_growth_detail.forward_growth = ar.forward_revenue_growth
            if st.eps_growth_detail and ar.forward_eps_growth is not None:
                st.eps_growth_detail.forward_growth = ar.forward_eps_growth
            if lkg.get("forward_pe") is not None:
                st.forward_pe = round(float(lkg["forward_pe"]), 2)
            elif st.price and ar.forward_eps and ar.forward_eps > 0:
                st.forward_pe = round(st.price / ar.forward_eps, 2)
            if st.peg_detail:
                if lkg.get("forward_peg") is not None:
                    st.peg_detail.vendor_peg = round(float(lkg["forward_peg"]), 2)
                if st.forward_pe and ar.forward_eps_growth and ar.forward_eps_growth > 1.0:
                    fwd_g = (
                        (ar.forward_eps_growth + ar.next_fy_eps_growth) / 2.0
                        if (ar.next_fy_eps_growth and ar.next_fy_eps_growth > 0)
                        else ar.forward_eps_growth
                    )
                    st.peg_detail.forward_peg = round(st.forward_pe / fwd_g, 2)
                    st.peg_ratio = st.peg_detail.forward_peg
            save_stock_cache(st, is_live=bool(entry.get("is_live", True)))
            updated_cache.append(sym)
        except Exception:
            continue

    _bump_data_version()
    res["hydrated_cache_count"] = len(updated_cache)
    res["sync_state"] = get_sync_state()
    return res


# =========================================================
# P2: EVIDENCE-BASED AI FUNDAMENTAL RESEARCH ASSISTANT
# =========================================================
@app.post("/api/research/{ticker}/ai-assist")
def api_ai_research_assist(ticker: str, force: bool = Query(False)) -> Dict[str, Any]:
    """Generate evidence-backed Catalysts & Moat AI suggestion (reuses unexpired <7d suggestion unless force=True)."""
    sym = _normalize_symbol(ticker)
    if not force:
        existing = get_ai_suggestion(sym)
        if existing and existing.get("status") == "suggested" and existing.get("generated_at"):
            try:
                gen_dt = datetime.fromisoformat(existing["generated_at"].replace("Z", "+00:00"))
                if (datetime.now(timezone.utc) - gen_dt).days < 7:
                    return {**existing, "reused": True}
            except Exception:
                pass
    try:
        stock = get_stock(sym, refresh=False)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    medians = _compute_sector_medians(get_universe())
    sec = normalize_gics_sector(stock.gics_sector or stock.sector)
    analysis = _analyze(stock, sector_medians=medians.get(sec), research_note=get_research_note(sym))
    suggestion = generate_ai_research_suggestion(analysis)
    saved = save_ai_suggestion(sym, suggestion.model_dump())
    return {**saved, "reused": False}


@app.post("/api/research/{ticker}/ai-confirm")
def api_ai_research_confirm(ticker: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Explicit user confirmation: commits AI suggestion (or user-adjusted values) into official research_notes with audit trail."""
    sym = _normalize_symbol(ticker)
    sug = get_ai_suggestion(sym)
    if not sug:
        raise HTTPException(status_code=404, detail="找不到此標的的 AI 研究建議，請先產生建議")
    prev_note = get_research_note(sym)
    body = payload or {}
    cat_score = body.get("catalyst_score", sug.get("suggested_catalyst_score"))
    moat_score = body.get("moat_score", sug.get("suggested_moat_score"))
    modified = (
        ("catalyst_score" in body and body.get("catalyst_score") != sug.get("suggested_catalyst_score"))
        or ("moat_score" in body and body.get("moat_score") != sug.get("suggested_moat_score"))
    )
    confirmed_source = "user_modified_ai" if modified else "user_adopted_ai"
    cat_note = body.get("catalyst_note", f"[已確認 AI 建議] {sug.get('catalyst_rationale', '')}")
    moat_note = body.get("moat_note", f"[已確認 AI 建議] {sug.get('moat_rationale', '')}")
    note = upsert_research_note(
        ticker=sym,
        status=body.get("status", "已完成"),
        catalyst_score=float(cat_score) if cat_score is not None else None,
        catalyst_note=str(cat_note),
        moat_score=float(moat_score) if moat_score is not None else None,
        moat_note=str(moat_note),
    )
    # Record prior values, confirmation timestamp, and source on suggestion audit record
    sug_updated = dict(sug)
    sug_updated["status"] = "confirmed"
    sug_updated["confirmed_at"] = datetime.now(timezone.utc).isoformat()
    sug_updated["confirmed_source"] = confirmed_source
    sug_updated["prev_catalyst_score"] = prev_note.get("catalyst_score")
    sug_updated["prev_moat_score"] = prev_note.get("moat_score")
    updated_sug = save_ai_suggestion(sym, sug_updated)
    _bump_data_version()
    return {"research_note": note, "ai_suggestion": updated_sug}


@app.post("/api/research/{ticker}/ai-dismiss")
def api_ai_research_dismiss(ticker: str) -> Dict[str, Any]:
    sym = _normalize_symbol(ticker)
    updated = update_ai_suggestion_status(sym, "dismissed")
    return {"dismissed": True, "ai_suggestion": updated}


@app.get("/api/export")
def export_research_data(format: str = Query("csv", description="csv, excel, json")) -> Response:
    analyzed = _analyze_universe()
    notes = list_all_research_notes()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")

    if format == "json":
        payload = {
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "sync_state": get_sync_state(),
            "versions": {"alphalens": ALPHALENS_SCORE_VERSION, "lawrence": LAWRENCE_VERSION},
            "universe_count": len(analyzed),
            "stocks": [x.model_dump() for x in analyzed],
            "research_notes": notes,
            "watchlist": list_watchlist(),
            "biweekly_cycles": list_biweekly_cycles(),
        }
        return Response(
            content=json.dumps(payload, ensure_ascii=False, indent=2),
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="alphalens_backup_{stamp}.json"'},
        )

    buf = io.StringIO()
    # UTF-8 BOM for clean Excel Traditional Chinese display
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow([
        "Ticker", "Company", "GICS Sector", "Price", "Trade Date", "Market Cap ($B)", "Market Cap Method",
        "AlphaLens Score", "AlphaLens Grade", "Lawrence Eligible", "Lawrence Screening (Pass/Fail/Missing)",
        "Lawrence Score", "Lawrence Covered Weight (%)", "Rev Growth 1Y (%)", "Rev CAGR 3Y (%)", "Rev CAGR 5Y (%)",
        "EPS Growth 1Y (%)", "EPS CAGR 3Y (%)", "FCF Annual ($B)", "ROIC 3Y Avg (%)",
        "ROA (%)", "D/E (x)", "P/E", "Fwd P/E", "PEG", "EPS Rev 30d (%)",
        "Fair Value", "Margin of Safety (%)", "Data Completeness (%)",
        "Research Status", "Catalyst Score", "Moat Score", "Data Source",
    ])
    for x in analyzed:
        rg = x.revenue_growth_detail
        eg = x.eps_growth_detail
        cf = x.cash_flow_detail
        rc = x.roic_detail
        ar = x.analyst_revisions
        rn = notes.get(x.ticker, {})
        writer.writerow([
            x.ticker, x.name, x.gics_sector, x.price, x.trade_date or "",
            round(x.market_cap / 1e9, 2) if x.market_cap else "",
            x.market_cap_detail.label if x.market_cap_detail else "",
            x.score.total, x.score.grade, "YES" if x.lawrence.eligible else "NO",
            f"{x.lawrence.passed_count}通/{x.lawrence.failed_count}未達/{x.lawrence.insufficient_count}缺",
            x.lawrence.total_score, x.lawrence.covered_weight_pct,
            rg.annual_1y if rg else "", rg.cagr_3y if rg else "", rg.cagr_5y if rg else "",
            eg.annual_1y if eg else "", eg.cagr_3y if eg else "",
            round(cf.annual_fcf / 1e9, 2) if (cf and cf.annual_fcf is not None) else "",
            rc.avg_3y if rc else "", x.roa if x.roa is not None else "",
            x.debt_to_equity if x.debt_to_equity is not None else "",
            x.pe_ratio if x.pe_ratio is not None else "",
            x.forward_pe if x.forward_pe is not None else "",
            x.peg_ratio if x.peg_ratio is not None else "",
            ar.rev_30d_pct if ar else "",
            x.valuation.blended_fair_value if x.valuation.blended_fair_value is not None else "",
            x.valuation.margin_of_safety_pct if x.valuation.margin_of_safety_pct is not None else "",
            x.data_quality.completeness_pct,
            rn.get("status", "未評估"),
            rn.get("catalyst_score", ""),
            rn.get("moat_score", ""),
            x.data_source,
        ])

    ext = "xls" if format == "excel" else "csv"
    mime = "application/vnd.ms-excel; charset=utf-8" if format == "excel" else "text/csv; charset=utf-8"
    return Response(
        content=buf.getvalue().encode("utf-8"),
        media_type=mime,
        headers={"Content-Disposition": f'attachment; filename="alphalens_research_{stamp}.{ext}"'},
    )


# =========================================================
# SAVED FILTERS & WATCHLIST
# =========================================================
@app.get("/api/saved-filters")
def api_list_saved_filters() -> List[Dict[str, Any]]:
    return list_saved_filters()


@app.post("/api/saved-filters")
def api_save_filter(payload: SavedFilterCreate) -> Dict[str, Any]:
    if not payload.name.strip():
        raise HTTPException(status_code=400, detail="請輸入篩選條件名稱")
    return save_custom_filter(payload.name, payload.filters)


@app.delete("/api/saved-filters/{filter_id}")
def api_delete_saved_filter(filter_id: int) -> Dict[str, Any]:
    ok = delete_saved_filter(filter_id)
    if not ok:
        raise HTTPException(status_code=404, detail="找不到此已儲存篩選條件")
    return {"deleted": True}


@app.get("/api/watchlist")
def api_list_watchlist() -> Dict[str, Any]:
    entries = list_watchlist()
    medians = _compute_sector_medians(get_universe())
    enriched = []
    for entry in entries:
        try:
            st = get_stock(entry["ticker"], refresh=False)
            sec = normalize_gics_sector(st.gics_sector or st.sector)
            analysis = _analyze(st, sector_medians=medians.get(sec)).model_dump()
        except Exception:
            analysis = None
        enriched.append({**entry, "stock": analysis})
    return {"items": enriched}


@app.post("/api/watchlist")
def api_add_watchlist(payload: WatchlistItemCreate) -> Dict[str, Any]:
    symbol = _normalize_symbol(payload.ticker)
    try:
        stock = get_stock(symbol, refresh=False)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    entry = upsert_watchlist(stock.ticker, payload.target_price, payload.note or "")
    return {**entry, "stock": _analyze(stock).model_dump()}


@app.patch("/api/watchlist/{ticker}")
def api_update_watchlist(ticker: str, payload: WatchlistItemUpdate) -> Dict[str, Any]:
    updated = update_watchlist_item(ticker, payload.target_price, payload.note)
    if not updated:
        raise HTTPException(status_code=404, detail="自選股清單中找不到此股票")
    return updated


@app.delete("/api/watchlist/{ticker}")
def api_delete_watchlist(ticker: str) -> Dict[str, Any]:
    ok = remove_watchlist(ticker)
    if not ok:
        raise HTTPException(status_code=404, detail="自選股清單中找不到此股票")
    return {"deleted": True, "ticker": ticker.upper()}


# Serve frontend assets
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "index.html"))


@app.get("/manifest.webmanifest")
def serve_manifest() -> FileResponse:
    return FileResponse(
        str(FRONTEND_DIR / "manifest.webmanifest"),
        media_type="application/manifest+json",
    )


@app.get("/sw.js")
def serve_service_worker() -> FileResponse:
    return FileResponse(
        str(FRONTEND_DIR / "sw.js"),
        media_type="application/javascript",
        headers={
            "Service-Worker-Allowed": "/",
            "Cache-Control": "no-cache, no-store, must-revalidate",
        },
    )
