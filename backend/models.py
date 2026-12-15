from __future__ import annotations

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class MarketCapDetail(BaseModel):
    value: Optional[float] = None
    method: str = "insufficient"  # direct | derived | stale | seed_template | insufficient
    label: str = "資料不足"
    source: str = "資料不足"
    currency: str = "USD"
    unit: str = "USD"
    price_used: Optional[float] = None
    price_currency: Optional[str] = None
    shares_used: Optional[float] = None
    shares_unit: Optional[str] = None
    shares_as_of_date: Optional[str] = None
    shares_filing_date: Optional[str] = None
    shares_form: Optional[str] = None
    shares_tag: Optional[str] = None
    quote_timestamp: Optional[str] = None
    trade_date: Optional[str] = None
    formula: Optional[str] = None
    status: str = "insufficient"  # verified | recheck | discrepancy | failed | insufficient
    stale: bool = False
    failure_reason: Optional[str] = None
    note: Optional[str] = None


class FieldProvenance(BaseModel):
    field: str
    label: str
    value: Optional[Any] = None
    last_valid_value: Optional[Any] = None
    source: str = "資料不足"
    source_url: Optional[str] = None
    fiscal_period: Optional[str] = None
    currency: str = "USD"
    unit: str = ""
    retrieved_at: Optional[str] = None
    last_attempt_at: Optional[str] = None
    last_success_at: Optional[str] = None
    market_data_timestamp: Optional[str] = None
    trade_date: Optional[str] = None
    formula: Optional[str] = None
    status: str = "insufficient"  # verified | recheck | discrepancy | failed | insufficient
    stale: bool = False
    failure_type: Optional[str] = None  # missing_field | unauthorized | rate_limited | timeout | format_changed | invalid_value | stale
    note: Optional[str] = None


class HistoricalYear(BaseModel):
    year: str
    fiscal_end_date: Optional[str] = None
    revenue: Optional[float] = None              # USD
    gross_profit: Optional[float] = None         # USD
    operating_income: Optional[float] = None     # USD
    net_income: Optional[float] = None           # USD
    eps: Optional[float] = None                  # GAAP Diluted EPS (USD/share)
    operating_cash_flow: Optional[float] = None  # USD
    capex: Optional[float] = None                # USD (positive outflow magnitude)
    free_cash_flow: Optional[float] = None       # USD (OCF - CapEx)
    total_assets: Optional[float] = None         # USD
    total_liabilities: Optional[float] = None    # USD
    stockholders_equity: Optional[float] = None  # USD
    total_debt: Optional[float] = None           # USD
    cash_and_equivalents: Optional[float] = None # USD
    shares_diluted: Optional[float] = None
    roe: Optional[float] = None                  # % (NI / Avg Equity)
    roa: Optional[float] = None                  # % (NI / Avg Assets)
    roic: Optional[float] = None                 # % (NOPAT / Avg Invested Capital)
    gross_margin: Optional[float] = None         # %
    operating_margin: Optional[float] = None     # %
    net_margin: Optional[float] = None           # %
    fcf_margin: Optional[float] = None           # %
    current_ratio: Optional[float] = None        # x
    debt_to_equity: Optional[float] = None       # x
    dividends_paid: Optional[float] = None       # USD (positive outflow)
    share_buybacks: Optional[float] = None       # USD (positive outflow)
    share_issuance: Optional[float] = None       # USD (positive inflow)
    source: str = "SEC EDGAR"


class QuarterlyPeriod(BaseModel):
    period: str
    end_date: str
    revenue: Optional[float] = None
    net_income: Optional[float] = None
    eps: Optional[float] = None
    operating_cash_flow: Optional[float] = None
    capex: Optional[float] = None
    free_cash_flow: Optional[float] = None
    gross_margin: Optional[float] = None
    operating_margin: Optional[float] = None
    net_margin: Optional[float] = None
    source: str = "SEC EDGAR"


