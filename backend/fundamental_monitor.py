"""AlphaLens Fundamental Monitoring, Company Deduplication, Red Flags & Biweekly Report Engine.

Implements:
- P0-3: Same-company multi-class deduplication (e.g., GOOG / GOOGL occupy ONLY ONE ranking slot).
- Feature 2: Fundamental Change Monitor (cycle-over-cycle score delta & concrete fundamental reasons).
- Feature 3: Fundamental Red Flags (6 automated warning signals for manual review, NEVER altering scoring weights).
- Feature 4: One-Click Biweekly Research Report (JSON + Markdown export).

Strictly fundamental — zero technical indicators, VCP, options, or auto-trading.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .gics import GICS_SECTORS, GICS_ZH
from .models import FundamentalRedFlag, StockAnalysis, StockMetrics

# Fallback dual-class issuer grouping if SEC CIK is not yet cached
KNOWN_DUAL_CLASS_GROUPS: Dict[str, str] = {
    "GOOG": "ISSUER:ALPHABET",
    "GOOGL": "ISSUER:ALPHABET",
    "BRK-A": "ISSUER:BERKSHIRE",
    "BRK-B": "ISSUER:BERKSHIRE",
    "BRK.A": "ISSUER:BERKSHIRE",
    "BRK.B": "ISSUER:BERKSHIRE",
    "FOX": "ISSUER:FOXCORP",
    "FOXA": "ISSUER:FOXCORP",
    "NWS": "ISSUER:NEWSCORP",
    "NWSA": "ISSUER:NEWSCORP",
    "BF-A": "ISSUER:BROWNFORMAN",
    "BF-B": "ISSUER:BROWNFORMAN",
    "LEN": "ISSUER:LENNAR",
    "LEN-B": "ISSUER:LENNAR",
    "HEI": "ISSUER:HEICO",
    "HEI-A": "ISSUER:HEICO",
    "UHAL": "ISSUER:UHAUL",
    "UHAL-B": "ISSUER:UHAUL",
    "Z": "ISSUER:ZILLOW",
    "ZG": "ISSUER:ZILLOW",
    "UA": "ISSUER:UNDERARMOUR",
    "UAA": "ISSUER:UNDERARMOUR",
}

# Preferred canonical primary share class when scores tie
PREFERRED_SHARE_CLASS: Dict[str, int] = {
    "GOOGL": 2,
    "GOOG": 1,
    "BRK-B": 2,
    "BRK-A": 1,
    "FOXA": 2,
    "FOX": 1,
    "NWSA": 2,
    "NWS": 1,
    "BF-B": 2,
    "BF-A": 1,
    "LEN": 2,
    "LEN-B": 1,
    "HEI": 2,
    "HEI-A": 1,
}


def canonical_company_key(stock: StockMetrics) -> str:
    """Identify the underlying company across dual/multi share classes (e.g. GOOG & GOOGL -> same key)."""
    sym = (stock.ticker or "").upper().strip()
    if stock.quality and stock.quality.sec_cik:
        cik = str(stock.quality.sec_cik).strip().lstrip("0")
        if cik:
            return f"CIK:{cik.zfill(10)}"
    if sym in KNOWN_DUAL_CLASS_GROUPS:
        return KNOWN_DUAL_CLASS_GROUPS[sym]
    return f"TICKER:{sym}"


def deduplicate_company_rankings(
    items: List[StockAnalysis],
    user_preferred: Optional[Dict[str, str]] = None,
    prev_primary_by_company: Optional[Dict[str, str]] = None,
) -> Tuple[List[StockAnalysis], Dict[str, List[str]], List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """Ensure one company occupies ONLY ONE ranking slot while preserving all share-class data.

    Representative share-class selection priority (strictly per AlphaLens spec):
      1. User-designated primary share class (if set and eligible; or if none eligible, user-designated).
      2. Previous cycle's representative share class (if still eligible in this cycle).
      3. Alphabetical order of eligible tickers (changeable display default, never cross-class cherry-picking).
         If no share class is eligible, alphabetical among members (or prior representative if present).

    Returns:
      - kept_items: deduplicated StockAnalysis list
      - merged_map: winner_ticker -> list of sibling share-class tickers
      - dedup_notes: summary list for transparency in UI & biweekly report
      - group_meta: winner_ticker -> {company_key, selection_basis, share_classes: [...]}
    """
    groups: Dict[str, List[StockAnalysis]] = {}
    for item in items:
        key = canonical_company_key(item)
        groups.setdefault(key, []).append(item)

    winners: Dict[str, StockAnalysis] = {}
    merged_map: Dict[str, List[str]] = {}
    dedup_notes: List[Dict[str, Any]] = []
    group_meta: Dict[str, Dict[str, Any]] = {}
    u_pref = {k: str(v).upper().strip() for k, v in (user_preferred or {}).items()}
    p_prev = {k: str(v).upper().strip() for k, v in (prev_primary_by_company or {}).items()}

    for key, members in groups.items():
        if len(members) == 1:
            m0 = members[0]
            winners[m0.ticker] = m0
            group_meta[m0.ticker] = {
                "company_key": key,
                "selection_basis": "單一股類",
                "share_classes": [],
            }
            continue

        eligible_members = [m for m in members if m.lawrence.eligible]
        pool = eligible_members if eligible_members else members
        pool_by_ticker = {m.ticker.upper(): m for m in pool}

        pref_t = u_pref.get(key)
        prev_t = p_prev.get(key)

        if pref_t and pref_t in pool_by_ticker:
            winner = pool_by_ticker[pref_t]
            basis = f"使用者指定且合資格之代表股類 ({winner.ticker})" if eligible_members else f"使用者指定代表股類 ({winner.ticker})"
        elif prev_t and prev_t in pool_by_ticker:
            winner = pool_by_ticker[prev_t]
            basis = f"沿用上一輪仍合資格之代表股類 ({winner.ticker})" if eligible_members else f"沿用上一輪代表股類 ({winner.ticker})"
        else:
            winner = sorted(pool, key=lambda x: x.ticker.upper())[0]
            basis = f"首次無指定，依合資格代號字母順序預設 ({winner.ticker}，可更改)" if eligible_members else f"依代號字母順序預設 ({winner.ticker}，可更改)"

        others_objs = [m for m in sorted(members, key=lambda x: x.ticker.upper()) if m.ticker != winner.ticker]
        others = [m.ticker for m in others_objs]
        winners[winner.ticker] = winner
        merged_map[winner.ticker] = others
        share_classes_detail = [
            {
                "ticker": m.ticker,
                "is_primary": m.ticker == winner.ticker,
                "price": m.price,
                "market_cap": m.market_cap,
                "eligible": m.lawrence.eligible,
                "status_bucket": m.lawrence.status_bucket,
                "lawrence_score": m.lawrence.total_score,
                "lawrence_max_available": m.lawrence.max_available_score,
                "alphalens_score": m.score.total,
                "fair_value": m.valuation.blended_fair_value,
            }
            for m in sorted(members, key=lambda x: (0 if x.ticker == winner.ticker else 1, x.ticker.upper()))
        ]
        group_meta[winner.ticker] = {
            "company_key": key,
            "selection_basis": basis,
            "share_classes": share_classes_detail,
        }
        dedup_notes.append(
            {
                "company_key": key,
                "primary_ticker": winner.ticker,
                "company_name": winner.zh_name or winner.name,
                "merged_tickers": others,
                "selection_basis": basis,
                "gics_sector": winner.gics_sector,
                "note": f"同公司合併：{', '.join(others)} 與 {winner.ticker} 屬同一發行人 ({key})，僅佔 1 個排名（{basis}）",
            }
        )

    kept_items = [x for x in items if x.ticker in winners]
    return kept_items, merged_map, dedup_notes, group_meta


# =========================================================
# FEATURE 3: FUNDAMENTAL RED FLAGS (NEVER ALTERS SCORING WEIGHTS)
# =========================================================
def detect_fundamental_red_flags(stock: StockMetrics) -> List[FundamentalRedFlag]:
    """Detect the 6 fundamental warning signals strictly for manual review."""
    flags: List[FundamentalRedFlag] = []
    hist = stock.historical or []
    qtrs = stock.quarterly or []

    # 1. 營收增長連續兩季放緩 (Revenue growth decelerating for 2 consecutive quarters)
    q_rev_yoy: List[Tuple[str, float]] = []
    if len(qtrs) >= 7:
        for i in range(4, len(qtrs)):
            curr_q = qtrs[i]
            prev_q = qtrs[i - 4]
            if curr_q.revenue is not None and prev_q.revenue is not None and prev_q.revenue > 0:
                yoy = round(((curr_q.revenue / prev_q.revenue) - 1.0) * 100.0, 2)
                q_rev_yoy.append((curr_q.period, yoy))
    if len(q_rev_yoy) >= 3:
        (p1, g1), (p2, g2), (p3, g3) = q_rev_yoy[-3], q_rev_yoy[-2], q_rev_yoy[-1]
        if g1 > g2 > g3 and (g1 - g3) >= 1.5:
            flags.append(
                FundamentalRedFlag(
                    key="rev_growth_decel_2q",
                    label="營收增長連續兩季放緩",
                    severity="high" if (g1 - g3) >= 8.0 or g3 < 0 else "medium",
                    detail=f"季度營收 YoY 連續兩季放緩：{p1} ({g1:+.1f}%) → {p2} ({g2:+.1f}%) → {p3} ({g3:+.1f}%)",
                    rule="季度營收按年增速連續兩季下降且累計降幅 ≥ 1.5 個百分點",
                    prev_value=f"{g1:+.1f}% ({p1})",
                    curr_value=f"{g3:+.1f}% ({p3})",
                    source=qtrs[-1].source if qtrs else "SEC EDGAR 10-Q",
                    threshold_status="已設門檻",
                    metric_value=f"{g1:+.1f}% → {g2:+.1f}% → {g3:+.1f}%",
                    period=f"{p1} → {p3}",
                )
            )
    elif len(hist) >= 4:
        ann_g: List[Tuple[str, float]] = []
        for i in range(1, len(hist)):
            if hist[i].revenue and hist[i - 1].revenue and hist[i - 1].revenue > 0:
                ann_g.append((f"FY{hist[i].year}", round(((hist[i].revenue / hist[i - 1].revenue) - 1.0) * 100.0, 2)))
        if len(ann_g) >= 3:
            (p1, g1), (p2, g2), (p3, g3) = ann_g[-3], ann_g[-2], ann_g[-1]
            if g1 > g2 > g3 and (g1 - g3) >= 3.0:
                flags.append(
                    FundamentalRedFlag(
                        key="rev_growth_decel_2q",
                        label="營收增長連續放緩",
                        severity="medium",
                        detail=f"年度營收增速連續兩年放緩：{p1} ({g1:+.1f}%) → {p2} ({g2:+.1f}%) → {p3} ({g3:+.1f}%)",
                        rule="季度期數不足，改以年度營收增速連續兩年下降且累計降幅 ≥ 3.0 個百分點",
                        prev_value=f"{g1:+.1f}% ({p1})",
                        curr_value=f"{g3:+.1f}% ({p3})",
                        source=hist[-1].source if hist else "SEC EDGAR 10-K",
                        threshold_status="已設門檻",
                        metric_value=f"{g1:+.1f}% → {g2:+.1f}% → {g3:+.1f}%",
                        period=f"{p1} → {p3}",
                    )
                )

    # 2. 毛利率持續下降 (Gross margin consistently declining)
    q_gm = [(q.period, q.gross_margin) for q in qtrs if q.gross_margin is not None]
    h_gm = [(f"FY{h.year}", h.gross_margin) for h in hist if h.gross_margin is not None]
    gm_flagged = False
    if len(q_gm) >= 3:
        (p1, m1), (p2, m2), (p3, m3) = q_gm[-3], q_gm[-2], q_gm[-1]
        if m1 > m2 > m3 and (m1 - m3) >= 1.5:
            gm_flagged = True
            flags.append(
                FundamentalRedFlag(
                    key="gross_margin_declining",
                    label="毛利率持續下降",
                    severity="high" if (m1 - m3) >= 4.0 else "medium",
                    detail=f"近三季毛利率連續下滑：{p1} ({m1:.1f}%) → {p2} ({m2:.1f}%) → {p3} ({m3:.1f}%)",
                    rule="近三季毛利率連續收窄且累計下降 ≥ 1.5 個百分點",
                    prev_value=f"{m1:.1f}% ({p1})",
                    curr_value=f"{m3:.1f}% ({p3})",
                    source=qtrs[-1].source if qtrs else "SEC EDGAR 10-Q",
                    threshold_status="已設門檻",
                    metric_value=f"{m1:.1f}% → {m3:.1f}%",
                    period=f"{p1} → {p3}",
                )
            )
    if not gm_flagged and len(h_gm) >= 3:
        (p1, m1), (p2, m2), (p3, m3) = h_gm[-3], h_gm[-2], h_gm[-1]
        if m1 > m2 > m3 and (m1 - m3) >= 1.5:
            flags.append(
                FundamentalRedFlag(
                    key="gross_margin_declining",
                    label="毛利率持續下降",
                    severity="high" if (m1 - m3) >= 4.0 else "medium",
                    detail=f"近三年毛利率連續下滑：{p1} ({m1:.1f}%) → {p2} ({m2:.1f}%) → {p3} ({m3:.1f}%)",
                    rule="近三個完整財年毛利率連續收窄且累計下降 ≥ 1.5 個百分點",
                    prev_value=f"{m1:.1f}% ({p1})",
                    curr_value=f"{m3:.1f}% ({p3})",
                    source=hist[-1].source if hist else "SEC EDGAR 10-K",
                    threshold_status="已設門檻",
                    metric_value=f"{m1:.1f}% → {m3:.1f}%",
                    period=f"{p1} → {p3}",
                )
            )

    # 3. EPS 預測下調 (Analyst EPS consensus revised downward)
    ar = stock.analyst_revisions
    if ar and not ar.stale:
        r30 = ar.rev_30d_pct
        r90 = ar.rev_90d_pct
        up30 = ar.up_30d or 0
        dn30 = ar.down_30d or 0
        if (r30 is not None and r30 <= -2.0) or (r30 is not None and r30 < -0.5 and dn30 > up30) or (r90 is not None and r90 <= -5.0):
            metric_txt = f"30d {r30:+.2f}%" if r30 is not None else f"90d {r90:+.2f}%"
            breadth = f"（上調 {up30} / 下調 {dn30}）" if (up30 + dn30) > 0 else ""
            flags.append(
                FundamentalRedFlag(
                    key="eps_revision_down",
                    label="EPS 預測下調",
                    severity="high" if (r30 is not None and r30 <= -5.0) or (r90 is not None and r90 <= -10.0) else "medium",
                    detail=f"分析員當期財年 EPS 共識下調：{metric_txt}{breadth}",
                    rule="同財年 EPS 共識 30 日下修 ≤ -2%（或下調人數多於上調且 < -0.5%），或 90 日下修 ≤ -5%",
                    prev_value=f"${ar.days_30_ago:.2f}" if ar.days_30_ago is not None else None,
                    curr_value=f"${ar.current_estimate:.2f}" if ar.current_estimate is not None else None,
                    source=ar.source or "Yahoo Finance 分析員共識",
                    threshold_status="已設門檻",
                    metric_value=metric_txt,
                    period=ar.fiscal_year_label,
                )
            )

    # 4. FCF 由正轉負 (Annual FCF OCF - CapEx turned from positive to negative)
    if len(hist) >= 2:
        prev_h, curr_h = hist[-2], hist[-1]
        prev_fcf = (
            round(prev_h.operating_cash_flow - abs(prev_h.capex), 2)
            if (prev_h.operating_cash_flow is not None and prev_h.capex is not None)
            else prev_h.free_cash_flow
        )
        curr_fcf = (
            round(curr_h.operating_cash_flow - abs(curr_h.capex), 2)
            if (curr_h.operating_cash_flow is not None and curr_h.capex is not None)
            else curr_h.free_cash_flow
        )
        if prev_fcf is not None and curr_fcf is not None and prev_fcf > 0 and curr_fcf <= 0:
            flags.append(
                FundamentalRedFlag(
                    key="fcf_positive_to_negative",
                    label="FCF 由正轉負",
                    severity="high",
                    detail=f"標準年度 FCF (OCF − CapEx) 由正轉負：FY{prev_h.year} (${prev_fcf/1e9:.2f}B) → FY{curr_h.year} (${curr_fcf/1e9:.2f}B)",
                    rule="同一標準年度口徑 (OCF − CapEx) 由上財年 > 0 轉為本財年 ≤ 0",
                    prev_value=f"${prev_fcf/1e9:.2f}B (FY{prev_h.year})",
                    curr_value=f"${curr_fcf/1e9:.2f}B (FY{curr_h.year})",
                    source=curr_h.source or "SEC EDGAR 10-K",
                    threshold_status="已設門檻",
                    metric_value=f"${prev_fcf/1e9:.2f}B → ${curr_fcf/1e9:.2f}B",
                    period=f"FY{prev_h.year} → FY{curr_h.year}",
                )
            )

    # 5. 負債急升 (Rapid surge in total debt / leverage)
    if len(hist) >= 2:
        prev_h, curr_h = hist[-2], hist[-1]
        d_prev, d_curr = prev_h.total_debt, curr_h.total_debt
        de_prev, de_curr = prev_h.debt_to_equity, curr_h.debt_to_equity
        debt_yoy = ((d_curr / d_prev) - 1.0) * 100.0 if (d_prev and d_prev > 0 and d_curr is not None) else None
        de_jump = (de_curr - de_prev) if (de_curr is not None and de_prev is not None) else None
        if (debt_yoy is not None and debt_yoy >= 30.0 and ((de_jump is not None and de_jump >= 0.25) or (de_curr is not None and de_curr >= 1.0))) or (de_jump is not None and de_jump >= 0.5):
            parts = []
            if debt_yoy is not None:
                parts.append(f"總負債年增 {debt_yoy:+.1f}%")
            if de_prev is not None and de_curr is not None:
                parts.append(f"D/E {de_prev:.2f}x → {de_curr:.2f}x")
            flags.append(
                FundamentalRedFlag(
                    key="debt_surge",
                    label="負債急升",
                    severity="high" if (debt_yoy is not None and debt_yoy >= 50.0) or (de_jump is not None and de_jump >= 0.8) else "medium",
                    detail="；".join(parts),
                    rule="總負債年增 ≥ 30%（且 D/E 升 ≥ 0.25x 或 ≥ 1.0x），或 D/E 單年急升 ≥ 0.50x",
                    prev_value=f"${d_prev/1e9:.2f}B" if d_prev is not None else (f"D/E {de_prev:.2f}x" if de_prev is not None else None),
                    curr_value=f"${d_curr/1e9:.2f}B" if d_curr is not None else (f"D/E {de_curr:.2f}x" if de_curr is not None else None),
                    source=curr_h.source or "SEC EDGAR 10-K",
                    threshold_status="已設門檻",
                    metric_value=f"{debt_yoy:+.1f}%" if debt_yoy is not None else f"D/E +{de_jump:.2f}x",
                    period=f"FY{prev_h.year} → FY{curr_h.year}",
                )
            )

    # 6. 股份大幅稀釋 (Significant share dilution >= 3% YoY)
    dil_1y = stock.shareholder_detail.share_dilution_1y if stock.shareholder_detail else None
    if dil_1y is None and len(hist) >= 2 and hist[-1].shares_diluted and hist[-2].shares_diluted and hist[-2].shares_diluted > 0:
        dil_1y = round(((hist[-1].shares_diluted / hist[-2].shares_diluted) - 1.0) * 100.0, 2)
    if dil_1y is not None and dil_1y >= 3.0:
        flags.append(
            FundamentalRedFlag(
                key="share_dilution",
                label="股份大幅稀釋",
                severity="high" if dil_1y >= 6.0 else "medium",
                detail=f"近一財年稀釋股數年增 {dil_1y:+.2f}%（高於 3% 警戒線），須留意 SBC 或增發稀釋股東權益",
                rule="稀釋加權平均股數按年增長 ≥ 3.0%",
                prev_value=f"{hist[-2].shares_diluted/1e6:.1f}M" if (len(hist) >= 2 and hist[-2].shares_diluted) else None,
                curr_value=f"{hist[-1].shares_diluted/1e6:.1f}M" if (len(hist) >= 1 and hist[-1].shares_diluted) else None,
                source=hist[-1].source if hist else "SEC EDGAR 10-K",
                threshold_status="已設門檻",
                metric_value=f"{dil_1y:+.2f}%",
                period=f"FY{hist[-2].year} → FY{hist[-1].year}" if len(hist) >= 2 else None,
            )
        )

    return flags


# =========================================================
# FEATURE 2: FUNDAMENTAL CHANGE MONITOR (CYCLE-OVER-CYCLE)
# =========================================================
def compute_fundamental_changes(
    analyzed: List[StockAnalysis],
    prev_snaps: Dict[str, Dict[str, Any]],
    baseline_cycle: Optional[Dict[str, Any]] = None,
    user_preferred: Optional[Dict[str, str]] = None,
    prev_primary_by_company: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Compare current fundamental scores vs previous biweekly cycle on comparable rated dimensions."""
    deduped, merged_map, _, _ = deduplicate_company_rankings(
        analyzed,
        user_preferred=user_preferred,
        prev_primary_by_company=prev_primary_by_company,
    )
    changes: List[Dict[str, Any]] = []

    dim_fields = [
        ("growth", "growth_score", "成長與盈利"),
        ("quality", "quality_score", "財務品質／FCF／ROIC"),
        ("valuation", "valuation_score", "估值合理度"),
        ("revision_catalyst", "revision_score", "盈利修正與催化"),
        ("competitive_position", "moat_score", "護城河／競爭地位"),
    ]

    for x in deduped:
        # Match previous snapshot by primary ticker OR any sibling ticker of the same company
        prev = prev_snaps.get(x.ticker)
        if not prev:
            for sib in merged_map.get(x.ticker, []):
                if sib in prev_snaps:
                    prev = prev_snaps[sib]
                    break
        dims_nullable = {d.key: (None if d.unrated else d.earned_points) for d in x.lawrence.dimensions}

        if prev and prev.get("lawrence_score") is not None:
            # Guard: sync outage / failed fetch is NOT business deterioration!
            if x.data_quality and x.data_quality.overall_status == "failed":
                changes.append(
                    {
                        "ticker": x.ticker,
                        "name": x.zh_name or x.name,
                        "gics_sector": x.gics_sector,
                        "sector_label": GICS_ZH.get(x.gics_sector, x.gics_sector),
                        "prev_score": round(float(prev["lawrence_score"]), 1),
                        "curr_score": round(float(x.lawrence.total_score), 1),
                        "delta": 0.0,
                        "raw_delta": round(float(x.lawrence.total_score) - float(prev["lawrence_score"]), 1),
                        "alphalens_prev": round(float(prev["alphalens_score"]), 1) if prev.get("alphalens_score") is not None else None,
                        "alphalens_curr": x.score.total,
                        "direction": "pending_recheck",
                        "change_tag": "待核對",
                        "reasons": ["本輪資料同步失敗，不計入業務惡化，請重新同步核對"],
                        "reason_summary": "本輪資料同步失敗（待核對，非業務惡化）",
                        "prev_eligible": bool(prev.get("eligible")),
                        "curr_eligible": x.lawrence.eligible,
                        "status_bucket": x.lawrence.status_bucket,
                        "red_flag_count": x.red_flag_count,
                        "merged_tickers": merged_map.get(x.ticker, []),
                        "source": x.data_source,
                    }
                )
                continue

            prev_score = round(float(prev["lawrence_score"]), 1)
            curr_score = round(float(x.lawrence.total_score), 1)
            raw_delta = round(curr_score - prev_score, 1)

            # Compare ONLY common rated dimensions when coverage differs (e.g. 80 vs 100)
            common_prev = 0.0
            common_curr = 0.0
            common_dims = 0
            newly_filled: List[str] = []
            reasons: List[str] = []

            for d_key, snap_col, d_label in dim_fields:
                p_val = prev.get(snap_col)
                c_val = dims_nullable.get(d_key)
                if p_val is not None and c_val is not None:
                    common_dims += 1
                    common_prev += float(p_val)
                    common_curr += float(c_val)
                    diff = float(c_val) - float(p_val)
                    if abs(diff) >= 0.8:
                        reasons.append(f"{d_label}{'改善' if diff > 0 else '轉弱'} ({diff:+.1f})")
                elif p_val is None and c_val is not None:
                    newly_filled.append(f"補齊{d_label} (+{float(c_val):.1f})")

            comparable_delta = round(common_curr - common_prev, 1) if common_dims > 0 else raw_delta
            is_fill_only = bool(newly_filled) and abs(comparable_delta) <= 0.2

            prev_elig = bool(prev.get("eligible"))
            if x.lawrence.eligible and not prev_elig:
                reasons.insert(0, "新通過 8/8 硬性初篩")
                tag = "新入榜"
            elif prev_elig and not x.lawrence.eligible:
                if x.lawrence.failed_count > 0:
                    reasons.insert(0, f"跌出正式初篩（{x.lawrence.status_bucket}）")
                    tag = "跌出"
                else:
                    reasons.insert(0, f"缺項或 N/M 待核對（{x.lawrence.status_bucket}）")
                    tag = "待核對"
            elif is_fill_only:
                reasons = newly_filled + reasons
                tag = "補齊資料"
            elif comparable_delta > 0.2:
                tag = "上升"
            elif comparable_delta < -0.2:
                tag = "下降"
            else:
                tag = "持平"

            if x.red_flags and comparable_delta < 0:
                reasons.append(f"觸發警報：{x.red_flags[0].label}")

            if not reasons:
                if comparable_delta > 0:
                    reasons.append("多項財務與估值微幅改善")
                elif comparable_delta < 0:
                    reasons.append("部分指標微幅轉弱")
                else:
                    reasons.append("基本面維持穩定")

            direction = (
                "data_filled" if is_fill_only
                else ("improved" if comparable_delta > 0.2 else ("deteriorated" if comparable_delta < -0.2 else "unchanged"))
            )

            changes.append(
                {
                    "ticker": x.ticker,
                    "name": x.zh_name or x.name,
                    "gics_sector": x.gics_sector,
                    "sector_label": GICS_ZH.get(x.gics_sector, x.gics_sector),
                    "prev_score": prev_score,
                    "curr_score": curr_score,
                    "delta": comparable_delta,
                    "raw_delta": raw_delta,
                    "newly_filled": newly_filled,
                    "alphalens_prev": round(float(prev["alphalens_score"]), 1) if prev.get("alphalens_score") is not None else None,
                    "alphalens_curr": x.score.total,
                    "direction": direction,
                    "change_tag": tag,
                    "reasons": reasons[:3],
                    "reason_summary": "；".join(reasons[:2]),
                    "prev_eligible": prev_elig,
                    "curr_eligible": x.lawrence.eligible,
                    "status_bucket": x.lawrence.status_bucket,
                    "red_flag_count": x.red_flag_count,
                    "merged_tickers": merged_map.get(x.ticker, []),
                    "source": x.data_source,
                }
            )

    improvers = sorted([c for c in changes if c["direction"] == "improved"], key=lambda r: (-r["delta"], -r["curr_score"]))
    deteriorators = sorted([c for c in changes if c["direction"] == "deteriorated"], key=lambda r: (r["delta"], r["curr_score"]))
    movers = sorted(changes, key=lambda r: (-abs(r["delta"]), -r["curr_score"]))

    return {
        "has_baseline": bool(prev_snaps),
        "baseline_cycle": baseline_cycle,
        "compared_count": len(changes),
        "improved_count": len(improvers),
        "deteriorated_count": len(deteriorators),
        "data_filled_count": sum(1 for c in changes if c["direction"] == "data_filled"),
        "pending_recheck_count": sum(1 for c in changes if c["direction"] == "pending_recheck"),
        "unchanged_count": sum(1 for c in changes if c["direction"] == "unchanged"),
        "top_improvers": improvers[:15],
        "top_deteriorators": deteriorators[:15],
        "items": movers,
    }


