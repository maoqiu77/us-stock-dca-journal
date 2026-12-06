from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

import fakeredis
import httpx
from sqlalchemy import select

from app.core import auth, database
from app.core.db.engine import dispose_engines, get_engine, init_cloud_db
from app.core.db.models import BoardCache, MarketDataCache
from app.core.redis_client import get_sync_redis, set_sync_redis
from app.modules import market
from app.modules.market_board import cloud_store
from app.modules.market_board.cache import FieldCache
from app.modules.market_board.models import ObservationMeta, Quote
from app.modules.market_board.store import BoardStore
from app.modules.quant_analysis import sources
from app.services.market_cache import (
    AlphaVantageProvider,
    FinnhubProvider,
    MarketProviderError,
    TwelveDataProvider,
    acquire_lock,
    bars_cache_key,
    bars_ttl_seconds,
    fred_cache_key,
    get_or_fetch_shared,
    is_nyse_open,
    lock_redis_key,
    quote_cache_key,
    quote_ttl_seconds,
    release_lock,
    renew_lock,
    stale_redis_key,
    write_shared_cache,
)


class _CloudCacheHarness(TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.local_path = Path(self.tmp.name) / "local.db"
        self.local_path.write_bytes(b"local-sentinel")
        self.cloud_db_url = f"sqlite:///{Path(self.tmp.name) / 'cloud.db'}"
        self.env = patch.dict(
            "os.environ",
            {
                "APP_MODE": "cloud",
                "DATABASE_URL": self.cloud_db_url,
                "FALLBACK_MARKET_DATA_API_KEY": "",
                "DEFAULT_FRED_API_KEY": "",
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(dispose_engines)
        self.db_patch = patch.object(database, "DB_PATH", self.local_path)
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        init_cloud_db(self.cloud_db_url)

        self.redis = fakeredis.FakeRedis()
        set_sync_redis(self.redis)
        self.addCleanup(set_sync_redis, None)
        self.addCleanup(self.assert_local_untouched)

    def assert_local_untouched(self) -> None:
        self.assertEqual(self.local_path.read_bytes(), b"local-sentinel")


class SharedMarketCacheTests(_CloudCacheHarness):
    def test_required_keys_and_nyse_ttls(self) -> None:
        self.assertEqual(quote_cache_key("qqq"), "mkt:quote:QQQ")
        self.assertEqual(bars_cache_key("aapl", "5m", "1d"), "mkt:bars:AAPL:5m:1d")
        self.assertEqual(
            fred_cache_key("fedfunds", "2026-08-20", "2026-08-20"),
            "mkt:fred:FEDFUNDS:2026-08-20:2026-08-20",
        )

        # 2026-08-26 10:30 America/New_York (14:30 UTC) -> NYSE open
        nyse_open_dt = datetime(2026, 8, 26, 14, 30, tzinfo=timezone.utc)
        # 2026-08-26 17:00 America/New_York (21:00 UTC) -> NYSE closed
        nyse_after_dt = datetime(2026, 8, 26, 21, 0, tzinfo=timezone.utc)
        # 2026-08-29 (Saturday) -> NYSE closed
        nyse_weekend_dt = datetime(2026, 8, 29, 15, 0, tzinfo=timezone.utc)

        self.assertTrue(is_nyse_open(nyse_open_dt))
        self.assertFalse(is_nyse_open(nyse_after_dt))
        self.assertFalse(is_nyse_open(nyse_weekend_dt))
        self.assertEqual(quote_ttl_seconds(nyse_open_dt), 90)
        self.assertEqual(quote_ttl_seconds(nyse_after_dt), 1800)
        self.assertEqual(quote_ttl_seconds(nyse_weekend_dt), 1800)
        self.assertEqual(bars_ttl_seconds("5m"), 900)
        self.assertEqual(bars_ttl_seconds("1d"), 3600)

    def test_local_mode_bypasses_redis_and_cloud_db(self) -> None:
        with patch.dict("os.environ", {"APP_MODE": "local"}):
            self.assertIsNone(get_sync_redis())
            with (
                patch.object(
                    market,
                    "_try_yahoo_quotes",
                    return_value={
                        "QQQ": {
                            "price": 500.0,
                            "change": 1.0,
                            "changePercent": 0.2,
                            "volume": 1000,
                            "source": "yahoo",
                        }
                    },
                ) as yahoo_quotes,
                patch.object(market, "_try_yfinance_quotes", return_value={}),
                patch.object(market, "_try_nasdaq_quotes", return_value={}),
            ):
                first = market.get_quotes([{"ticker": "QQQ", "name": "QQQ", "market": "US"}])
                second = market.get_quotes([{"ticker": "QQQ", "name": "QQQ", "market": "US"}])

        self.assertEqual(yahoo_quotes.call_count, 2)
        self.assertEqual(first[0]["price"], 500.0)
        self.assertNotIn("is_stale", first[0])
        self.assertEqual(second[0]["price"], 500.0)
        self.assertEqual(self.redis.keys("*"), [])

    def test_cross_user_quote_and_chart_sharing_and_stale_redis_pg_fallback(self) -> None:
        symbols = [{"ticker": "QQQ", "name": "Invesco QQQ", "market": "US"}]
        open_dt = datetime(2026, 8, 26, 14, 30, tzinfo=timezone.utc)
        yahoo_quote_payload = {
            "QQQ": {
                "price": 512.34,
                "change": 2.1,
                "changePercent": 0.41,
                "volume": 25000,
                "source": "yahoo",
            }
        }
        yahoo_chart_payload = {
            "ticker": "QQQ",
            "range": "1y",
            "interval": "1d",
            "seriesType": "candlestick",
            "timezone": "America/New_York",
            "source": "yahoo",
            "lastUpdated": open_dt.isoformat(),
            "bars": [
                {
                    "time": "2026-08-25",
                    "open": 510.0,
                    "high": 513.0,
                    "low": 509.0,
                    "close": 512.34,
                    "volume": 25000,
                }
            ],
        }

        with (
            patch("app.services.market_cache.shared_cache.is_nyse_open", return_value=True),
            patch.object(market, "_try_yahoo_quotes", return_value=yahoo_quote_payload) as q_yahoo,
            patch.object(market, "_try_yfinance_quotes", return_value={}),
            patch.object(market, "_try_nasdaq_quotes", return_value={}),
            patch.object(market, "_try_yahoo_chart", return_value=yahoo_chart_payload) as c_yahoo,
            patch.object(market, "_try_yfinance_chart", return_value=None),
            patch.object(market, "_try_nasdaq_chart", return_value=None),
        ):
            with auth.use_user(auth.CurrentUser("user-a", "a@example.invalid")):
                q_a = market.get_quotes(symbols)
                c_a = market.get_chart("QQQ", "1y", "1d")
            with auth.use_user(auth.CurrentUser("user-b", "b@example.invalid")):
                q_b = market.get_quotes(symbols)
                c_b = market.get_chart("QQQ", "1y", "1d")

        self.assertEqual(q_yahoo.call_count, 1)
        self.assertEqual(c_yahoo.call_count, 1)
        self.assertEqual(q_a[0]["price"], 512.34)
        self.assertEqual(q_b[0]["price"], 512.34)
        self.assertFalse(q_b[0]["is_stale"])
        self.assertEqual(c_a["bars"][0]["close"], 512.34)
        self.assertEqual(c_b["bars"][0]["close"], 512.34)
        self.assertFalse(c_b["is_stale"])

        # Verify required Redis keys and TTL bounds
        q_ttl = self.redis.ttl("mkt:quote:QQQ")
        c_ttl = self.redis.ttl("mkt:bars:QQQ:1d:1y")
        self.assertTrue(0 < q_ttl <= 90)
        self.assertTrue(900 < c_ttl <= 3600)

        # Verify Postgres MarketDataCache persisted both keys
        with get_engine().connect() as db:
            pg_keys = set(db.scalars(select(MarketDataCache.__table__.c.cache_key)))
        self.assertIn("mkt:quote:QQQ", pg_keys)
        self.assertIn("mkt:bars:QQQ:1d:1y", pg_keys)

        # Expire fresh Redis key only -> stale Redis fallback when upstream fails
        self.redis.delete("mkt:quote:QQQ")
        with (
            patch.object(market, "_try_yahoo_quotes", return_value={}),
            patch.object(market, "_try_yfinance_quotes", return_value={}),
            patch.object(market, "_try_nasdaq_quotes", return_value={}),
        ):
            stale_from_redis = market.get_quotes(symbols)
        self.assertEqual(stale_from_redis[0]["price"], 512.34)
        self.assertTrue(stale_from_redis[0]["is_stale"])
        self.assertTrue(stale_from_redis[0]["isStale"])
        self.assertTrue(stale_from_redis[0]["updatedAt"])

        # Flush Redis completely -> Postgres MarketDataCache stale fallback when upstream fails
        self.redis.flushall()
        with (
            patch.object(market, "_try_yahoo_quotes", return_value={}),
            patch.object(market, "_try_yfinance_quotes", return_value={}),
            patch.object(market, "_try_nasdaq_quotes", return_value={}),
        ):
            stale_from_pg = market.get_quotes(symbols)
        self.assertEqual(stale_from_pg[0]["price"], 512.34)
        self.assertTrue(stale_from_pg[0]["is_stale"])

    def test_errors_and_credentials_are_never_cached(self) -> None:
        self.assertIsNone(
            write_shared_cache(
                "mkt:quote:BAD",
                {"price": None, "source": "unavailable", "status": "unavailable"},
                ttl_seconds=90,
            )
        )
        self.assertIsNone(
            write_shared_cache(
                "mkt:quote:LEAK",
                {"price": 100.0, "api_key": "secret-val", "source": "yahoo"},
                ttl_seconds=90,
            )
        )
        self.assertIsNone(
            write_shared_cache(
                "mkt:quote:LEAK2",
                {"price": 100.0, "note": "contains-super-secret", "source": "yahoo"},
                ttl_seconds=90,
                extra_secrets=("super-secret",),
            )
        )
        self.assertIsNone(self.redis.get("mkt:quote:BAD"))
        self.assertIsNone(self.redis.get("mkt:quote:LEAK"))
        self.assertIsNone(self.redis.get("mkt:quote:LEAK2"))

    def test_lock_compare_delete_renew_singleflight_and_follower_timeout(self) -> None:
        lock_key = lock_redis_key("mkt:quote:NVDA")
        self.assertTrue(acquire_lock(self.redis, lock_key, "owner-1", ttl_seconds=35))
        self.assertTrue(0 < self.redis.ttl(lock_key) <= 35)
        # Wrong token cannot release or renew (WATCH fallback in fakeredis)
        self.assertFalse(release_lock(self.redis, lock_key, "wrong-owner"))
        self.assertFalse(renew_lock(self.redis, lock_key, "wrong-owner", ttl_seconds=35))
        self.assertTrue(renew_lock(self.redis, lock_key, "owner-1", ttl_seconds=35))
        self.assertTrue(release_lock(self.redis, lock_key, "owner-1"))
        self.assertIsNone(self.redis.get(lock_key))

        # Verify Lua eval path is attempted when supported
        with patch.object(self.redis, "eval", return_value=1) as eval_mock:
            self.assertTrue(release_lock(self.redis, lock_key, "owner-lua"))
            eval_mock.assert_called_once()

        # Singleflight coalescing across concurrent workers
        calls = 0

        def slow_loader() -> dict:
            nonlocal calls
            calls += 1
            time.sleep(0.15)
            return {"price": 222.0, "source": "yahoo"}

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(
                    lambda _: get_or_fetch_shared(
                        "mkt:quote:NVDA",
                        ttl_seconds=90,
                        loader=slow_loader,
                        lock_ttl_seconds=2,
                        renew_interval_seconds=0.05,
                    ),
                    range(4),
                )
            )
        self.assertEqual(calls, 1)
        self.assertTrue(all(r.data and r.data["price"] == 222.0 for r in results))

        # Long-running loader triggers lock renewal and outlives initial 1s TTL
        observed_ttls: list[int] = []

        def long_loader() -> dict:
            time.sleep(0.35)
            observed_ttls.append(self.redis.ttl(lock_redis_key("mkt:quote:RENEW")))
            return {"price": 333.0, "source": "yahoo"}

        renewed = get_or_fetch_shared(
            "mkt:quote:RENEW",
            ttl_seconds=90,
            loader=long_loader,
            lock_ttl_seconds=1,
            renew_interval_seconds=0.1,
        )
        self.assertEqual(renewed.data["price"], 333.0)
        self.assertTrue(observed_ttls and observed_ttls[0] >= 1)

        # Follower timeout returns stale without calling upstream when lock remains held
        write_shared_cache("mkt:quote:HELD", {"price": 123.0, "source": "yahoo"}, ttl_seconds=90)
        self.redis.delete("mkt:quote:HELD")
        self.redis.set(lock_redis_key("mkt:quote:HELD"), "other-worker", nx=True, ex=35)
        follower_calls = 0

        def should_not_run() -> dict:
            nonlocal follower_calls
            follower_calls += 1
            return {"price": 999.0, "source": "yahoo"}

        follower_result = get_or_fetch_shared(
            "mkt:quote:HELD",
            ttl_seconds=90,
            loader=should_not_run,
            follower_timeout_seconds=0.12,
        )
        self.assertEqual(follower_calls, 0)
        self.assertTrue(follower_result.is_stale)
        self.assertEqual(follower_result.data["price"], 123.0)


class BoardCloudCacheTests(_CloudCacheHarness):
    def test_board_l1_redis_l2_postgres_and_singleflight_lock(self) -> None:
        now = datetime(2026, 8, 26, 15, 0, tzinfo=timezone.utc)
        expires = (now + timedelta(seconds=30)).isoformat()
        retain = (now + timedelta(days=7)).isoformat()

        cloud_store.write_cache("fixture:board:AAPL", {"price": "195.5"}, expires, retain)
        self.assertIsNotNone(self.redis.get("mkt:board:fixture:board:AAPL"))

        # L1 Redis hit does not query Postgres BoardCache
        with patch("app.modules.market_board.cloud_store.get_engine", side_effect=AssertionError("PG should not be hit")):
            l1 = cloud_store.read_cache("fixture:board:AAPL")
        self.assertEqual(l1["price"], "195.5")

        # L1 miss falls back to L2 Postgres and backfills L1 Redis
        self.redis.delete("mkt:board:fixture:board:AAPL")
        l2 = cloud_store.read_cache("fixture:board:AAPL")
        self.assertEqual(l2["price"], "195.5")
        self.assertIsNotNone(self.redis.get("mkt:board:fixture:board:AAPL"))
        with get_engine().connect() as db:
            self.assertIsNotNone(
                db.scalar(select(BoardCache.__table__.c.cache_key).where(BoardCache.__table__.c.cache_key == "fixture:board:AAPL"))
            )

        # FieldCache coalesces concurrent refresh calls across threads in cloud mode
        store = BoardStore(Path(self.tmp.name) / "unused.db")
        field_cache = FieldCache(store, lambda: now)
        loader_calls = 0

        def load_quote() -> Quote:
            nonlocal loader_calls
            loader_calls += 1
            time.sleep(0.1)
            return Quote(
                instrument_key="US:XNAS:AAPL:STOCK",
                price="210.0",
                meta=ObservationMeta(source="fixture", fetched_at=now, as_of=now),
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            rows = list(
                pool.map(
                    lambda _: field_cache.get("fixture", "US:XNAS:AAPL:STOCK", "quote", Quote, load_quote, refresh=True),
                    range(4),
                )
            )
        self.assertEqual(loader_calls, 1)
        self.assertTrue(all(str(row.price) == "210.0" for row in rows))

        # cached_only returns immediately even if Redis lock is held by another worker
        self.redis.set("mkt:lock:board:fixture:US:XNAS:AAPL:STOCK:quote::::1", "held", nx=True, ex=35)
        cached_row = field_cache.get(
            "fixture",
            "US:XNAS:AAPL:STOCK",
            "quote",
            Quote,
            lambda: (_ for _ in ()).throw(AssertionError("loader must not run")),
            cached_only=True,
        )
        self.assertEqual(str(cached_row.price), "210.0")


class FallbackProvidersAndFredTests(_CloudCacheHarness):
    def test_optional_providers_enforce_fixed_hosts_no_redirects_and_no_secret_leaks(self) -> None:
        fixture_value = "fb-secret-xyz-123"
        seen_urls: list[str] = []
        seen_headers: list[dict[str, str]] = []

        def finnhub_handler(request: httpx.Request) -> httpx.Response:
            seen_urls.append(str(request.url))
            seen_headers.append(dict(request.headers))
            if request.url.path == "/api/v1/quote":
                return httpx.Response(200, json={"c": 188.5, "pc": 185.0, "d": 3.5, "dp": 1.89, "t": 1700000000})
            if request.url.path == "/api/v1/stock/candle":
                return httpx.Response(
                    200,
                    json={"s": "ok", "t": [1756080000], "o": [185.0], "h": [189.0], "l": [184.0], "c": [188.5], "v": [1000]},
                )
            return httpx.Response(404)

        finnhub = FinnhubProvider(fixture_value, transport=httpx.MockTransport(finnhub_handler))
        q = finnhub.get_quote("AAPL")
        bars = finnhub.get_bars("AAPL", "1mo", "1d")
        self.assertEqual(q["price"], 188.5)
        self.assertEqual(q["source"], "finnhub")
        self.assertEqual(bars["source"], "finnhub")
        self.assertEqual(len(bars["bars"]), 1)
        self.assertTrue(all(fixture_value not in u for u in seen_urls))
        self.assertEqual(seen_headers[0]["x-finnhub-token"], fixture_value)

        # TwelveData uses Authorization header, no credential in URL
        td_urls: list[str] = []
        td_headers: list[dict[str, str]] = []

        def td_handler(request: httpx.Request) -> httpx.Response:
            td_urls.append(str(request.url))
            td_headers.append(dict(request.headers))
            if request.url.path == "/quote":
                return httpx.Response(200, json={"close": "190.2", "previous_close": "188.0", "change": "2.2", "percent_change": "1.17", "volume": "500"})
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "meta": {"exchange_timezone": "America/New_York"},
                    "values": [{"datetime": "2026-08-25", "open": "188", "high": "191", "low": "187", "close": "190.2", "volume": "500"}],
                },
            )

        td = TwelveDataProvider("td-secret-456", transport=httpx.MockTransport(td_handler))
        self.assertEqual(td.get_quote("AAPL")["source"], "twelvedata")
        self.assertEqual(td.get_bars("AAPL", "10y", "1d")["source"], "twelvedata")
        self.assertTrue(all("td-secret-456" not in u for u in td_urls))
        self.assertEqual(td_headers[0]["authorization"], "apikey td-secret-456")

        # Redirects are blocked (never followed)
        redirect_provider = FinnhubProvider(
            fixture_value,
            transport=httpx.MockTransport(lambda _req: httpx.Response(302, headers={"Location": "https://evil.invalid/steal"})),
        )
        with self.assertRaisesRegex(MarketProviderError, "redirect blocked"):
            redirect_provider.get_quote("AAPL")

        # Non-allowlisted host blocked
        with self.assertRaisesRegex(MarketProviderError, "non-allowlisted"):
            finnhub._get_json("https://169.254.169.254/latest/meta-data/")

        # AlphaVantage errors and httpx logs never expose api_key
        av_fixture = "av-super-secret-789"
        av_provider = AlphaVantageProvider(
            av_fixture,
            transport=httpx.MockTransport(lambda _req: httpx.Response(403, json={"Information": "forbidden"})),
        )
        with self.assertLogs("httpx", level="INFO") as httpx_logs:
            with self.assertRaises(MarketProviderError) as exc_ctx:
                av_provider.get_quote("AAPL")
        self.assertNotIn(av_fixture, str(exc_ctx.exception))
        self.assertNotIn(av_fixture, "\n".join(httpx_logs.output))

    def test_market_and_quant_technical_use_fallback_provider_without_leaking_key(self) -> None:
        fixture_value = "fallback-finnhub-secret"
        provider = FinnhubProvider(
            fixture_value,
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    json=(
                        {"c": 205.5, "pc": 200.0, "d": 5.5, "dp": 2.75, "t": 1700000000}
                        if req.url.path == "/api/v1/quote"
                        else {
                            "s": "ok",
                            "t": [1756080000 + i * 86400 for i in range(5)],
                            "o": [200.0] * 5,
                            "h": [206.0] * 5,
                            "l": [199.0] * 5,
                            "c": [201.0, 202.0, 203.0, 204.0, 205.5],
                            "v": [1000] * 5,
                        }
                    ),
                )
            ),
        )
        with (
            patch.object(market, "_try_yahoo_quotes", return_value={}),
            patch.object(market, "_try_yfinance_quotes", return_value={}),
            patch.object(market, "_try_nasdaq_quotes", return_value={}),
            patch.object(market, "_try_yahoo_chart", return_value=None),
            patch.object(market, "_try_yfinance_chart", return_value=None),
            patch.object(market, "_try_nasdaq_chart", return_value=None),
            patch("app.services.market_cache.providers.get_fallback_market_provider", return_value=provider),
        ):
            quotes = market.get_quotes([{"ticker": "AAPL", "name": "Apple", "market": "US"}])
            tech = sources.collect_technical("AAPL", "2026-08-28")

        self.assertEqual(quotes[0]["source"], "finnhub")
        self.assertEqual(quotes[0]["price"], 205.5)
        self.assertEqual(tech["status"], "available")
        self.assertEqual(tech["sources"][0]["name"], "finnhub")
        self.assertNotIn(fixture_value, json.dumps(quotes))
        self.assertNotIn(fixture_value, json.dumps(tech))

    def test_cloud_fred_caches_normalized_public_data_only_and_never_leaks_key_or_errors(self) -> None:
        fred_fixture = "fred-user-secret-999"
        fetch_calls = 0

        def fred_fetch(url: str, *, params=None, timeout=10):
            nonlocal fetch_calls
            if url == sources.FRED_OBSERVATIONS_URL:
                fetch_calls += 1
                return {"observations": [{"date": "2026-08-01", "value": "4.33"}]}
            return {"news": []}

        with (
            patch.object(sources, "load_research_settings", return_value={"fredApiKey": fred_fixture}),
            patch.object(sources, "_fetch_json", side_effect=fred_fetch),
            patch.object(sources, "_fred_today", return_value="2026-08-28"),
        ):
            first = sources.collect_macro("2026-08-20", include_polymarket=False, historical=True)
            second = sources.collect_macro("2026-08-20", include_polymarket=False, historical=True)

        self.assertEqual(first["status"], "available")
        self.assertEqual(second["status"], "available")
        self.assertEqual(fetch_calls, len(sources.FRED_SERIES))
        key = fred_cache_key("FEDFUNDS", "2026-08-20", "2026-08-20")
        self.assertTrue(0 < self.redis.ttl(key) <= 21600)
        cached_raw = self.redis.get(key).decode("utf-8")
        self.assertNotIn(fred_fixture, cached_raw)
        self.assertNotIn("api_key", cached_raw)
        self.assertEqual(json.loads(cached_raw)["data"]["value"], "4.33")

        # Stale fallback when FRED API later fails with a credential in exception text, and error stays redacted
        for series_id in sources.FRED_SERIES:
            self.redis.delete(fred_cache_key(series_id, "2026-08-20", "2026-08-20"))

        def failing_fred(url: str, *, params=None, timeout=10):
            if url == sources.FRED_OBSERVATIONS_URL:
                raise RuntimeError(f"403 for url https://api.stlouisfed.org/fred/series/observations?api_key={fred_fixture}")
            return {"news": []}

        with (
            patch.object(sources, "load_research_settings", return_value={"fredApiKey": fred_fixture}),
            patch.object(sources, "_fetch_json", side_effect=failing_fred),
            patch.object(sources, "_fred_today", return_value="2026-08-28"),
        ):
            stale_macro = sources.collect_macro("2026-08-20", include_polymarket=False, historical=True)
        self.assertEqual(stale_macro["status"], "available")
        self.assertEqual(len(stale_macro["data"]["fred"]), len(sources.FRED_SERIES))
        self.assertNotIn(fred_fixture, json.dumps(stale_macro))

        # Historical without key and without cached vintage still refuses CSV and does not cache error
        self.redis.flushall()
        with (
            patch.object(sources, "load_research_settings", return_value={"fredApiKey": ""}),
            patch.object(sources, "_fetch_json", return_value={"news": []}),
            patch.object(sources, "_fetch_fred_csv_observation") as csv_mock,
        ):
            no_key = sources.collect_macro("2026-08-19", include_polymarket=False, historical=True)
        csv_mock.assert_not_called()
        self.assertEqual(no_key["status"], "unavailable")
        self.assertIsNone(self.redis.get(fred_cache_key("FEDFUNDS", "2026-08-19", "2026-08-19")))
        self.assertIsNone(self.redis.get(stale_redis_key(fred_cache_key("FEDFUNDS", "2026-08-19", "2026-08-19"))))