class RevenueGrowthMetrics(BaseModel):
    quarterly_yoy: Optional[float] = None
    ttm_yoy: Optional[float] = None
    annual_1y: Optional[float] = None
    cagr_3y: Optional[float] = None
    cagr_5y: Optional[float] = None
    forward_growth: Optional[float] = None
    current_fy: Optional[str] = None
    prev_fy: Optional[str] = None
    current_fy_revenue: Optional[float] = None
    prev_fy_revenue: Optional[float] = None
    ttm_revenue: Optional[float] = None


class EpsGrowthMetrics(BaseModel):
    quarterly_yoy: Optional[float] = None
    annual_1y: Optional[float] = None
    cagr_3y: Optional[float] = None
    cagr_5y: Optional[float] = None
    forward_growth: Optional[float] = None
    annual_1y_note: Optional[str] = None
    cagr_3y_note: Optional[str] = None
    cagr_5y_note: Optional[str] = None
    annual_1y_classification: Optional[str] = None  # normal | turnaround | zero_base | profit_to_loss | persistent_loss | missing
    cagr_3y_classification: Optional[str] = None
    cagr_5y_classification: Optional[str] = None
    is_turnaround: bool = False
    current_fy_eps: Optional[float] = None
    prev_fy_eps: Optional[float] = None
    annual_1y_start_fy: Optional[str] = None
    annual_1y_end_fy: Optional[str] = None
    cagr_3y_start_fy: Optional[str] = None
    cagr_3y_end_fy: Optional[str] = None
    cagr_3y_start_eps: Optional[float] = None
    cagr_3y_end_eps: Optional[float] = None
    cagr_3y_years: Optional[int] = None
    eps_basis: str = "GAAP Diluted EPS"


class CashFlowMetrics(BaseModel):
    annual_fcf: Optional[float] = None
    annual_ocf: Optional[float] = None
    annual_capex: Optional[float] = None
    ttm_fcf: Optional[float] = None
    levered_fcf: Optional[float] = None
    fcf_margin: Optional[float] = None
    fcf_yield: Optional[float] = None
    fcf_growth_1y: Optional[float] = None
    fcf_3y_trend: Optional[str] = None
    fcf_basis: str = "年度標準 FCF (OCF − CapEx)"
    vendor_diff_note: Optional[str] = None


class RoicMetrics(BaseModel):
    latest_fy: Optional[float] = None
    ttm: Optional[float] = None
    avg_3y: Optional[float] = None
    avg_5y: Optional[float] = None
    wacc: Optional[float] = None
    roic_minus_wacc: Optional[float] = None
    status: str = "資料不足"
    formula_note: str = (
        "NOPAT = Operating Income × (1 - Effective Tax Rate)；"
        "Invested Capital = Interest-Bearing Debt (短期借款 + 長期負債 + 租賃負債) + Shareholders' Equity - Excess Cash (現金及短期投資超過營收 2% 之部分)；"
        "ROIC = NOPAT / Average Invested Capital × 100"
    )
    nopat_latest: Optional[float] = None
    avg_invested_capital_latest: Optional[float] = None
    effective_tax_rate: Optional[float] = None


class PegMetrics(BaseModel):
    historical_peg: Optional[float] = None
    forward_peg: Optional[float] = None
    vendor_peg: Optional[float] = None
    historical_basis: str = "P/E (TTM) ÷ 3Y GAAP EPS CAGR"
    forward_basis: str = "Forward P/E ÷ Forward EPS Growth (分析員共識)"


class ShareholderReturnMetrics(BaseModel):
    dividend_yield: Optional[float] = None
    dividend_growth_1y: Optional[float] = None
    payout_ratio: Optional[float] = None
    net_buyback_yield: Optional[float] = None
    share_dilution_1y: Optional[float] = None
    total_shareholder_yield: Optional[float] = None
    buyback_amount: Optional[float] = None
    dividends_paid: Optional[float] = None


