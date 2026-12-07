"""Bounded SEC EDGAR fallback over publicly filed US GAAP facts."""
from __future__ import annotations

import json
import math
import os
from collections import OrderedDict
from datetime import date, datetime
from threading import Lock
from time import monotonic
from typing import Any

import requests

from app.core import settings

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
SEC_DEFAULT_USER_AGENT = "StockLab/1.3 (public-research; https://github.com/maoqiu77/us-stock-dca-journal)"
_CACHE_TTL = 24 * 60 * 60
_CACHE_LIMIT = 64
_cache: OrderedDict[tuple[str, ...], tuple[float, Any]] = OrderedDict()
_cache_lock = Lock()

_ITEMS = {
    "incomeStatement": {
        "Revenue": ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"),
        "Gross Profit": ("GrossProfit",),
        "Operating Income": ("OperatingIncomeLoss",),
        "Net Income": ("NetIncomeLoss",),
        "Diluted EPS": ("EarningsPerShareDiluted",),
    },
    "balanceSheet": {
        "Total Assets": ("Assets",),
        "Cash and Equivalents": ("CashAndCashEquivalentsAtCarryingValue",),
        "Total Liabilities": ("Liabilities",),
        "Long-Term Debt": ("LongTermDebtNoncurrent", "LongTermDebt"),
        "Stockholders Equity": ("StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
    },
    "cashFlow": {
        "Operating Cash Flow": ("NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"),
        "Capital Expenditures": ("PaymentsToAcquirePropertyPlantAndEquipment",),
    },
}


def _fetch_sec_json(url: str, *, timeout: int = 12, max_bytes: int = 25 * 1024 * 1024) -> Any:
    from app.modules.quant_analysis.sources import _read_capped_bytes

    cloud = settings.is_cloud_mode()
    user_agent = os.getenv("SEC_EDGAR_USER_AGENT", "").strip() or SEC_DEFAULT_USER_AGENT
    response = requests.get(url, headers={"User-Agent": user_agent, "Accept": "application/json"},
                            timeout=timeout, stream=True, allow_redirects=not cloud)
    try:
        if cloud and 300 <= response.status_code < 400:
            raise requests.HTTPError("SEC redirect blocked")
        response.raise_for_status()
        return json.loads(_read_capped_bytes(response, max_bytes))
    finally:
        response.close()


def _cached(key: tuple[str, ...], loader):
    # Bound the cache to distilled public data; raw XBRL is never cached.
    with _cache_lock:
        found = _cache.pop(key, None)
        if found and found[0] > monotonic():
            _cache[key] = found
            return found[1]
    value = loader()
    if value is not None:
        with _cache_lock:
            _cache[key] = (monotonic() + _CACHE_TTL, value)
            while len(_cache) > _CACHE_LIMIT:
                _cache.popitem(last=False)
    return value


def _ticker_map(payload: Any) -> dict[str, str]:
    result = {}
    for row in payload.values() if isinstance(payload, dict) else ():
        if not isinstance(row, dict):
            continue
        ticker, cik = row.get("ticker"), str(row.get("cik_str", ""))
        if isinstance(ticker, str) and cik.isascii() and cik.isdecimal() and 1 <= len(cik) <= 10:
            result[ticker.upper()] = cik.zfill(10)
    return result


def _filing_date(raw: Any) -> date:
    return datetime.strptime(str(raw), "%Y-%m-%d").date()


def _select_values(gaap, tags, *, unit, effective, annual, instant):
    selected: dict[date, tuple[date, str, float]] = {}
    for tag in tags:
        candidates: dict[date, tuple[date, str, float]] = {}
        units = (gaap.get(tag) or {}).get("units") or {}
        for fact in units.get(unit, []):
            if not isinstance(fact, dict):
                continue
            form = str(fact.get("form", ""))
            if form not in ({"10-K", "10-K/A", "20-F", "20-F/A"} if annual else {"10-Q", "10-Q/A", "10-K", "10-K/A", "20-F", "20-F/A"}):
                continue
            try:
                filed = _filing_date(fact["filed"])
                end = _filing_date(fact["end"])
                raw = fact["val"]
                if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
                    continue
                if not instant:
                    span = (end - _filing_date(fact["start"])).days
                    low, high = (330, 390) if annual else (70, 115)
                    if not low <= span <= high:
                        continue
                elif fact.get("start"):
                    continue
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if not end <= filed <= effective or end in selected:
                continue
            if end not in candidates or filed > candidates[end][0]:
                candidates[end] = (filed, form, raw)
        selected.update(candidates)
    return sorted(selected.items(), reverse=True)[:2]


def extract_sec_fundamentals(facts: Any, *, ticker: str, cik: str, effective_date: str) -> dict[str, Any] | None:
    effective = _filing_date(effective_date)
    gaap = (facts.get("facts") or {}).get("us-gaap") if isinstance(facts, dict) else None
    if not isinstance(gaap, dict):
        return None
    sections = {}
    filings = []
    for annual in (False, True):
        output = {}
        for section, items in _ITEMS.items():
            lines = {}
            for label, tags in items.items():
                unit = "USD/shares" if label == "Diluted EPS" else "USD"
                selected = _select_values(gaap, tags, unit=unit, effective=effective, annual=annual, instant=section == "balanceSheet")
                if not selected:
                    continue
                lines[label] = [{"periodEnd": end.isoformat(), "filedDate": filed.isoformat(), "form": form,
                                 "value": value, "unit": unit} for end, (filed, form, value) in selected]
                filings.extend((end, filed, form) for end, (filed, form, _) in selected)
            if lines:
                output[section] = lines
        sections["annualFinancials" if annual else "quarterlyFinancials"] = output
    if not filings:
        return None
    period, filed, form = max(filings)
    age = (effective - filed).days
    if age > 100:
        return None
    return {"role": "company_fundamentals", "ticker": ticker, "sourceVendor": "sec-edgar", "cik": cik,
            "asOf": effective.isoformat(), "latestReportDate": filed.isoformat(), "latestFiledDate": filed.isoformat(),
            "latestForm": form, "latestFinancialPeriodEnd": period.isoformat(), "latestReportAgeDays": age,
            "freshnessStatus": "fresh" if age <= 45 else "aging",
            "freshnessWeight": round(1 - max(0, age - 45) / 55 * 0.75, 3),
            "dataLimitations": [] if age <= 45 else ["最近财报已超过 45 天，分析时应降低权重。"], **sections}


def collect_sec_edgar_fundamentals(ticker: str, effective_date: str, *, fetcher=None) -> dict[str, Any] | None:
    fetch = fetcher or _fetch_sec_json
    ticker = ticker.upper().strip()
    try:
        lookup = lambda: _ticker_map(fetch(SEC_TICKERS_URL))
        mapping = lookup() if fetcher is not None else _cached(("tickers",), lookup)
        cik = mapping.get(ticker) or mapping.get(ticker.replace(".", "-"))
        if cik is None:
            return None
        url = SEC_FACTS_URL.format(cik=cik)
        def load():
            return extract_sec_fundamentals(fetch(url), ticker=ticker, cik=cik, effective_date=effective_date)
        data = load() if fetcher is not None else _cached((ticker, effective_date), load)
        if data is None:
            return None
        return {"analyst": "fundamentals", "status": "available", "data": data,
                "sources": [{"name": "sec-edgar", "url": url, "asOf": data["latestFiledDate"], "available": True}]}
    except (requests.RequestException, ValueError, TypeError, AttributeError, OverflowError):
        return None
