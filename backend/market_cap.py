from __future__ import annotations

from datetime import date, datetime
from typing import Any, Dict, List, Optional

from .models import MarketCapDetail

# Issuers with multiple public/voting share classes where a single-class cover-page share count
# cannot safely be multiplied by one share class's price without full multi-class verification.
MULTI_CLASS_ISSUERS = {
    "GOOGL", "GOOG", "BRK-B", "BRK-A", "META", "MA", "V",
    "FOXA", "FOX", "NWSA", "NWS", "Z", "ZG", "SNAP", "PINS",
    "LYFT", "RDDT", "DUOL", "DASH", "APP", "PLTR", "RBLX",
    "U", "GTLB", "PATH", "DELL", "BABA", "JD", "PDD", "BIDU",
}


def _parse_iso_date(val: Optional[str]) -> Optional[date]:
    if not val:
        return None
    try:
        return datetime.strptime(str(val)[:10], "%Y-%m-%d").date()
    except Exception:
        return None


def resolve_market_cap(
    *,
    ticker: str,
    price: Optional[float],
    price_currency: str,
    trading_currency: str,
    quote_timestamp: Optional[str],
    trade_date: Optional[str],
    quote_source: str,
    direct_info_mcap: Optional[float] = None,
    direct_fast_info_mcap: Optional[float] = None,
    sec_common_shares: Optional[Dict[str, Any]] = None,
    is_adr: bool = False,
    is_multi_class: Optional[bool] = None,
    splits_after_shares_date: Optional[List[Dict[str, Any]]] = None,
    prev_live_mcap: Optional[float] = None,
    prev_live_mcap_detail: Optional[MarketCapDetail] = None,
    prev_live_updated_at: Optional[str] = None,
    failure_reasons: Optional[List[str]] = None,
    reference_date: Optional[date] = None,
) -> MarketCapDetail:
    """
    Deterministic Market Cap resolution pipeline:
    1. Authorized direct market cap (Yahoo quoteSummary -> Yahoo fast_info).
    2. Verified derived market cap (Valid Price x Verified SEC Common Shares Outstanding)
       strictly for ordinary single-class equities in the same currency, with full guards
       against ADRs, multi-class shares, stale filings (>400d), post-filing splits, and
       SEC unit-scaling errors.
    3. Stale preservation of previously verified live market cap (NEVER preloaded FY2024 seed).
    4. Explicit NULL / insufficient with exact root-cause classification.
    """
    sym = ticker.upper().strip()
    reasons = list(failure_reasons or [])
    ref_d = reference_date or _parse_iso_date(trade_date) or date.today()
    multi = is_multi_class if is_multi_class is not None else (sym in MULTI_CLASS_ISSUERS)

    # 1A. Direct Market Cap from Yahoo quoteSummary (info)
    if direct_info_mcap is not None and direct_info_mcap > 0:
        return MarketCapDetail(
            value=round(float(direct_info_mcap), 2),
            method="direct",
            label="直接取得市值",
            source="Yahoo Finance (quoteSummary)",
            currency=trading_currency,
            unit=trading_currency,
            price_used=price,
            quote_timestamp=quote_timestamp,
            trade_date=trade_date,
            formula="Authorized Provider Direct Market Cap",
            status="verified",
            stale=False,
        )

    # 1B. Direct Market Cap from Yahoo fast_info (separate lightweight endpoint)
    if direct_fast_info_mcap is not None and direct_fast_info_mcap > 0:
        return MarketCapDetail(
            value=round(float(direct_fast_info_mcap), 2),
            method="direct",
            label="直接取得市值",
            source="Yahoo Finance (fast_info)",
            currency=trading_currency,
            unit=trading_currency,
            price_used=price,
            quote_timestamp=quote_timestamp,
            trade_date=trade_date,
            formula="Authorized Provider Direct Market Cap (fast_info)",
            status="verified",
            stale=False,
            note="quoteSummary 暫無直接市值，已自動由 Yahoo fast_info 取得直接發行人市值",
        )

    # 2. Verified Derived Market Cap (推算市值) for ordinary single-class equities ONLY
    derivation_block_reason: Optional[str] = None
    if price is None or price <= 0:
        derivation_block_reason = "缺少有效股價，無法推算市值"
    elif (price_currency or "").upper() != (trading_currency or "").upper():
        derivation_block_reason = f"報價幣別 ({price_currency}) 與交易幣別 ({trading_currency}) 不一致，拒絕跨幣別推算"
    elif is_adr:
        derivation_block_reason = (
            "ADR 標的（如 20-F 海外普通股）禁止以美股 ADR 報價直接乘海外普通股總數，需取得直接發行人市值或已核實 ADR 比例"
        )
    elif multi:
        derivation_block_reason = (
            "多股類發行人（如 Class A/B/C 結構）無法單純以單一類別股價乘單一申報股數推算總市值，需取得直接發行人總市值"
        )
    elif not sec_common_shares or not sec_common_shares.get("value"):
        derivation_block_reason = "SEC Company Facts 缺少有效的普通股在外股數（dei / us-gaap CommonStockSharesOutstanding）"
    else:
        sh_val = sec_common_shares.get("value")
        sh_unit = str(sec_common_shares.get("unit") or "").lower()
        sh_end = sec_common_shares.get("as_of_date")
        sh_filed = sec_common_shares.get("filing_date")
        sh_form = sec_common_shares.get("form")
        sh_tag = sec_common_shares.get("tag")
        sh_unit_err = sec_common_shares.get("unit_error_flag")

        as_of_d = _parse_iso_date(sh_end)
        age_days = (ref_d - as_of_d).days if as_of_d else None

        if sh_unit != "shares":
            derivation_block_reason = f"SEC 股數單位非 shares（實際為 {sh_unit or '未知'}），拒絕推算"
        elif sh_val is None or float(sh_val) <= 0:
            derivation_block_reason = "SEC 申報在外普通股數為無效值（≤ 0），拒絕推算"
        elif sh_unit_err:
            derivation_block_reason = f"偵測到 SEC 股數單位異常（{sh_unit_err}），依 SEC 2022 數據品質提示拒絕推算"
        elif age_days is not None and age_days > 400:
            derivation_block_reason = f"SEC 股數基準日過舊（{sh_end}，距今 {age_days} 日 > 400 日），拒絕用於當期推算"
        elif splits_after_shares_date and len(splits_after_shares_date) > 0:
            sp_txt = ", ".join(f"{x.get('date')} ({x.get('ratio')}:1)" for x in splits_after_shares_date)
            derivation_block_reason = f"股數基準日 ({sh_end}) 之後發生股票拆分（{sp_txt}），未經拆股調整前禁止直接相乘推算"
        else:
            derived = round(float(price) * float(sh_val), 2)
            return MarketCapDetail(
                value=derived,
                method="derived",
                label="推算市值",
                source=f"{quote_source} × SEC EDGAR Company Facts ({sh_tag})",
                currency=trading_currency,
                unit=trading_currency,
                price_used=round(float(price), 4),
                price_currency=price_currency,
                shares_used=float(sh_val),
                shares_unit="shares",
                shares_as_of_date=sh_end,
                shares_filing_date=sh_filed,
                shares_form=sh_form,
                shares_tag=sh_tag,
                quote_timestamp=quote_timestamp,
                trade_date=trade_date,
                formula=f"推算市值 = 有效報價 ({price_currency} {float(price):.2f}) × SEC 在外普通股數 ({int(round(float(sh_val))):,} shares)",
                status="verified",
                stale=False,
                note=(
                    f"直接市值暫未取得（{'；'.join(reasons) if reasons else '供應商缺欄'}），"
                    f"已改以同一幣別有效報價 × SEC {sh_form or '10-K/Q'} 申報在外普通股數核實推算（股數基準日 {sh_end}，申報日 {sh_filed}）"
                ),
            )

    if derivation_block_reason:
        reasons.append(derivation_block_reason)

    # 3. Preserve previously verified LIVE market cap as stale (NEVER preloaded FY2024 seed!)
    if prev_live_mcap is not None and prev_live_mcap > 0:
        return MarketCapDetail(
            value=round(float(prev_live_mcap), 2),
            method="stale",
            label="保留舊值（待覆核）",
            source=prev_live_mcap_detail.source if prev_live_mcap_detail else "先前已核實快取",
            currency=trading_currency,
            unit=trading_currency,
            price_used=prev_live_mcap_detail.price_used if prev_live_mcap_detail else None,
            shares_used=prev_live_mcap_detail.shares_used if prev_live_mcap_detail else None,
            shares_as_of_date=prev_live_mcap_detail.shares_as_of_date if prev_live_mcap_detail else None,
            shares_filing_date=prev_live_mcap_detail.shares_filing_date if prev_live_mcap_detail else None,
            shares_tag=prev_live_mcap_detail.shares_tag if prev_live_mcap_detail else None,
            quote_timestamp=prev_live_mcap_detail.quote_timestamp if prev_live_mcap_detail else prev_live_updated_at,
            trade_date=prev_live_mcap_detail.trade_date if prev_live_mcap_detail else None,
            formula=prev_live_mcap_detail.formula if prev_live_mcap_detail else "保留前次成功同步之有效市值",
            status="recheck",
            stale=True,
            failure_reason="；".join(reasons) if reasons else "本次抓取未能取得最新市值，已保留前次有效數值",
            note=f"本次同步失敗已保留前次成功市值（前次成功時間：{prev_live_updated_at or '未知'}），請勿視為當期最新核實值",
        )

    # 4. Unknown / Insufficient (strict NULL — never fabricate or coerce to 0!)
    return MarketCapDetail(
        value=None,
        method="insufficient",
        label="資料不足",
        source="資料不足",
        currency=trading_currency,
        unit=trading_currency,
        price_used=price,
        quote_timestamp=quote_timestamp,
        trade_date=trade_date,
        formula="Direct Market Cap 或 Valid Price × Verified SEC Common Shares Outstanding",
        status="insufficient",
        stale=False,
        failure_reason="；".join(reasons) if reasons else "無法取得直接市值且不符合安全推算條件",
    )