class AnalystRevisionData(BaseModel):
    fiscal_year_label: str = "Current FY (0y)"
    fiscal_year_end: Optional[str] = None
    currency: str = "USD"
    eps_basis: str = "Consensus Adjusted EPS (Yahoo Finance)"
    current_estimate: Optional[float] = None
    days_7_ago: Optional[float] = None
    days_30_ago: Optional[float] = None
    days_60_ago: Optional[float] = None
    days_90_ago: Optional[float] = None
    rev_7d_pct: Optional[float] = None
    rev_30d_pct: Optional[float] = None
    rev_60d_pct: Optional[float] = None
    rev_90d_pct: Optional[float] = None
    rev_30d_note: Optional[str] = None
    num_analysts: Optional[int] = None
    up_7d: Optional[int] = None
    up_30d: Optional[int] = None
    down_7d: Optional[int] = None
    down_30d: Optional[int] = None
    forward_revenue: Optional[float] = None
    forward_revenue_growth: Optional[float] = None
    forward_eps: Optional[float] = None
    forward_eps_growth: Optional[float] = None
    next_fy_eps: Optional[float] = None
    next_fy_eps_growth: Optional[float] = None
    source: str = "Yahoo Finance 分析員共識"
    data_date: Optional[str] = None
    retrieved_at: Optional[str] = None
    age_days: Optional[int] = None
    stale: bool = False
    stale_note: Optional[str] = None
    snapshot_count: int = 0
    snapshots: List[Dict[str, Any]] = Field(default_factory=list)


class AIEvidenceItem(BaseModel):
    title: str
    source: str
    date: Optional[str] = None
    url: Optional[str] = None
    summary: str = ""


class AIResearchSuggestion(BaseModel):
    ticker: str
    status: str = "suggested"  # suggested | confirmed | dismissed
    engine: str = "Evidence-Grounded SEC/News Synthesizer"
    ai_connected: bool = False
    ai_connection_label: str = "AI 未連接（SEC／官方財報證據彙整模式，可複製指令供外部模型或手動完成）"
    generated_at: str
    confirmed_at: Optional[str] = None
    confirmed_source: Optional[str] = None
    prev_catalyst_score: Optional[float] = None
    prev_moat_score: Optional[float] = None
    suggested_catalyst_score: Optional[float] = None
    catalyst_rationale: str
    catalyst_verification_condition: str = ""
    catalyst_evidence: List[AIEvidenceItem] = Field(default_factory=list)
    catalyst_risks: List[str] = Field(default_factory=list)
    suggested_moat_score: Optional[float] = None
    moat_rationale: str
    moat_verification_condition: str = ""
    moat_evidence: List[AIEvidenceItem] = Field(default_factory=list)
    moat_risks: List[str] = Field(default_factory=list)
    growth_drivers: List[str] = Field(default_factory=list)
    potential_risks: List[str] = Field(default_factory=list)
    management_guidance_summary: str = ""
    copyable_prompt: str = ""
    sources_checked: List[Dict[str, str]] = Field(default_factory=list)
    disclaimer: str = "AI 建議（僅供研究參考，未經研究員確認前絕不納入正式 Lawrence 評分與產業 Top 10 排名）"


class FundamentalRedFlag(BaseModel):
    key: str
    label: str
    severity: str = "medium"  # high | medium | info
    detail: str
    rule: str = ""
    prev_value: Optional[str] = None
    curr_value: Optional[str] = None
    source: str = ""
    threshold_status: str = "已設門檻"  # 已設門檻 | 未設門檻 | 無法判斷
    metric_value: Optional[str] = None
    period: Optional[str] = None


class FScoreCriterion(BaseModel):
    key: str
    category: str
    label: str
    passed: Optional[bool] = None
    detail: str = ""
    formula: str = ""


class QualityDiagnostics(BaseModel):
    roic: Optional[float] = None
    roic_3y_avg: Optional[float] = None
    roic_5y_avg: Optional[float] = None
    roic_wacc_spread: Optional[float] = None
    roic_status: str = "資料不足"
    f_score: Optional[int] = None
    f_score_max: int = 9
    f_score_status: str = "資料不足"
    f_score_roa_note: str = "Piotroski F-Score 依原始定義採用「淨利 / 期初總資產」計算，與主要財務表之「平均總資產 ROA」獨立區分"
    f_score_details: List[FScoreCriterion] = Field(default_factory=list)
    z_score: Optional[float] = None
    z_score_status: str = "資料不足"
    sec_cik: Optional[str] = None
    sec_latest_fy: Optional[str] = None
    sec_latest_fy_end: Optional[str] = None
    sec_verified: bool = False