# =========================================================
# FEATURE 4: ONE-CLICK BIWEEKLY RESEARCH REPORT
# =========================================================
def build_biweekly_research_report(
    analyzed: List[StockAnalysis],
    rankings_payload: Dict[str, Any],
    changes_payload: Dict[str, Any],
    notes: Dict[str, Dict[str, Any]],
    ai_suggestions: Dict[str, Dict[str, Any]],
    user_preferred: Optional[Dict[str, str]] = None,
    prev_primary_by_company: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Assemble the complete Biweekly Fundamental Research Report with single top actionable step."""
    now = datetime.now(timezone.utc)
    deduped, merged_map, dedup_notes, _ = deduplicate_company_rankings(
        analyzed,
        user_preferred=user_preferred,
        prev_primary_by_company=prev_primary_by_company,
    )

    # 1. 11 Sector Top 10 (already deduplicated in rankings_payload)
    sector_top10 = [
        {
            "sector": sec["sector"],
            "label": sec["label"],
            "total_in_sector": sec["total_in_sector"],
            "eligible_count": sec["eligible_count"],
            "top10": sec["top10"],
        }
        for sec in rankings_payload.get("sectors", [])
    ]

    # 2. 新入榜及跌出榜股票
    new_entries: List[Dict[str, Any]] = []
    dropped_out: List[Dict[str, Any]] = []
    for sec in rankings_payload.get("sectors", []):
        for r in sec.get("top10", []):
            if r.get("rank_status") == "NEW":
                new_entries.append({**r, "sector_label": sec["label"]})
        for bucket_k in ("pending_one", "turnaround_watch", "candidates", "failed_screening", "insufficient_data"):
            for r in sec.get(bucket_k, []):
                if r.get("rank_status") == "OUT":
                    dropped_out.append({**r, "sector_label": sec["label"]})

    # 3 & 4. 基本面改善最大 & 惡化最大
    top_improvers = changes_payload.get("top_improvers", [])[:10]
    top_deteriorators = changes_payload.get("top_deteriorators", [])[:10]
    change_by_ticker = {c["ticker"]: c for c in changes_payload.get("items", [])}

    # 5. 最值得深入研究嘅 10 隻股票 (Deep-Dive Priority Queue)
    deep_dive_scored: List[Tuple[float, StockAnalysis, List[str]]] = []
    for x in deduped:
        rn = notes.get(x.ticker, {})
        chg = change_by_ticker.get(x.ticker)
        prio = 0.0
        reasons: List[str] = []

        if x.lawrence.eligible:
            prio += 45.0
            reasons.append(f"通過 8/8 硬性初篩（Lawrence {x.lawrence.total_score:.1f} 分）")
        elif x.lawrence.is_turnaround and x.lawrence.failed_count == 0 and x.lawrence.insufficient_count == 0:
            prio += 34.0
            reasons.append("Turnaround 虧轉盈且其餘初篩全過")
        elif x.lawrence.status_bucket == "候選觀察名單":
            prio += 20.0

        prio += x.lawrence.total_score * 0.45 + x.score.total * 0.25

        if chg and chg["delta"] > 1.0:
            prio += min(18.0, chg["delta"] * 1.8)
            reasons.append(f"本輪評分明顯改善 ({chg['delta']:+.1f})")
        if x.valuation.upside_pct is not None and x.valuation.upside_pct > 10.0:
            prio += min(12.0, x.valuation.upside_pct * 0.25)
            reasons.append(f"估值具安全邊際 ({x.valuation.upside_pct:+.1f}%)")
        if x.analyst_revisions and not x.analyst_revisions.stale and (x.analyst_revisions.rev_30d_pct or 0) >= 1.5:
            prio += 6.0
            reasons.append(f"30日 EPS 預測上調 {x.analyst_revisions.rev_30d_pct:+.2f}%")
        if rn.get("status") != "已完成":
            prio += 4.0
            reasons.append("尚待完成催化劑／護城河人工確認")
        if x.red_flag_count > 0:
            prio -= x.red_flag_count * 4.5

        deep_dive_scored.append((round(prio, 2), x, reasons))

    deep_dive_scored.sort(key=lambda t: (-t[0], -t[1].lawrence.total_score))
    top_10_deep_dive = [
        {
            "rank": idx + 1,
            "ticker": x.ticker,
            "name": x.zh_name or x.name,
            "gics_sector": x.gics_sector,
            "sector_label": GICS_ZH.get(x.gics_sector, x.gics_sector),
            "status_bucket": x.lawrence.status_bucket,
            "lawrence_score": x.lawrence.total_score,
            "alphalens_score": x.score.total,
            "upside_pct": x.valuation.upside_pct,
            "red_flag_count": x.red_flag_count,
            "research_status": notes.get(x.ticker, {}).get("status", "未評估"),
            "reasons": reasons[:3],
            "merged_tickers": merged_map.get(x.ticker, []),
        }
        for idx, (_, x, reasons) in enumerate(deep_dive_scored[:10])
    ]

    # 6. 尚待覆核事項 (Pending Review Checklist)
    ai_pending = [
        {
            "ticker": sym,
            "suggested_catalyst_score": s.get("suggested_catalyst_score"),
            "suggested_moat_score": s.get("suggested_moat_score"),
            "generated_at": s.get("generated_at"),
        }
        for sym, s in sorted(ai_suggestions.items())
        if s.get("status") == "suggested"
    ]
    turnaround_review = [
        {
            "ticker": x.ticker,
            "name": x.zh_name or x.name,
            "sector_label": GICS_ZH.get(x.gics_sector, x.gics_sector),
            "fields": [f["label"] for f in x.lawrence.turnaround_fields],
            "lawrence_score": x.lawrence.total_score,
            "passed_count": x.lawrence.passed_count,
        }
        for x in deduped
        if x.lawrence.is_turnaround
    ]
    red_flag_review = [
        {
            "ticker": x.ticker,
            "name": x.zh_name or x.name,
            "sector_label": GICS_ZH.get(x.gics_sector, x.gics_sector),
            "red_flag_count": x.red_flag_count,
            "flags": [f.label for f in x.red_flags],
        }
        for x in sorted([i for i in deduped if i.red_flag_count > 0], key=lambda z: (-z.red_flag_count, z.ticker))
    ]
    missing_screen_review = [
        {
            "ticker": x.ticker,
            "name": x.zh_name or x.name,
            "screen_coverage_pct": x.lawrence.screen_coverage_pct,
            "missing_fields": [f["label"] for f in x.lawrence.pending_missing_fields],
        }
        for x in deduped
        if x.lawrence.insufficient_count > 0
    ]

    eligible_unreviewed = [x for x in deduped if x.lawrence.eligible and notes.get(x.ticker, {}).get("status") != "已完成"]
    if ai_pending:
        top_action = {
            "title": f"確認 {len(ai_pending)} 檔待覆核 AI 催化劑／護城河建議分數（優先：{ai_pending[0]['ticker']}）",
            "reason": "已有 AI 證據草稿待研究員按「採納」或修改確認，完成後將由草稿名次升級為 100 分完整評審。",
            "target_tickers": [x["ticker"] for x in ai_pending[:5]],
        }
    elif eligible_unreviewed:
        top_elig = sorted(eligible_unreviewed, key=lambda z: -z.lawrence.total_score)
        top_action = {
            "title": f"優先覆核 {top_elig[0].ticker}（{top_elig[0].zh_name or top_elig[0].name}）等 {len(eligible_unreviewed)} 間 8/8 合資格公司之催化劑與護城河",
            "reason": f"目前 8/8 合資格公司共 {sum(1 for x in deduped if x.lawrence.eligible)} 間，其中 {len(eligible_unreviewed)} 間尚欠人工催化 (10分) 與護城河 (10分) 確認；無需人手評晒全池 {len(deduped)} 間。",
            "target_tickers": [x.ticker for x in top_elig[:5]],
        }
    elif red_flag_review:
        top_action = {
            "title": f"覆核 {red_flag_review[0]['ticker']} 等 {len(red_flag_review)} 間觸發基本面警報之公司",
            "reason": "所有 8/8 合資格公司均已評審，下一步檢視高風險警報並決定是否封存本輪雙週快照。",
            "target_tickers": [x["ticker"] for x in red_flag_review[:5]],
        }
    else:
        top_action = {
            "title": "本輪合資格公司與警報均已覆核，可按「封存本輪」鎖定雙週基準快照",
            "reason": "封存後將於兩星期後作為基本面變化監察的官方對照基準。",
            "target_tickers": [],
        }

    return {
        "generated_at": now.isoformat(),
        "report_date": now.strftime("%Y-%m-%d"),
        "top_action": top_action,
        "universe_count": len(analyzed),
        "unique_company_count": len(deduped),
        "eligible_count": sum(1 for x in deduped if x.lawrence.eligible),
        "eligible_reviewed_count": sum(1 for x in deduped if x.lawrence.eligible and notes.get(x.ticker, {}).get("status") == "已完成"),
        "baseline_cycle": changes_payload.get("baseline_cycle"),
        "sector_top10": sector_top10,
        "new_entries": new_entries,
        "dropped_out": dropped_out,
        "top_improvers": top_improvers,
        "top_deteriorators": top_deteriorators,
        "top_10_deep_dive": top_10_deep_dive,
        "pending_reviews": {
            "ai_pending_confirm": ai_pending,
            "turnaround_review": turnaround_review,
            "red_flag_review": red_flag_review,
            "missing_screen_review": missing_screen_review,
            "duplicate_company_notes": dedup_notes,
        },
    }


def render_biweekly_report_markdown(report: Dict[str, Any]) -> str:
    """Render clean Traditional Chinese Markdown ready for Notion / Obsidian / PDF."""
    lines: List[str] = [
        f"# AlphaLens 雙週美股基本面研究報告 ({report['report_date']})",
        "",
        f"- **研究股票池**：{report['universe_count']} 檔（去重後 **{report['unique_company_count']} 間獨立公司**）",
        f"- **正式合資格 (8/8)**：{report['eligible_count']} 間",
        f"- **上輪基準快照**：{(report.get('baseline_cycle') or {}).get('cycle_id', '尚未建立上輪快照')}",
        "",
        "---",
        "",
        "## 1. 最值得深入研究嘅 10 隻股票",
        "",
        "| 排名 | 股票 | 產業 | 狀態 | Lawrence | AlphaLens | 估值空間 | 警報 | 入選原因 |",
        "|---:|---|---|---|---:|---:|---:|---:|---|",
    ]
    for r in report.get("top_10_deep_dive", []):
        up = f"{r['upside_pct']:+.1f}%" if r.get("upside_pct") is not None else "—"
        lines.append(
            f"| #{r['rank']} | **{r['ticker']}** ({r['name']}) | {r['sector_label']} | {r['status_bucket']} | "
            f"{r['lawrence_score']:.1f} | {r['alphalens_score']:.1f} | {up} | {r['red_flag_count']} | {'；'.join(r.get('reasons', []))} |"
        )

    lines += ["", "## 2. 基本面變化監察：改善最大 vs 惡化最大", "", "### 🟢 基本面改善最大", ""]
    if report.get("top_improvers"):
        lines += ["| 股票 | 上輪評分 | 今輪評分 | 變化 | 原因 |", "|---|---:|---:|---:|---|"]
        for c in report["top_improvers"]:
            lines.append(f"| **{c['ticker']}** ({c['name']}) | {c['prev_score']:.1f} | {c['curr_score']:.1f} | 🟢 +{c['delta']:.1f} | {c['reason_summary']} |")
    else:
        lines.append("_本輪尚無顯著改善或尚未有兩輪雙週快照可供對比。_")

    lines += ["", "### 🔴 基本面惡化最大", ""]
    if report.get("top_deteriorators"):
        lines += ["| 股票 | 上輪評分 | 今輪評分 | 變化 | 原因 |", "|---|---:|---:|---:|---|"]
        for c in report["top_deteriorators"]:
            lines.append(f"| **{c['ticker']}** ({c['name']}) | {c['prev_score']:.1f} | {c['curr_score']:.1f} | 🔴 {c['delta']:.1f} | {c['reason_summary']} |")
    else:
        lines.append("_本輪尚無顯著惡化或尚未有兩輪雙週快照可供對比。_")

    lines += ["", "## 3. 新入榜及跌出榜股票", ""]
    if report.get("new_entries"):
        lines.append("**新入榜 (NEW)**：" + "、".join(f"{x['ticker']} ({x['sector_label']} #{x['rank']})" for x in report["new_entries"]))
    else:
        lines.append("**新入榜 (NEW)**：無")
    if report.get("dropped_out"):
        lines.append("**跌出榜 (OUT)**：" + "、".join(f"{x['ticker']} ({x['sector_label']} · {x['status_bucket']})" for x in report["dropped_out"]))
    else:
        lines.append("**跌出榜 (OUT)**：無")

    lines += ["", "## 4. 11 個 GICS 產業 Top 10（同公司已去重，每間公司只佔 1 個排名）", ""]
    for sec in report.get("sector_top10", []):
        lines.append(f"### {sec['label']} ({sec['eligible_count']} 間合資格 / 池內 {sec['total_in_sector']} 檔)")
        if not sec["top10"]:
            lines.append("_本產業目前無通過全部 8/8 硬性初篩的標的。_")
        else:
            lines += ["| 排名 | 股票 | Lawrence | AlphaLens | 30d EPS 修正 | 估值安全邊際 | 狀態 |", "|---:|---|---:|---:|---:|---:|---|"]
            for row in sec["top10"]:
                dup_tag = f" (合併 {','.join(row['merged_tickers'])})" if row.get("merged_tickers") else ""
                rev30 = f"{row['eps_rev_30d']:+.2f}%" if row.get("eps_rev_30d") is not None else "—"
                mos = f"{row['margin_of_safety']:+.1f}%" if row.get("margin_of_safety") is not None else "—"
                lines.append(
                    f"| #{row['rank']} | **{row['ticker']}**{dup_tag} ({row.get('zh_name') or row['name']}) | "
                    f"{row['lawrence_score']:.1f} | {row['alphalens_score']:.1f} | {rev30} | {mos} | {row['rank_status']} |"
                )
        lines.append("")

    pr = report.get("pending_reviews", {})
    lines += [
        "## 5. 尚待覆核事項",
        "",
        f"- **待確認 AI 建議分數**：{len(pr.get('ai_pending_confirm', []))} 檔" + (
            "（" + "、".join(x["ticker"] for x in pr["ai_pending_confirm"][:12]) + "）" if pr.get("ai_pending_confirm") else ""
        ),
        f"- **EPS 虧轉盈 (Turnaround) 待覆核**：{len(pr.get('turnaround_review', []))} 間" + (
            "（" + "、".join(x["ticker"] for x in pr["turnaround_review"][:15]) + "）" if pr.get("turnaround_review") else ""
        ),
        f"- **觸發基本面警報 (Red Flags) 待覆核**：{len(pr.get('red_flag_review', []))} 間",
        f"- **初篩覆蓋率未達 100% 缺項標的**：{len(pr.get('missing_screen_review', []))} 間",
    ]
    for dup in pr.get("duplicate_company_notes", []):
        lines.append(f"- **{dup['note']}**")

    if pr.get("red_flag_review"):
        lines += ["", "### 基本面警報清單（前 15 間，供覆核，未改動評分權重）", ""]
        for rf in pr["red_flag_review"][:15]:
            lines.append(f"- **{rf['ticker']}** ({rf['name']} · {rf['sector_label']})：{'；'.join(rf['flags'])}")

    lines.append("")
    return "\n".join(lines)
