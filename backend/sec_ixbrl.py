"""Generic SEC EDGAR Submissions & 10-K Inline XBRL / Cash Flow Statement Parser.

Used as:
1. Tier-2 fallback when SEC Company Facts omits annual OCF or CapEx tags (e.g., custom
   extension tags or non-standard Cash Flow line items).
2. Official SEC 10-K / 10-Q / 8-K filing metadata & link provider for P2 AI Research Assistant.

Zero ticker hardcoding. Strict sign, unit-scaling, and fiscal-year alignment.
"""
from __future__ import annotations

import json
import re
import time
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SEC_CACHE_DIR = DATA_DIR / "sec_cache"

SEC_HEADERS = {
    "User-Agent": "AlphaLensFundamentalApp/2.2 (research@alphalens.local)",
    "Accept-Encoding": "gzip, deflate",
}


def _sec_get(url: str, timeout: int = 20) -> requests.Response:
    last_exc: Optional[Exception] = None
    for attempt in range(3):
        try:
            resp = requests.get(url, headers=SEC_HEADERS, timeout=timeout)
            if resp.status_code == 429:
                time.sleep(1.0 * (attempt + 1))
                continue
            resp.raise_for_status()
            return resp
        except Exception as exc:
            last_exc = exc
            time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"SEC request failed ({url}): {last_exc}")


def fetch_company_submissions(cik: str) -> Optional[Dict[str, Any]]:
    """Fetch and cache SEC EDGAR submissions/CIK{cik}.json (24h cache)."""
    cik_padded = str(cik).zfill(10)
    SEC_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = SEC_CACHE_DIR / f"SUB{cik_padded}.json"
    if cache_file.exists():
        age = time.time() - cache_file.stat().st_mtime
        if age < 24 * 3600:
            try:
                return json.loads(cache_file.read_text(encoding="utf-8"))
            except Exception:
                pass
    try:
        resp = _sec_get(f"https://data.sec.gov/submissions/CIK{cik_padded}.json", timeout=20)
        data = resp.json()
        try:
            cache_file.write_text(json.dumps(data), encoding="utf-8")
        except Exception:
            pass
        return data
    except Exception:
        return None


def get_recent_filings(
    cik: str,
    forms: Tuple[str, ...] = ("10-K", "10-K/A", "20-F", "10-Q", "8-K"),
    limit: int = 12,
) -> List[Dict[str, Any]]:
    """Return recent official SEC filings with direct clickable archive URLs."""
    sub = fetch_company_submissions(cik)
    if not sub:
        return []
    recent = sub.get("filings", {}).get("recent", {})
    f_list = recent.get("form", [])
    filing_dates = recent.get("filingDate", [])
    report_dates = recent.get("reportDate", [])
    accessions = recent.get("accessionNumber", [])
    primary_docs = recent.get("primaryDocument", [])
    primary_descs = recent.get("primaryDocDescription", [])
    items_list = recent.get("items", [])

    cik_num = str(int(cik))
    out: List[Dict[str, Any]] = []
    for i, form in enumerate(f_list):
        if form not in forms:
            continue
        acc = accessions[i] if i < len(accessions) else ""
        doc = primary_docs[i] if i < len(primary_docs) else ""
        if not acc or not doc:
            continue
        acc_clean = acc.replace("-", "")
        base_url = f"https://www.sec.gov/Archives/edgar/data/{cik_num}/{acc_clean}"
        out.append(
            {
                "form": form,
                "filing_date": filing_dates[i] if i < len(filing_dates) else "",
                "report_date": report_dates[i] if i < len(report_dates) else "",
                "accession_number": acc,
                "primary_document": doc,
                "description": primary_descs[i] if i < len(primary_descs) else "",
                "items": items_list[i] if i < len(items_list) else [],
                "base_url": base_url,
                "filing_url": f"{base_url}/{doc}",
                "summary_url": f"{base_url}/FilingSummary.xml",
            }
        )
        if len(out) >= limit:
            break
    return out