class PillarMetricDetail(BaseModel):
    key: str
    label: str
    value: Optional[Any] = None
    formatted_value: str = "資料不足"
    weight: float
    threshold: str
    score: Optional[float] = None
    deduction_reason: Optional[str] = None
    source: str = "資料不足"
    fiscal_period: Optional[str] = None
    updated_at: Optional[str] = None
    missing: bool = False


class PillarBreakdown(BaseModel):
    key: str
    label: str
    score: float
    weight: float
    weighted_contribution: float
    metrics: List[PillarMetricDetail] = Field(default_factory=list)
    missing_fields: List[str] = Field(default_factory=list)


class PillarScores(BaseModel):
    profitability: float = Field(..., ge=0, le=100)
    growth: float = Field(..., ge=0, le=100)
    valuation: float = Field(..., ge=0, le=100)
    health: float = Field(..., ge=0, le=100)
    shareholder: float = Field(..., ge=0, le=100)


class ScoreBreakdown(BaseModel):
    version: str = "AlphaLens-5Pillar-v2.0"
    total: float = Field(..., ge=0, le=100)
    grade: str
    pillars: PillarScores
    pillar_details: List[PillarBreakdown] = Field(default_factory=list)
    strengths: List[str]
    risks: List[str]
    summary: str
    formula_explanation: str = ""


class LawrenceScreeningRule(BaseModel):
    key: str
    label: str
    threshold: str
    actual_value: Optional[Any] = None
    formatted_value: str = "資料不足"
    status: str  # passed | failed | not_meaningful | insufficient
    nm_subtype: Optional[str] = None  # turnaround | zero_base | persistent_loss
    missing_reason_type: Optional[str] = None  # retryable | insufficient_history | stale | source_conflict
    retryable: bool = False
    reason: str = ""
    hard_filter: bool = True


class LawrenceSubScore(BaseModel):
    key: str
    label: str
    max_points: float
    earned_points: Optional[float] = None
    actual_value: Optional[Any] = None
    formatted_value: str = "資料不足"
    threshold_rule: str = ""
    note: str = ""
    missing: bool = False


class LawrenceDimensionScore(BaseModel):
    key: str
    label: str
    max_points: float
    earned_points: Optional[float] = None
    available_points: float = 0.0
    unrated: bool = False
    items: List[LawrenceSubScore] = Field(default_factory=list)


class LawrenceScoreResult(BaseModel):
    version: str = "Lawrence-Biweekly-v1.0"
    eligible: bool = False
    passed_count: int = 0
    total_hard_rules: int = 8
    failed_count: int = 0
    insufficient_count: int = 0
    not_meaningful_count: int = 0
    turnaround_count: int = 0
    is_turnaround: bool = False
    screen_covered_count: int = 0
    screen_coverage_pct: float = 0.0
    status_bucket: str = "未通過初篩"  # 正式合資格 | Turnaround 觀察（待覆核） | 待核實 1 項 | 候選觀察名單 | 未通過初篩 | 資料不足
    pending_missing_fields: List[Dict[str, Any]] = Field(default_factory=list)
    retryable_missing_fields: List[Dict[str, Any]] = Field(default_factory=list)
    turnaround_fields: List[Dict[str, Any]] = Field(default_factory=list)
    not_meaningful_fields: List[Dict[str, Any]] = Field(default_factory=list)
    failed_labels: List[str] = Field(default_factory=list)
    screening_rules: List[LawrenceScreeningRule] = Field(default_factory=list)
    peg_reference: Optional[LawrenceScreeningRule] = None
    total_score: float = 0.0
    max_available_score: float = 100.0
    covered_weight_pct: float = 0.0
    missing_weight_pct: float = 100.0
    missing_weight_label: str = ""
    coverage_group: str = ""
    is_draft_rank: bool = True
    grade: str = "N/A"
    revision_window: str = "30d"
    dimensions: List[LawrenceDimensionScore] = Field(default_factory=list)
    catalyst_note: str = ""
    moat_note: str = ""


