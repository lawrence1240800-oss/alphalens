"""Evidence-Based AI Fundamental Research Assistant (P2).

Researches Business Catalysts (0-10) and Competitive Moat (0-10) strictly grounded in:
1. Official SEC EDGAR 10-K, 10-Q, and 8-K (Item 2.02 earnings) filings with clickable sec.gov links.
2. Company Investor Relations & real published news / earnings coverage (with source, date, URL).
3. Audited multi-year SEC fundamental signals (Gross Margin durability, ROIC vs WACC spread,
   FCF generation, Revenue/EPS acceleration, Analyst Revision breadth, Balance Sheet risks).

Governance rule:
- Always saved as status="suggested" (AI 建議).
- NEVER auto-applied to official Lawrence Score or GICS Industry Top 10 ranking until
  explicitly confirmed by the user via POST /api/research/{ticker}/ai-confirm.
- Purely fundamental (strictly separated from technical indicators, VCP, and options).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import yfinance as yf

from .models import AIEvidenceItem, AIResearchSuggestion, StockAnalysis
from .sec_edgar import lookup_cik
from .sec_ixbrl import get_recent_filings


def _fetch_official_news(ticker: str, limit: int = 5) -> List[Dict[str, str]]:
    """Fetch real recent company news items (strictly preserving title, publisher, date, link)."""
    out: List[Dict[str, str]] = []
    try:
        raw_news = yf.Ticker(ticker).news or []
        for item in raw_news[: limit * 2]:
            if not isinstance(item, dict):
                continue
            # Handle both older yfinance dict shape and newer content-nested shape
            content = item.get("content") if isinstance(item.get("content"), dict) else item
            title = str(content.get("title") or "").strip()
            if not title:
                continue
            provider = content.get("provider")
            publisher = (
                provider.get("displayName")
                if isinstance(provider, dict)
                else str(content.get("publisher") or "Yahoo Finance News")
            )
            pub_date = ""
            if content.get("pubDate"):
                pub_date = str(content["pubDate"])[:10]
            elif item.get("providerPublishTime"):
                try:
                    pub_date = datetime.fromtimestamp(int(item["providerPublishTime"]), tz=timezone.utc).strftime("%Y-%m-%d")
                except Exception:
                    pub_date = ""
            url = None
            canon = content.get("canonicalUrl")
            if isinstance(canon, dict) and canon.get("url"):
                url = str(canon["url"])
            elif content.get("clickThroughUrl") and isinstance(content["clickThroughUrl"], dict):
                url = str(content["clickThroughUrl"].get("url") or "")
            elif item.get("link"):
                url = str(item["link"])

            out.append(
                {
                    "title": title,
                    "publisher": str(publisher or "Financial News"),
                    "date": pub_date,
                    "url": url or "",
                }
            )
            if len(out) >= limit:
                break
    except Exception:
        pass
    return out


def _score_catalysts(
    analysis: StockAnalysis,
    filings: List[Dict[str, Any]],
    news: List[Dict[str, str]],
    sec_browse_url: str,
) -> Tuple[float, str, List[AIEvidenceItem], List[str]]:
    """Evidence-grounded Business Catalysts suggestion (0-10)."""
    evidence: List[AIEvidenceItem] = []
    risks: List[str] = []
    pts = 0.0
    rationale_parts: List[str] = []

    rg = analysis.revenue_growth_detail
    eg = analysis.eps_growth_detail
    ar = analysis.analyst_revisions
    latest_10k = next((f for f in filings if f["form"] in ("10-K", "10-K/A", "20-F")), None)
    latest_10q = next((f for f in filings if f["form"] in ("10-Q", "10-Q/A")), None)
    earnings_8k = next((f for f in filings if f["form"] == "8-K" and "2.02" in (f.get("items") or [])), None)
    any_8k = earnings_8k or next((f for f in filings if f["form"] == "8-K"), None)

    filing_ref_url = (latest_10q or latest_10k)["filing_url"] if (latest_10q or latest_10k) else sec_browse_url
    filing_ref_date = (latest_10q or latest_10k)["filing_date"] if (latest_10q or latest_10k) else (analysis.quality.sec_latest_fy_end or "")

    # 1. Revenue & Operating Acceleration (0-3.5 pts)
    rev_1y = rg.annual_1y if rg else analysis.revenue_growth
    rev_q = rg.quarterly_yoy if rg else None
    fwd_rev = rg.forward_growth if rg else None
    if rev_1y is not None:
        if rev_1y >= 25.0:
            pts += 3.5
            rationale_parts.append(f"年度營收高增長 ({rev_1y:+.1f}%)，顯示核心業務處於強勁擴張期 (+3.5)")
        elif rev_1y >= 15.0:
            pts += 2.5
            rationale_parts.append(f"年度營收穩健雙位數增長 ({rev_1y:+.1f}%) (+2.5)")
        elif rev_1y >= 8.0:
            pts += 1.5
            rationale_parts.append(f"年度營收溫和增長 ({rev_1y:+.1f}%) (+1.5)")
        else:
            pts += 0.5
            rationale_parts.append(f"年度營收增速偏慢 ({rev_1y:+.1f}%) (+0.5)")
            risks.append(f"近一財年營收增長僅 {rev_1y:+.1f}%，缺乏明確頂線加速催化劑。")
        evidence.append(
            AIEvidenceItem(
                title=f"SEC 財報營收動能：年度 {rev_1y:+.1f}%" + (f" · 最新季 YoY {rev_q:+.1f}%" if rev_q is not None else ""),
                source="SEC EDGAR 10-K/10-Q",
                date=filing_ref_date,
                url=filing_ref_url,
                summary=f"最新財年營收成長 {rev_1y:+.1f}%" + (f"，市場預期本財年營收增長 {fwd_rev:+.1f}%。" if fwd_rev is not None else "。"),
            )
        )
    else:
        risks.append("缺少完整 SEC 年度營收成長數據，無法確認營收加速催化劑。")

    # 2. Analyst Consensus & Earnings Revision Momentum (0-3.5 pts)
    if ar and (ar.rev_30d_pct is not None or ar.forward_eps_growth is not None):
        r30 = ar.rev_30d_pct
        up30 = ar.up_30d or 0
        dn30 = ar.down_30d or 0
        if r30 is not None and r30 >= 2.0 and up30 >= dn30:
            pts += 3.5
            rationale_parts.append(f"30日分析員盈利預測明顯上調 ({r30:+.2f}%，▲{up30}/▼{dn30}) (+3.5)")
        elif r30 is not None and r30 > 0:
            pts += 2.5
            rationale_parts.append(f"30日分析員盈利預測溫和上調 ({r30:+.2f}%) (+2.5)")
        elif ar.forward_eps_growth is not None and ar.forward_eps_growth >= 15.0:
            pts += 2.0
            rationale_parts.append(f"預期 EPS 雙位數增長 ({ar.forward_eps_growth:+.1f}%) (+2.0)")
        else:
            pts += 0.5
            rationale_parts.append("分析員盈利修正平淡或下調 (+0.5)")
            if r30 is not None and r30 < 0:
                risks.append(f"近 30 日分析員共識 EPS 下調 {r30:.2f}%（▲{up30}/▼{dn30}），短中期基本面預期承壓。")
        evidence.append(
            AIEvidenceItem(
                title=f"分析員共識與修正：0y EPS ${ar.current_estimate:.2f}" if ar.current_estimate is not None else "分析員共識與盈利修正",
                source=ar.source,
                date=ar.data_date or (ar.retrieved_at[:10] if ar.retrieved_at else ""),
                url=f"https://finance.yahoo.com/quote/{analysis.ticker}/analysis",
                summary=f"覆蓋 {ar.num_analysts or '—'} 位分析員；30日修正 {f'{r30:+.2f}%' if r30 is not None else '資料不足'}（上調 {up30} / 下調 {dn30}）；下財年預期 EPS 增長 {f'{ar.next_fy_eps_growth:+.1f}%' if ar.next_fy_eps_growth is not None else '資料不足'}。",
            )
        )
    else:
        risks.append("目前缺少分析員共識與 30 日盈利修正數據，催化劑評估覆蓋度受限（建議補齊共識後再覆核）。")

    # 3. Official SEC Filings & Recent Earnings / Press Coverage (0-3.0 pts)
    if earnings_8k:
        pts += 1.5
        rationale_parts.append(f"已核對最新 8-K (Item 2.02 業績公告，{earnings_8k['filing_date']}) (+1.5)")
        evidence.append(
            AIEvidenceItem(
                title=f"SEC 8-K 業績公告（Item 2.02）",
                source="SEC EDGAR 8-K",
                date=earnings_8k["filing_date"],
                url=earnings_8k["filing_url"],
                summary=f"最新官方業績新聞稿存檔（Accession {earnings_8k['accession_number']}），請研究員核對管理層指引與新產品時間表。",
            )
        )
    elif any_8k:
        pts += 1.0
        evidence.append(
            AIEvidenceItem(
                title=f"最新 SEC 8-K 重大事項申報",
                source="SEC EDGAR 8-K",
                date=any_8k["filing_date"],
                url=any_8k["filing_url"],
                summary=f"申報項目：{', '.join(any_8k.get('items') or []) or '官方公告'}。",
            )
        )

    if latest_10q:
        pts += 0.5
        evidence.append(
            AIEvidenceItem(
                title=f"最新 10-Q 季報（期結 {latest_10q['report_date']}）",
                source="SEC EDGAR 10-Q",
                date=latest_10q["filing_date"],
                url=latest_10q["filing_url"],
                summary="可於 MD&A 章節核對季度產品線動能與管理層展望。",
            )
        )

    if news:
        pts += 1.0
        rationale_parts.append(f"已檢索 {len(news)} 則最新官方／財經媒體報導作為催化劑佐證 (+1.0)")
        for n in news[:3]:
            evidence.append(
                AIEvidenceItem(
                    title=n["title"],
                    source=n["publisher"],
                    date=n["date"],
                    url=n["url"] or None,
                    summary="近期市場與公司動態（請研究員點開原文核對是否屬實質盈利催化劑）。",
                )
            )
    else:
        risks.append("本次未能取得最新財經新聞／業績電話會議摘要，建議直接前往公司 Investor Relations 核對最新法說會簡報。")

    if eg and eg.annual_1y is not None and eg.annual_1y < 0:
        risks.append(f"最近一財年 GAAP Diluted EPS 年減 {eg.annual_1y:.1f}%，需核實是否屬一次性費用或結構性下滑。")

    score = round(max(0.0, min(10.0, pts)), 1)
    rationale = "；".join(rationale_parts) if rationale_parts else "資料有限，建議由研究員手動核對最新業績電話會議。"
    return score, rationale, evidence, risks


def _score_moat(
    analysis: StockAnalysis,
    filings: List[Dict[str, Any]],
    sec_browse_url: str,
) -> Tuple[float, str, List[AIEvidenceItem], List[str]]:
    """Evidence-grounded Competitive Moat suggestion (0-10)."""
    evidence: List[AIEvidenceItem] = []
    risks: List[str] = []
    pts = 0.0
    rationale_parts: List[str] = []

    latest_10k = next((f for f in filings if f["form"] in ("10-K", "10-K/A", "20-F")), None)
    k_url = latest_10k["filing_url"] if latest_10k else sec_browse_url
    k_date = latest_10k["filing_date"] if latest_10k else (analysis.quality.sec_latest_fy_end or "")

    # 1. Capital Efficiency & Economic Moat Spread: ROIC 3Y Avg vs WACC (0-4.0 pts)
    rc = analysis.roic_detail
    roic_3y = rc.avg_3y if (rc and rc.avg_3y is not None) else analysis.roic
    wacc = rc.wacc if (rc and rc.wacc is not None) else 9.0
    spread = (roic_3y - wacc) if roic_3y is not None else None
    if roic_3y is not None:
        if roic_3y >= 25.0 and (spread or 0) >= 15.0:
            pts += 4.0
            rationale_parts.append(f"3年平均 ROIC 高達 {roic_3y:.1f}%（超額利差 +{spread:.1f}%），具深厚資本回報護城河 (+4.0)")
        elif roic_3y >= 15.0 and (spread or 0) >= 6.0:
            pts += 3.0
            rationale_parts.append(f"ROIC {roic_3y:.1f}% 顯著高於 WACC ({wacc:.1f}%) (+3.0)")
        elif roic_3y >= 10.0:
            pts += 2.0
            rationale_parts.append(f"ROIC {roic_3y:.1f}% 略高於資本成本 (+2.0)")
        else:
            pts += 0.5
            rationale_parts.append(f"ROIC 偏低 ({roic_3y:.1f}%)，護城河資本效率證據不足 (+0.5)")
            risks.append(f"投入資本回報率僅 {roic_3y:.1f}%，未展現明顯高於資金成本的超額經濟利潤。")
        evidence.append(
            AIEvidenceItem(
                title=f"經濟護城河核心量化證據：ROIC 3Y {roic_3y:.1f}% vs WACC {wacc:.1f}%",
                source="SEC EDGAR 10-K 審計財報計算",
                date=k_date,
                url=k_url,
                summary=f"標準化平均投入資本 ROIC 為 {roic_3y:.1f}%（超額利差 {spread:+.1f}%），持續高於 WACC 代表具結構性競爭優勢。",
            )
        )
    else:
        risks.append("缺少 3 年平均 ROIC 數據（金融股或新上市標的），需改以市佔率與客戶留存率評估護城河。")

    # 2. Pricing Power & Margin Durability (0-3.0 pts)
    gm = analysis.gross_margin
    om = analysis.operating_margin
    hist = analysis.historical or []
    gm_list = [h.gross_margin for h in hist[-3:] if h.gross_margin is not None]
    gm_expanding = len(gm_list) >= 3 and gm_list[-1] >= gm_list[0] - 0.5
    if gm is not None:
        if gm >= 55.0 and gm_expanding:
            pts += 3.0
            rationale_parts.append(f"毛利率 {gm:.1f}% 且近 3 年維持穩定／擴張，定價權極強 (+3.0)")
        elif gm >= 40.0:
            pts += 2.0
            rationale_parts.append(f"毛利率 {gm:.1f}% 反映良好定價權 (+2.0)")
        elif gm >= 25.0:
            pts += 1.0
            rationale_parts.append(f"毛利率 {gm:.1f}% 屬中等水準 (+1.0)")
        else:
            pts += 0.5
            risks.append(f"毛利率偏低 ({gm:.1f}%)，定價能力受限或屬薄利規模競爭模式。")
        if len(gm_list) >= 3 and gm_list[-1] < gm_list[0] - 2.0:
            risks.append(f"毛利率近 3 年由 {gm_list[0]:.1f}% 回落至 {gm_list[-1]:.1f}%，須留意競爭加劇或成本壓力。")
        evidence.append(
            AIEvidenceItem(
                title=f"定價權與獲利能力：毛利率 {gm:.1f}%" + (f" · 營益率 {om:.1f}%" if om is not None else ""),
                source="SEC EDGAR 10-K 損益表",
                date=k_date,
                url=k_url,
                summary=f"近 3 年毛利率走勢：{' → '.join(f'{x:.1f}%' for x in gm_list) if gm_list else f'{gm:.1f}%'}。",
            )
        )

    # 3. Free Cash Flow Conversion, Scale Leadership & Official 10-K Business Filing (0-3.0 pts)
    cf = analysis.cash_flow_detail
    fcf_m = cf.fcf_margin if cf else None
    mcap = analysis.market_cap
    if fcf_m is not None and fcf_m >= 20.0:
        pts += 1.5
        rationale_parts.append(f"高自由現金流轉化率（FCF Margin {fcf_m:.1f}%） (+1.5)")
    elif fcf_m is not None and fcf_m >= 10.0:
        pts += 1.0
        rationale_parts.append(f"穩健自由現金流利潤率 ({fcf_m:.1f}%) (+1.0)")
    elif cf and cf.annual_fcf is not None and cf.annual_fcf <= 0:
        risks.append("年度自由現金流為負值，高資本開支週期下需核查資本回報紀律。")

    if mcap and mcap >= 100e9:
        pts += 1.0
        rationale_parts.append(f"超大型行業龍頭規模（市值 ${mcap/1e9:.0f}B） (+1.0)")
    elif mcap and mcap >= 20e9:
        pts += 0.5

    if latest_10k:
        pts += 0.5
        evidence.append(
            AIEvidenceItem(
                title=f"官方 {latest_10k['form']} 年報（期結 {latest_10k['report_date']}）",
                source=f"SEC EDGAR {latest_10k['form']}",
                date=latest_10k["filing_date"],
                url=latest_10k["filing_url"],
                summary="請查閱 Item 1 (Business) 商業模式、轉換成本與市佔率，及 Item 1A (Risk Factors) 競爭風險原文。",
            )
        )
    if analysis.ir_url:
        evidence.append(
            AIEvidenceItem(
                title=f"{analysis.ticker} 官方 Investor Relations",
                source="Company Investor Relations",
                date=None,
                url=analysis.ir_url,
                summary="核對官方投資者簡報、長期策略與競爭優勢披露。",
            )
        )

    # Financial / Balance sheet risk check
    if analysis.debt_to_equity is not None and analysis.debt_to_equity > 2.0:
        risks.append(f"槓桿比率偏高（D/E = {analysis.debt_to_equity:.2f}x），須評估高息環境下的再融資風險。")
    if not risks:
        risks.append("請查閱最新 10-K Item 1A Risk Factors，留意行業監管、技術迭代及估值回撤風險。")

    score = round(max(0.0, min(10.0, pts)), 1)
    rationale = "；".join(rationale_parts) if rationale_parts else "資料不足，需由研究員閱讀 10-K Item 1 手動評估。"
    return score, rationale, evidence, risks


def _build_growth_drivers(
    analysis: StockAnalysis,
    filings: List[Dict[str, Any]],
    news: List[Dict[str, str]],
) -> List[str]:
    """Synthesize concrete fundamental future growth drivers grounded in SEC & consensus data."""
    drivers: List[str] = []
    rg = analysis.revenue_growth_detail
    eg = analysis.eps_growth_detail
    ar = analysis.analyst_revisions
    rc = analysis.roic_detail
    cf = analysis.cash_flow_detail

    if rg and rg.annual_1y is not None and rg.annual_1y >= 12.0:
        drivers.append(f"核心業務營收維持高成長（1Y {rg.annual_1y:+.1f}%，3Y CAGR {rg.cagr_3y:+.1f}%）" if rg.cagr_3y is not None else f"最新財年營收成長達 {rg.annual_1y:+.1f}%，擴張動能明確")
    if ar and ar.forward_revenue_growth is not None and ar.forward_revenue_growth >= 8.0:
        drivers.append(f"分析員共識預期本財年營收續增 {ar.forward_revenue_growth:+.1f}%" + (f"，EPS 預期增長 {ar.forward_eps_growth:+.1f}%" if ar.forward_eps_growth is not None else ""))
    if ar and ar.next_fy_eps_growth is not None and ar.next_fy_eps_growth >= 10.0:
        drivers.append(f"下財年 (+1y) 共識預期 EPS 成長 {ar.next_fy_eps_growth:+.1f}%，具中長期盈利能見度")
    if eg and eg.is_turnaround:
        drivers.append("公司處於盈利 Turnaround（虧轉盈）拐點，經營槓桿釋放可望帶動後續獲利彈性")
    if rc and rc.avg_3y is not None and rc.avg_3y >= 15.0:
        drivers.append(f"高投入資本回報率（3Y ROIC {rc.avg_3y:.1f}%）支持保留盈餘高效再投資複利擴張")
    if cf and cf.annual_fcf is not None and cf.annual_fcf > 0 and cf.fcf_margin is not None and cf.fcf_margin >= 15.0:
        drivers.append(f"強勁標準自由現金流（FCF ${cf.annual_fcf/1e9:.2f}B，利潤率 {cf.fcf_margin:.1f}%）支撐研發投入、併購或回購")
    if news:
        drivers.append(f"最新公開動態參考：{news[0]['title'][:85]}（{news[0]['publisher']}）")
    if not drivers:
        drivers.append("建議查閱最新 10-K/10-Q MD&A 及業績電話會議逐字稿，核對新產品線、市佔擴張與定價策略。")
    return drivers[:5]


def _build_management_guidance_summary(
    analysis: StockAnalysis,
    filings: List[Dict[str, Any]],
    news: List[Dict[str, str]],
) -> str:
    """Summarize available management guidance & earnings call filing references honestly."""
    parts: List[str] = []
    earnings_8k = next((f for f in filings if f["form"] == "8-K" and "2.02" in (f.get("items") or [])), None)
    latest_10q = next((f for f in filings if f["form"] in ("10-Q", "10-Q/A")), None)
    ar = analysis.analyst_revisions

    if earnings_8k:
        parts.append(f"最新 SEC 8-K 業績公告（Item 2.02）申報日：{earnings_8k['filing_date']}")
    if latest_10q:
        parts.append(f"最新 10-Q 季報期結：{latest_10q.get('report_date') or latest_10q['filing_date']}")
    if ar and ar.current_estimate is not None:
        rev_txt = f"，30日共識修正 {ar.rev_30d_pct:+.2f}%" if ar.rev_30d_pct is not None else ""
        parts.append(f"市場當期 EPS 共識 ${ar.current_estimate:.2f}（{ar.num_analysts or '—'} 位分析員{rev_txt}）")
    if news:
        parts.append(f"已檢索 {len(news)} 則近期財經報導")
    else:
        parts.append("目前離線或未抓取法說會逐字稿，建議點開下方 SEC 8-K 與官方 IR 核對最新管理層指引")
    return "；".join(parts)


def generate_ai_research_suggestion(analysis: StockAnalysis) -> AIResearchSuggestion:
    """
    Generate an evidence-backed AI Fundamental Research Suggestion (Catalysts 0-10 & Moat 0-10).
    Always returned as status='suggested' and NEVER written directly to official rankings.
    """
    sym = analysis.ticker.upper().strip()
    cik = analysis.quality.sec_cik or lookup_cik(sym)
    sec_browse_url = (
        f"https://www.sec.gov/edgar/browse/?CIK={cik}"
        if cik
        else "https://www.sec.gov/edgar/searchedgar/companysearch"
    )
    try:
        filings = get_recent_filings(cik, forms=("10-K", "10-K/A", "20-F", "10-Q", "8-K"), limit=10) if cik else []
    except Exception:
        filings = []
    news = _fetch_official_news(sym, limit=5)

    cat_score, cat_rat, cat_ev, cat_risks = _score_catalysts(analysis, filings, news, sec_browse_url)
    moat_score, moat_rat, moat_ev, moat_risks = _score_moat(analysis, filings, sec_browse_url)
    growth_drivers = _build_growth_drivers(analysis, filings, news)
    guidance_summary = _build_management_guidance_summary(analysis, filings, news)

    # Consolidate potential risks (Red Flags + Catalyst risks + Moat risks, deduplicated)
    potential_risks: List[str] = []
    for rf in getattr(analysis, "red_flags", None) or []:
        potential_risks.append(f"[基本面警報] {rf.label}：{rf.detail}")
    for r in cat_risks + moat_risks:
        if r not in potential_risks:
            potential_risks.append(r)

    sources_checked: List[Dict[str, str]] = []
    for f in filings[:5]:
        sources_checked.append(
            {
                "label": f"SEC {f['form']} ({f['filing_date']})",
                "url": f["filing_url"],
            }
        )
    if not filings and cik:
        sources_checked.append({"label": f"SEC EDGAR CIK {cik}", "url": sec_browse_url})
    if analysis.ir_url:
        sources_checked.append({"label": "Company Investor Relations", "url": analysis.ir_url})
    sources_checked.append({"label": "Yahoo Finance Analysis", "url": f"https://finance.yahoo.com/quote/{sym}/analysis"})

    copyable_prompt = (
        f"請以最新官方 SEC 10-K/10-Q/8-K 財報、公司 IR 及業績電話會議為依據，評估 {sym}（{analysis.zh_name or analysis.name}）在 Lawrence 100 分框架中尚未評分之兩項：\n"
        f"1. 催化因素（Catalysts，0–10 分）：列出支持證據、反面證據、資料日期、事件預計時間或驗證條件與建議分數。\n"
        f"2. 競爭優勢／護城河（Moat，0–10 分）：列出支持證據、反面證據、資料日期、驗證條件與建議分數。\n"
        f"規則：純基本面分析，不引入技術分析/VCP/期權；無可核實證據請留空不猜測。\n"
        f"官方財報入口：{sec_browse_url}"
    )

    cat_final_score: Optional[float] = cat_score if cat_ev else None
    moat_final_score: Optional[float] = moat_score if moat_ev else None
    cat_verify = "下季 10-Q／8-K 業績公告核對營收增速與管理層指引是否兌現，以及 30 日共識 EPS 修正方向"
    moat_verify = "下年度 10-K 核對 3 年平均 ROIC 是否維持 > 10%（且高於 WACC）及毛利率是否穩定不收窄"

    return AIResearchSuggestion(
        ticker=sym,
        status="suggested",
        engine="Evidence-Grounded SEC 10-K/10-Q/8-K & News Research Synthesizer",
        ai_connected=False,
        ai_connection_label="AI 未連接（SEC／官方財報證據彙整模式，可複製指令供外部模型或手動完成）",
        generated_at=datetime.now(timezone.utc).isoformat(),
        suggested_catalyst_score=cat_final_score,
        catalyst_rationale=cat_rat,
        catalyst_verification_condition=cat_verify,
        catalyst_evidence=cat_ev,
        catalyst_risks=cat_risks,
        suggested_moat_score=moat_final_score,
        moat_rationale=moat_rat,
        moat_verification_condition=moat_verify,
        moat_evidence=moat_ev,
        moat_risks=moat_risks,
        growth_drivers=growth_drivers,
        potential_risks=potential_risks[:8],
        management_guidance_summary=guidance_summary,
        copyable_prompt=copyable_prompt,
        sources_checked=sources_checked,
    )
