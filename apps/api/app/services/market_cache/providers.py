"""Optional fallback market data providers (Finnhub, Twelve Data, Alpha Vantage).

All providers enforce fixed HTTPS hostnames, disable HTTP redirects, bound response
sizes, and never include API credentials in logs, errors, or cached payloads.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
import json
import logging
import math
import re
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx

from app.core import settings
from app.services.security.log_filter import redact_sensitive_text

logger = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 4_000_000
DEFAULT_TIMEOUT = httpx.Timeout(10.0, connect=5.0)

FINNHUB_HOST = "finnhub.io"
TWELVEDATA_HOST = "api.twelvedata.com"
ALPHAVANTAGE_HOST = "www.alphavantage.co"

ALLOWED_PROVIDER_HOSTS = frozenset({
    FINNHUB_HOST,
    TWELVEDATA_HOST,
    ALPHAVANTAGE_HOST,
})

_QUERY_SECRET_RE = re.compile(r"(?i)([?&](?:apikey|api_key|key|token)=)[^&\s'\"]+")


class _HttpxSecretFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        sanitized = _QUERY_SECRET_RE.sub(r"\1[REDACTED]", redact_sensitive_text(message))
        if sanitized != message:
            record.msg = sanitized
            record.args = None
        return True


def _install_httpx_secret_filter() -> None:
    httpx_logger = logging.getLogger("httpx")
    if not any(isinstance(f, _HttpxSecretFilter) for f in httpx_logger.filters):
        httpx_logger.addFilter(_HttpxSecretFilter())


class MarketProviderError(RuntimeError):
    """Sanitized upstream market provider error."""


def _validate_fixed_https_url(url: str, expected_host: str) -> str:
    if expected_host not in ALLOWED_PROVIDER_HOSTS:
        raise MarketProviderError("Disallowed market data provider host")
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if (
        parsed.scheme != "https"
        or host != expected_host
        or parsed.port not in (None, 443)
        or parsed.username
        or parsed.password
    ):
        raise MarketProviderError("Blocked non-allowlisted outbound provider URL")
    return url


def _safe_float(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip().rstrip("%").replace(",", "")
    if not text or text.upper() in {"N/A", "NA", "NONE", "NULL", "--"}:
        return None
    try:
        parsed = float(text)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _safe_int(value: Any) -> int:
    parsed = _safe_float(value)
    if parsed is None or parsed < 0:
        return 0
    return int(parsed)


def _infer_timezone(symbol: str) -> str:
    upper = symbol.upper()
    if upper.endswith(".HK"):
        return "Asia/Hong_Kong"
    if upper.endswith(".SS") or upper.endswith(".SZ"):
        return "Asia/Shanghai"
    return "America/New_York"


def _range_days(range_: str) -> int:
    return {
        "1d": 2,
        "5d": 7,
        "1mo": 31,
        "3mo": 92,
        "6mo": 183,
        "1y": 365,
        "5y": 1825,
        "10y": 3650,
        "max": 7300,
    }.get(range_, 365)


def _format_bar_time(dt: datetime, interval: str) -> str:
    utc_dt = dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    if interval in {"1d", "1wk", "1mo"}:
        return utc_dt.date().isoformat()
    return utc_dt.isoformat()


def _sanitize_error_text(text: str, api_key: str) -> str:
    cleaned = _QUERY_SECRET_RE.sub(r"\1[REDACTED]", text)
    return redact_sensitive_text(cleaned, extra_secrets=(api_key,) if api_key else ())


class MarketDataProvider(ABC):
    provider_name: str
    allowed_host: str

    def __init__(
        self,
        api_key: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
    ) -> None:
        self.api_key = (api_key or "").strip()
        if not self.api_key:
            raise ValueError("Market data provider API key is required")
        self._transport = transport
        self._timeout = timeout
        _install_httpx_secret_filter()

    def _get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        _validate_fixed_https_url(url, self.allowed_host)
        client_kwargs: dict[str, Any] = {
            "follow_redirects": False,
            "trust_env": False,
            "timeout": self._timeout,
        }
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        try:
            with httpx.Client(**client_kwargs) as client:
                with client.stream("GET", url, params=params, headers=headers) as response:
                    if 300 <= response.status_code < 400:
                        raise MarketProviderError(
                            f"{self.provider_name} redirect blocked (status {response.status_code})"
                        )
                    if response.status_code >= 400:
                        raise MarketProviderError(
                            f"{self.provider_name} HTTP error {response.status_code}"
                        )
                    try:
                        content_length = int(response.headers.get("Content-Length") or 0)
                    except (TypeError, ValueError):
                        content_length = 0
                    if content_length > MAX_RESPONSE_BYTES:
                        raise MarketProviderError(f"{self.provider_name} response too large")

                    chunks: list[bytes] = []
                    total = 0
                    for chunk in response.iter_bytes(65536):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > MAX_RESPONSE_BYTES:
                            raise MarketProviderError(f"{self.provider_name} response too large")
                        chunks.append(chunk)
                    return json.loads(b"".join(chunks).decode("utf-8"))
        except MarketProviderError:
            raise
        except Exception as exc:
            sanitized = _sanitize_error_text(f"{exc.__class__.__name__}: {exc}", self.api_key)
            raise MarketProviderError(f"{self.provider_name} request failed: {sanitized}") from None

    @abstractmethod
    def get_quote(self, symbol: str) -> dict[str, Any] | None:
        """Fetch and normalize a real-time/delayed quote."""

    @abstractmethod
    def get_bars(self, symbol: str, range_: str, interval: str) -> dict[str, Any] | None:
        """Fetch and normalize OHLCV chart bars."""


class FinnhubProvider(MarketDataProvider):
    provider_name = "finnhub"
    allowed_host = FINNHUB_HOST

    def get_quote(self, symbol: str) -> dict[str, Any] | None:
        upper = symbol.strip().upper()
        payload = self._get_json(
            f"https://{FINNHUB_HOST}/api/v1/quote",
            params={"symbol": upper},
            headers={"X-Finnhub-Token": self.api_key},
        )
        if not isinstance(payload, dict):
            return None
        price = _safe_float(payload.get("c"))
        timestamp = _safe_float(payload.get("t"))
        if price is None or price <= 0 or timestamp == 0:
            return None
        prev_close = _safe_float(payload.get("pc"))
        change = _safe_float(payload.get("d"))
        if change is None and prev_close is not None:
            change = price - prev_close
        change_pct = _safe_float(payload.get("dp"))
        if change_pct is None and prev_close and change is not None:
            change_pct = (change / prev_close) * 100.0
        return {
            "price": round(price, 2),
            "previousClose": round(prev_close, 6) if prev_close is not None and prev_close > 0 else None,
            "change": round(change or 0.0, 2),
            "changePercent": round(change_pct or 0.0, 2),
            "volume": _safe_int(payload.get("v")),
            "source": self.provider_name,
        }

    def get_bars(self, symbol: str, range_: str, interval: str) -> dict[str, Any] | None:
        upper = symbol.strip().upper()
        resolution = {
            "1m": "1",
            "5m": "5",
            "15m": "15",
            "30m": "30",
            "60m": "60",
            "1d": "D",
            "1wk": "W",
            "1mo": "M",
        }.get(interval)
        if resolution is None:
            return None
        now = datetime.now(timezone.utc)
        start = now - timedelta(days=_range_days(range_))
        payload = self._get_json(
            f"https://{FINNHUB_HOST}/api/v1/stock/candle",
            params={
                "symbol": upper,
                "resolution": resolution,
                "from": int(start.timestamp()),
                "to": int(now.timestamp()),
            },
            headers={"X-Finnhub-Token": self.api_key},
        )
        if not isinstance(payload, dict) or payload.get("s") != "ok":
            return None
        timestamps = payload.get("t") or []
        opens = payload.get("o") or []
        highs = payload.get("h") or []
        lows = payload.get("l") or []
        closes = payload.get("c") or []
        volumes = payload.get("v") or []
        bars: list[dict[str, Any]] = []
        for idx, raw_ts in enumerate(timestamps):
            ts = _safe_float(raw_ts)
            o = _safe_float(opens[idx]) if idx < len(opens) else None
            h = _safe_float(highs[idx]) if idx < len(highs) else None
            l = _safe_float(lows[idx]) if idx < len(lows) else None
            c = _safe_float(closes[idx]) if idx < len(closes) else None
            if ts is None or None in {o, h, l, c}:
                continue
            v = _safe_int(volumes[idx]) if idx < len(volumes) else 0
            bars.append({
                "time": _format_bar_time(datetime.fromtimestamp(ts, tz=timezone.utc), interval),
                "open": round(o, 4),
                "high": round(h, 4),
                "low": round(l, 4),
                "close": round(c, 4),
                "volume": v,
            })
        if not bars:
            return None
        is_intraday = interval not in {"1d", "1wk", "1mo"}
        return {
            "ticker": upper,
            "range": range_,
            "interval": interval,
            "seriesType": "line" if range_ == "5d" and is_intraday else "candlestick",
            "timezone": _infer_timezone(upper),
            "source": self.provider_name,
            "lastUpdated": now.isoformat(),
            "bars": bars,
        }


class TwelveDataProvider(MarketDataProvider):
    provider_name = "twelvedata"
    allowed_host = TWELVEDATA_HOST

    def get_quote(self, symbol: str) -> dict[str, Any] | None:
        upper = symbol.strip().upper()
        payload = self._get_json(
            f"https://{TWELVEDATA_HOST}/quote",
            params={"symbol": upper},
            headers={"Authorization": f"apikey {self.api_key}"},
        )
        if not isinstance(payload, dict) or payload.get("status") == "error" or "code" in payload:
            return None
        price = _safe_float(payload.get("close") or payload.get("price"))
        if price is None or price <= 0:
            return None
        prev_close = _safe_float(payload.get("previous_close"))
        change = _safe_float(payload.get("change"))
        if change is None and prev_close is not None:
            change = price - prev_close
        change_pct = _safe_float(payload.get("percent_change"))
        if change_pct is None and prev_close and change is not None:
            change_pct = (change / prev_close) * 100.0
        return {
            "price": round(price, 2),
            "previousClose": round(prev_close, 6) if prev_close is not None and prev_close > 0 else None,
            "change": round(change or 0.0, 2),
            "changePercent": round(change_pct or 0.0, 2),
            "volume": _safe_int(payload.get("volume")),
            "source": self.provider_name,
        }

    def get_bars(self, symbol: str, range_: str, interval: str) -> dict[str, Any] | None:
        upper = symbol.strip().upper()
        td_interval = {
            "1m": "1min",
            "5m": "5min",
            "15m": "15min",
            "30m": "30min",
            "60m": "1h",
            "1d": "1day",
            "1wk": "1week",
            "1mo": "1month",
        }.get(interval)
        if td_interval is None:
            return None
        outputsize = min(5000, max(30, _range_days(range_) * (26 if interval not in {"1d", "1wk", "1mo"} else 1)))
        payload = self._get_json(
            f"https://{TWELVEDATA_HOST}/time_series",
            params={"symbol": upper, "interval": td_interval, "outputsize": outputsize},
            headers={"Authorization": f"apikey {self.api_key}"},
        )
        if not isinstance(payload, dict) or payload.get("status") != "ok":
            return None
        values = payload.get("values")
        if not isinstance(values, list):
            return None

        tz_name = str((payload.get("meta") or {}).get("exchange_timezone") or _infer_timezone(upper))
        market_zone = ZoneInfo(tz_name)
        cutoff_date = (datetime.now(timezone.utc) - timedelta(days=_range_days(range_))).date().isoformat()
        bars: list[dict[str, Any]] = []
        for item in values:
            if not isinstance(item, dict):
                continue
            raw_dt = str(item.get("datetime") or "").strip()
            if not raw_dt:
                continue
            try:
                parsed_dt = datetime.fromisoformat(raw_dt)
            except ValueError:
                continue
            if parsed_dt.tzinfo is None:
                parsed_dt = parsed_dt.replace(tzinfo=market_zone)
            formatted_time = _format_bar_time(parsed_dt, interval)
            if formatted_time[:10] < cutoff_date:
                continue
            o = _safe_float(item.get("open"))
            h = _safe_float(item.get("high"))
            l = _safe_float(item.get("low"))
            c = _safe_float(item.get("close"))
            if None in {o, h, l, c}:
                continue
            bars.append({
                "time": formatted_time,
                "open": round(o, 4),
                "high": round(h, 4),
                "low": round(l, 4),
                "close": round(c, 4),
                "volume": _safe_int(item.get("volume")),
            })
        if not bars:
            return None
        bars.sort(key=lambda bar: str(bar["time"]))
        is_intraday = interval not in {"1d", "1wk", "1mo"}
        return {
            "ticker": upper,
            "range": range_,
            "interval": interval,
            "seriesType": "line" if range_ == "5d" and is_intraday else "candlestick",
            "timezone": tz_name,
            "source": self.provider_name,
            "lastUpdated": datetime.now(timezone.utc).isoformat(),
            "bars": bars,
        }


class AlphaVantageProvider(MarketDataProvider):
    provider_name = "alphavantage"
    allowed_host = ALPHAVANTAGE_HOST

    def get_quote(self, symbol: str) -> dict[str, Any] | None:
        upper = symbol.strip().upper()
        payload = self._get_json(
            f"https://{ALPHAVANTAGE_HOST}/query",
            params={"function": "GLOBAL_QUOTE", "symbol": upper, "apikey": self.api_key},
        )
        if not isinstance(payload, dict) or any(k in payload for k in ("Error Message", "Note", "Information")):
            return None
        quote = payload.get("Global Quote")
        if not isinstance(quote, dict):
            return None
        price = _safe_float(quote.get("05. price"))
        if price is None or price <= 0:
            return None
        prev_close = _safe_float(quote.get("08. previous close"))
        change = _safe_float(quote.get("09. change"))
        if change is None and prev_close is not None:
            change = price - prev_close
        change_pct = _safe_float(quote.get("10. change percent"))
        if change_pct is None and prev_close and change is not None:
            change_pct = (change / prev_close) * 100.0
        return {
            "price": round(price, 2),
            "previousClose": round(prev_close, 6) if prev_close is not None and prev_close > 0 else None,
            "change": round(change or 0.0, 2),
            "changePercent": round(change_pct or 0.0, 2),
            "volume": _safe_int(quote.get("06. volume")),
            "source": self.provider_name,
        }

    def get_bars(self, symbol: str, range_: str, interval: str) -> dict[str, Any] | None:
        upper = symbol.strip().upper()
        is_intraday = interval not in {"1d", "1wk", "1mo"}
        params: dict[str, Any] = {"symbol": upper, "apikey": self.api_key}
        if is_intraday:
            av_interval = f"{interval[:-1]}min" if interval.endswith("m") else None
            if av_interval not in {"1min", "5min", "15min", "30min", "60min"}:
                return None
            params["function"] = "TIME_SERIES_INTRADAY"
            params["interval"] = av_interval
            params["outputsize"] = "full" if range_ != "1d" else "compact"
            series_key = f"Time Series ({av_interval})"
        elif interval == "1d":
            params["function"] = "TIME_SERIES_DAILY"
            params["outputsize"] = "full" if _range_days(range_) > 100 else "compact"
            series_key = "Time Series (Daily)"
        elif interval == "1wk":
            params["function"] = "TIME_SERIES_WEEKLY"
            series_key = "Weekly Time Series"
        else:
            params["function"] = "TIME_SERIES_MONTHLY"
            series_key = "Monthly Time Series"

        payload = self._get_json(f"https://{ALPHAVANTAGE_HOST}/query", params=params)
        if not isinstance(payload, dict) or any(k in payload for k in ("Error Message", "Note", "Information")):
            return None
        series = payload.get(series_key)
        if not isinstance(series, dict):
            return None

        tz_name = _infer_timezone(upper)
        market_zone = ZoneInfo(tz_name)
        cutoff_date = (datetime.now(timezone.utc) - timedelta(days=_range_days(range_))).date().isoformat()
        bars: list[dict[str, Any]] = []
        for raw_ts, row in series.items():
            if not isinstance(row, dict):
                continue
            try:
                parsed_dt = datetime.fromisoformat(str(raw_ts).strip())
            except ValueError:
                continue
            if parsed_dt.tzinfo is None:
                parsed_dt = parsed_dt.replace(tzinfo=market_zone)
            formatted_time = _format_bar_time(parsed_dt, interval)
            if formatted_time[:10] < cutoff_date:
                continue
            o = _safe_float(row.get("1. open"))
            h = _safe_float(row.get("2. high"))
            l = _safe_float(row.get("3. low"))
            c = _safe_float(row.get("4. close"))
            if None in {o, h, l, c}:
                continue
            bars.append({
                "time": formatted_time,
                "open": round(o, 4),
                "high": round(h, 4),
                "low": round(l, 4),
                "close": round(c, 4),
                "volume": _safe_int(row.get("5. volume")),
            })
        if not bars:
            return None
        bars.sort(key=lambda bar: str(bar["time"]))
        return {
            "ticker": upper,
            "range": range_,
            "interval": interval,
            "seriesType": "line" if range_ == "5d" and is_intraday else "candlestick",
            "timezone": tz_name,
            "source": self.provider_name,
            "lastUpdated": datetime.now(timezone.utc).isoformat(),
            "bars": bars,
        }


_PROVIDER_CLASSES: dict[str, type[MarketDataProvider]] = {
    "finnhub": FinnhubProvider,
    "twelvedata": TwelveDataProvider,
    "twelve_data": TwelveDataProvider,
    "alphavantage": AlphaVantageProvider,
    "alpha_vantage": AlphaVantageProvider,
}


def get_fallback_market_provider(
    *,
    provider_name: str | None = None,
    api_key: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> MarketDataProvider | None:
    if not settings.is_cloud_mode() and api_key is None and provider_name is None:
        return None
    key = (api_key if api_key is not None else settings.get_fallback_market_data_api_key()).strip()
    if not key:
        return None
    name = (
        provider_name if provider_name is not None else settings.get_fallback_market_data_provider()
    ).strip().lower()
    cls = _PROVIDER_CLASSES.get(name)
    if cls is None:
        logger.warning("Unknown fallback market data provider configured: %s", name)
        return None
    return cls(key, transport=transport)