class DCFScenario(BaseModel):
    name: str  # Bear Case | Base Case | Bull Case
    label: str
    starting_cash_flow: Optional[float] = None
    revenue_growth_rate: float
    fcf_margin: Optional[float] = None
    forecast_years: int
    discount_rate: float
    terminal_growth_rate: float
    terminal_value: Optional[float] = None
    enterprise_value: Optional[float] = None
    equity_value: Optional[float] = None
    fair_value: Optional[float] = None
    upside_pct: Optional[float] = None
    margin_of_safety_pct: Optional[float] = None


class ValuationSummary(BaseModel):
    model_type: str = "FCFF (企業自由現金流折現)"  # FCFF | FCFE | N/A
    applicable: bool = True
    applicability_note: Optional[str] = None
    dcf_fair_value: Optional[float] = None
    pe_fair_value: Optional[float] = None
    graham_number: Optional[float] = None
    blended_fair_value: Optional[float] = None
    upside_pct: Optional[float] = None
    margin_of_safety_pct: Optional[float] = None
    status: str = "資料不足"  # 低估 / 合理 / 偏貴 / 不適用 / 資料不足
    pe_bands: Dict[str, Optional[float]] = Field(default_factory=dict)
    assumptions: Dict[str, Any] = Field(default_factory=dict)
    scenarios: List[DCFScenario] = Field(default_factory=list)
    sensitivity_matrix: Dict[str, Any] = Field(default_factory=dict)
    warnings: List[str] = Field(default_factory=list)


class DataQualitySummary(BaseModel):
    completeness_pct: float = 0.0
    screen_coverage_pct: float = 0.0
    screen_covered_count: int = 0
    screen_total_count: int = 8
    screen_missing_fields: List[str] = Field(default_factory=list)
    verified_count: int = 0
    recheck_count: int = 0
    discrepancy_count: int = 0
    failed_count: int = 0
    insufficient_count: int = 0
    overall_status: str = "recheck"  # verified | recheck | discrepancy | failed | insufficient
    discrepancies: List[str] = Field(default_factory=list)
    missing_fields: List[str] = Field(default_factory=list)
    last_error: Optional[str] = None
    last_successful_update: Optional[str] = None
    provenance: List[FieldProvenance] = Field(default_factory=list)


class StockMetrics(BaseModel):
    ticker: str
    name: str
    zh_name: Optional[str] = None
    sector: str = "Information Technology"
    gics_sector: str = "Information Technology"
    industry: str = "Unknown"
    price: Optional[float] = None
    change_pct: Optional[float] = None
    market_cap: Optional[float] = None
    source_sector: Optional[str] = None
    source_rank: Optional[int] = None
    source_review_date: Optional[str] = None
    source_updated_date: Optional[str] = None
    sector_conflict: bool = False
    trading_currency: str = "USD"
    financial_currency: str = "USD"
    fx_rate_to_usd: float = 1.0
    is_adr: bool = False
    is_multi_class: bool = False
    is_seed_template: bool = False
    trade_date: Optional[str] = None
    market_data_timestamp: Optional[str] = None
    market_data_delayed_note: str = "Yahoo Finance 市場報價（約延遲 15 分鐘／休市採最後收盤）"
    market_cap_detail: Optional[MarketCapDetail] = None
    diagnostics_log: List[Dict[str, Any]] = Field(default_factory=list)
    pe_ratio: Optional[float] = None
    forward_pe: Optional[float] = None
    peg_ratio: Optional[float] = None
    pb_ratio: Optional[float] = None
    ps_ratio: Optional[float] = None
    ev_ebitda: Optional[float] = None
    roe: Optional[float] = None
    roa: Optional[float] = None
    roic: Optional[float] = None
    gross_margin: Optional[float] = None
    operating_margin: Optional[float] = None
    net_margin: Optional[float] = None
    revenue_growth: Optional[float] = None      # Standardized to Annual 1Y Growth
    eps_growth: Optional[float] = None          # Standardized to Annual 1Y GAAP Diluted EPS Growth
    debt_to_equity: Optional[float] = None      # Standardized as ratio (x), e.g., 0.84
    current_ratio: Optional[float] = None
    fcf_yield: Optional[float] = None
    free_cash_flow: Optional[float] = None      # Standardized Annual FCF (OCF - CapEx)
    dividend_yield: Optional[float] = None
    payout_ratio: Optional[float] = None
    eps_ttm: Optional[float] = None
    book_value_per_share: Optional[float] = None
    shares_outstanding: Optional[float] = None
    diluted_shares: Optional[float] = None
    total_debt: Optional[float] = None
    total_cash: Optional[float] = None
    week_52_high: Optional[float] = None
    week_52_low: Optional[float] = None
    beta: Optional[float] = None
    description: Optional[str] = None
    ir_url: Optional[str] = None
    historical: List[HistoricalYear] = Field(default_factory=list)
    quarterly: List[QuarterlyPeriod] = Field(default_factory=list)
    revenue_growth_detail: Optional[RevenueGrowthMetrics] = None
    eps_growth_detail: Optional[EpsGrowthMetrics] = None
    cash_flow_detail: Optional[CashFlowMetrics] = None
    roic_detail: Optional[RoicMetrics] = None
    peg_detail: Optional[PegMetrics] = None
    shareholder_detail: Optional[ShareholderReturnMetrics] = None
    analyst_revisions: Optional[AnalystRevisionData] = None
    quality: Optional[QualityDiagnostics] = None
    data_quality: Optional[DataQualitySummary] = None
    data_source: str = "未驗證快取"
    updated_at: Optional[str] = None