class _SimpleTableParser(HTMLParser):
    """Lightweight stdlib HTML table extractor for SEC FilingSummary R*.htm reports."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: List[List[List[str]]] = []
        self._in_table = False
        self._in_row = False
        self._in_cell = False
        self._cur_table: List[List[str]] = []
        self._cur_row: List[str] = []
        self._cur_cell: List[str] = []
        self.full_text_parts: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t == "table":
            self._in_table = True
            self._cur_table = []
        elif t == "tr" and self._in_table:
            self._in_row = True
            self._cur_row = []
        elif t in ("td", "th") and self._in_row:
            self._in_cell = True
            self._cur_cell = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell:
            self._in_cell = False
            txt = re.sub(r"\s+", " ", "".join(self._cur_cell)).strip()
            self._cur_row.append(txt)
        elif t == "tr" and self._in_row:
            self._in_row = False
            if any(c.strip() for c in self._cur_row):
                self._cur_table.append(self._cur_row)
        elif t == "table" and self._in_table:
            self._in_table = False
            if self._cur_table:
                self.tables.append(self._cur_table)

    def handle_data(self, data: str) -> None:
        if data and data.strip():
            self.full_text_parts.append(data.strip())
        if self._in_cell:
            self._cur_cell.append(data)


def _detect_unit_multiplier(header_text: str) -> float:
    low = header_text.lower()
    if "in billions" in low or "$ in billions" in low or "usd ($ in billions)" in low:
        return 1e9
    if "in millions" in low or "$ in millions" in low or "usd ($ in millions)" in low or "(millions)" in low:
        return 1e6
    if "in thousands" in low or "$ in thousands" in low or "usd ($ in thousands)" in low or "(thousands)" in low:
        return 1e3
    return 1.0


def _parse_money_cell(cell: str) -> Optional[float]:
    s = cell.strip()
    if not s or s in ("—", "-", "–", "N/A", "n/a", "$"):
        return None
    neg = False
    if "(" in s and ")" in s:
        neg = True
    cleaned = re.sub(r"[^0-9.\-]", "", s)
    if not cleaned or cleaned in ("-", "."):
        return None
    try:
        val = float(cleaned)
    except ValueError:
        return None
    if neg and val > 0:
        val = -val
    return val


def _extract_year_columns(rows: List[List[str]]) -> Dict[int, str]:
    """Identify column indices mapping to 4-digit fiscal years (e.g. '2025', '2024', '2023')."""
    col_years: Dict[int, str] = {}
    for row in rows[:5]:
        # Check if this row contains 2+ distinct years (2018..2030)
        found: Dict[int, str] = {}
        for idx, cell in enumerate(row):
            m = re.search(r"\b(20[12][0-9])\b", cell)
            if m:
                found[idx] = m.group(1)
        if len(found) >= 1:
            # Map relative to numeric data columns (usually offset 0 is label column)
            if len(found) > len(col_years):
                col_years = found
    return col_years


_OCF_PATTERNS = [
    r"net cash provided by(?: \(used in\))? operating activities",
    r"net cash (?:from|provided by) operating activities",
    r"cash (?:flows? )?(?:provided by|from) operating activities",
    r"cash provided by operations",
    r"operating activities.*net cash",
]

_CAPEX_PATTERNS = [
    r"purchases? of property(?:,| and| &)?(?: plant(?:,| and| &)?)? equipment",
    r"additions? to property(?:,| and| &)?(?: plant(?:,| and| &)?)? equipment",
    r"capital expenditures?",
    r"plant and equipment expenditures?",
    r"payments? (?:to acquire|for) property(?:,| and| &)?(?: plant(?:,| and| &)?)? equipment",
    r"acquisition of property(?:,| and| &)?(?: plant(?:,| and| &)?)? equipment",
    r"expenditures? for property(?:,| and| &)?(?: plant(?:,| and| &)?)? equipment",
    r"purchases? of productive assets",
]

_CAPEX_EXCLUDE = [
    "proceeds",
    "disposal",
    "sale of",
    "sales of",
    "depreciation",
    "incurred but not yet paid",
    "accounts payable",
    "accrued",
    "non-cash",
    "noncash",
    "acquired in business",
    "software",
]


def _match_label(label: str, patterns: List[str], excludes: Optional[List[str]] = None) -> bool:
    low = re.sub(r"\s+", " ", label.strip().lower())
    if excludes and any(ex in low for ex in excludes):
        return False
    return any(re.search(p, low) for p in patterns)


def extract_10k_cashflow_fallback(
    cik: str,
    target_years: Optional[List[str]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Generic Tier-2 SEC 10-K Cash Flow Statement parser via FilingSummary.xml -> R*.htm.
    Returns:
      {
        "ocf": {year: usd_value},
        "capex": {year: positive_usd_outflow_value},
        "source_url": direct_sec_report_url,
        "filing_date": "YYYY-MM-DD",
        "report_title": "...",
        "unit_multiplier": 1e6,
      }
    """
    filings = get_recent_filings(cik, forms=("10-K", "10-K/A", "20-F"), limit=3)
    if not filings:
        return None

    for filing in filings:
        try:
            sum_resp = _sec_get(filing["summary_url"], timeout=15)
            root = ET.fromstring(sum_resp.content)
        except Exception:
            continue

        # Locate Cash Flows report in FilingSummary.xml
        cf_candidates: List[Tuple[int, str, str]] = []
        for rep in root.findall(".//Report"):
            short_name = (rep.findtext("ShortName") or "").strip()
            long_name = (rep.findtext("LongName") or "").strip()
            html_file = (rep.findtext("HtmlFileName") or "").strip()
            if not html_file:
                continue
            combined = f"{short_name} {long_name}".lower()
            if "cash flow" in combined or "cash flows" in combined:
                # Prefer primary statement over parenthetical / supplemental / details
                if any(bad in combined for bad in ("parenthetical", "detail", "supplemental", "table", "schedule")):
                    prio = 2
                elif "consolidated" in combined or "statements of cash" in combined:
                    prio = 0
                else:
                    prio = 1
                cf_candidates.append((prio, html_file, short_name or long_name))

        if not cf_candidates:
            continue

        cf_candidates.sort(key=lambda x: x[0])
        _, html_file, rep_title = cf_candidates[0]
        report_url = f"{filing['base_url']}/{html_file}"

        try:
            rep_resp = _sec_get(report_url, timeout=15)
            parser = _SimpleTableParser()
            parser.feed(rep_resp.text)
        except Exception:
            continue

        if not parser.tables:
            continue

        # Pick largest financial statement table
        main_table = max(parser.tables, key=lambda t: len(t))
        header_blob = " ".join(parser.full_text_parts[:25])
        mult = _detect_unit_multiplier(header_blob)
        year_cols = _extract_year_columns(main_table)
        if not year_cols:
            continue

        # Align year columns with value cells per row
        # In SEC R*.htm, header rows often have 1 label col + N year cols (shifted by 0 or 1)
        year_order = [year_cols[k] for k in sorted(year_cols.keys())]

        ocf_out: Dict[str, float] = {}
        capex_out: Dict[str, float] = {}

        for row in main_table:
            if len(row) < 2:
                continue
            label = row[0]
            nums = [_parse_money_cell(c) for c in row[1:]]
            # Filter out empty currency-symbol cells if they don't align
            non_null_indices = [i for i, v in enumerate(nums) if v is not None]
            if not non_null_indices:
                continue

            # Map numeric values to fiscal years
            mapped: Dict[str, float] = {}
            if len(nums) == len(year_order):
                for yr, v in zip(year_order, nums):
                    if v is not None:
                        mapped[yr] = v * mult
            else:
                # Take non-null cells in left-to-right order matching year_order
                clean_vals = [v for v in nums if v is not None]
                for yr, v in zip(year_order, clean_vals):
                    mapped[yr] = v * mult

            if target_years:
                mapped = {yr: val for yr, val in mapped.items() if yr in target_years}

            if not mapped:
                continue

            if not ocf_out and _match_label(label, _OCF_PATTERNS):
                ocf_out.update(mapped)
            elif _match_label(label, _CAPEX_PATTERNS, excludes=_CAPEX_EXCLUDE):
                # Sum utility + non-utility plant & equipment lines if issuer splits them on the Cash Flow Statement
                for yr, val in mapped.items():
                    capex_out[yr] = capex_out.get(yr, 0.0) + abs(val)

        if ocf_out or capex_out:
            return {
                "ocf": ocf_out,
                "capex": capex_out,
                "source_url": report_url,
                "filing_url": filing["filing_url"],
                "filing_date": filing["filing_date"],
                "report_title": rep_title,
                "unit_multiplier": mult,
            }

    return None
