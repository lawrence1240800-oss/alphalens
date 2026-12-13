from __future__ import annotations

from typing import Dict, List

GICS_SECTORS: List[str] = [
    "Information Technology",
    "Communication Services",
    "Consumer Discretionary",
    "Consumer Staples",
    "Financials",
    "Health Care",
    "Industrials",
    "Energy",
    "Materials",
    "Real Estate",
    "Utilities",
]

GICS_ZH: Dict[str, str] = {
    "Information Technology": "資訊科技",
    "Communication Services": "通訊服務",
    "Consumer Discretionary": "非必需消費",
    "Consumer Staples": "必需消費",
    "Financials": "金融",
    "Health Care": "醫療保健",
    "Industrials": "工業",
    "Energy": "能源",
    "Materials": "原物料",
    "Real Estate": "房地產",
    "Utilities": "公用事業",
}

YAHOO_TO_GICS: Dict[str, str] = {
    "technology": "Information Technology",
    "information technology": "Information Technology",
    "communication services": "Communication Services",
    "consumer cyclical": "Consumer Discretionary",
    "consumer discretionary": "Consumer Discretionary",
    "consumer defensive": "Consumer Staples",
    "consumer staples": "Consumer Staples",
    "financial services": "Financials",
    "financials": "Financials",
    "healthcare": "Health Care",
    "health care": "Health Care",
    "industrials": "Industrials",
    "energy": "Energy",
    "basic materials": "Materials",
    "materials": "Materials",
    "real estate": "Real Estate",
    "utilities": "Utilities",
}


def normalize_gics_sector(raw_sector: str | None) -> str:
    if not raw_sector:
        return "Information Technology"
    key = raw_sector.strip().lower()
    return YAHOO_TO_GICS.get(key, raw_sector.strip())


def is_financial_sector(sector: str | None) -> bool:
    norm = normalize_gics_sector(sector)
    return norm == "Financials"