class StockAnalysis(StockMetrics):
    score: ScoreBreakdown
    valuation: ValuationSummary
    quality: QualityDiagnostics
    lawrence: LawrenceScoreResult
    data_quality: DataQualitySummary
    red_flags: List[FundamentalRedFlag] = Field(default_factory=list)
    red_flag_count: int = 0
    company_group_key: Optional[str] = None


class ScreenerFilter(BaseModel):
    query: Optional[str] = None
    sector: Optional[str] = None
    min_market_cap_b: Optional[float] = None
    max_market_cap_b: Optional[float] = None
    min_pe: Optional[float] = None
    max_pe: Optional[float] = None
    min_roe: Optional[float] = None
    min_roic: Optional[float] = None
    min_f_score: Optional[int] = None
    min_revenue_growth: Optional[float] = None
    min_gross_margin: Optional[float] = None
    max_debt_to_equity: Optional[float] = None
    min_dividend_yield: Optional[float] = None
    min_score: Optional[float] = None
    min_lawrence_score: Optional[float] = None
    lawrence_eligible_only: bool = False
    valuation_status: Optional[str] = None
    sort_by: str = "score"
    sort_dir: str = "desc"


class DCFRequest(BaseModel):
    model_type: str = Field("FCFF", description="FCFF or FCFE")
    fcf_growth_rate: float = Field(10.0, ge=-20.0, le=50.0)
    terminal_growth_rate: float = Field(3.0, ge=0.0, le=5.5)
    discount_rate: float = Field(9.0, ge=5.0, le=20.0)
    projection_years: int = Field(5, ge=3, le=10)
    target_pe: Optional[float] = Field(None, ge=5.0, le=80.0)


class WatchlistItemCreate(BaseModel):
    ticker: str
    target_price: Optional[float] = None
    note: Optional[str] = ""


class WatchlistItemUpdate(BaseModel):
    target_price: Optional[float] = None
    note: Optional[str] = None


class ResearchNoteUpdate(BaseModel):
    status: Optional[str] = None  # 未評估 | 評估中 | 已完成 | 需覆核
    catalyst_score: Optional[float] = Field(None, ge=0.0, le=10.0)
    catalyst_note: Optional[str] = None
    moat_score: Optional[float] = Field(None, ge=0.0, le=10.0)
    moat_note: Optional[str] = None


class SavedFilterCreate(BaseModel):
    name: str
    filters: Dict[str, Any]
