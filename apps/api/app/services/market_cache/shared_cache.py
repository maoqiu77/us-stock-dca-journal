"""Cloud-only shared market cache (Redis L1 + stale Redis + Postgres L2 + singleflight locks)."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
import json
import logging
import threading
import time as time_module
from typing import Any, Callable, Iterable
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.core import settings
from app.core.db.engine import get_engine
from app.core.db.models import MarketDataCache
from app.core.redis_client import get_sync_redis
from app.modules.quant_analysis.calendar import is_us_trading_day

logger = logging.getLogger(__name__)

NYSE_TIMEZONE = ZoneInfo("America/New_York")
NYSE_OPEN_TIME = time(hour=9, minute=30)
NYSE_CLOSE_TIME = time(hour=16, minute=0)

NYSE_OPEN_QUOTE_TTL_SECONDS = 90
NYSE_CLOSED_QUOTE_TTL_SECONDS = 1800
INTRADAY_BARS_TTL_SECONDS = 900
DAILY_BARS_TTL_SECONDS = 3600
FRED_TTL_SECONDS = 21600

DEFAULT_RETAIN_SECONDS = 7 * 24 * 60 * 60
FRED_RETAIN_SECONDS = 30 * 24 * 60 * 60

LOCK_TTL_SECONDS = 35
FOLLOWER_WAIT_SECONDS = 8.0
LOCK_RENEW_INTERVAL_SECONDS = 12.0

_INTRADAY_INTERVALS = frozenset({"1m", "5m", "15m", "30m", "60m"})
_FORBIDDEN_KEY_NAMES = frozenset({
    "apikey",
    "api_key",
    "fredapikey",
    "token",
    "secret",
    "password",
    "authorization",
    "x-api-key",
    "x-finnhub-token",
    "x-goog-api-key",
})

_COMPARE_DELETE_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""

_COMPARE_EXPIRE_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
end
return 0
"""

_LOCAL_LOCKS_GUARD = threading.Lock()
_LOCAL_LOCKS: dict[str, threading.Lock] = defaultdict(threading.Lock)


@dataclass(frozen=True)
class CacheResult:
    data: Any | None
    is_stale: bool = False
    updated_at: str | None = None
    cache_state: str = "miss"


def _local_lock(key: str) -> threading.Lock:
    with _LOCAL_LOCKS_GUARD:
        return _LOCAL_LOCKS[key]


def _utc_now(now: Callable[[], datetime] | datetime | None = None) -> datetime:
    current = now() if callable(now) else (now or datetime.now(timezone.utc))
    if current.tzinfo is None:
        return current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc)


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def quote_cache_key(symbol: str) -> str:
    return f"mkt:quote:{symbol.strip().upper()}"


def bars_cache_key(symbol: str, interval: str, range_: str) -> str:
    return f"mkt:bars:{symbol.strip().upper()}:{interval.strip()}:{range_.strip()}"


def fred_cache_key(series_id: str, effective_date: str, vintage: str) -> str:
    return f"mkt:fred:{series_id.strip().upper()}:{effective_date.strip()}:{vintage.strip()}"


def stale_redis_key(cache_key: str) -> str:
    return f"mkt:stale:{cache_key}"


def lock_redis_key(cache_key: str) -> str:
    return f"mkt:lock:{cache_key}"


def is_nyse_open(now: datetime | None = None) -> bool:
    et_now = _utc_now(now).astimezone(NYSE_TIMEZONE)
    if not is_us_trading_day(et_now.date()):
        return False
    local_time = et_now.time().replace(tzinfo=None)
    return NYSE_OPEN_TIME <= local_time < NYSE_CLOSE_TIME


def quote_ttl_seconds(now: datetime | None = None) -> int:
    return NYSE_OPEN_QUOTE_TTL_SECONDS if is_nyse_open(now) else NYSE_CLOSED_QUOTE_TTL_SECONDS


def bars_ttl_seconds(interval: str) -> int:
    return INTRADAY_BARS_TTL_SECONDS if interval in _INTRADAY_INTERVALS else DAILY_BARS_TTL_SECONDS


def _decode_redis_value(raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="ignore")
    return str(raw)


def _contains_forbidden_keys(value: Any) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).strip().lower() in _FORBIDDEN_KEY_NAMES:
                return True
            if _contains_forbidden_keys(item):
                return True
    elif isinstance(value, (list, tuple)):
        return any(_contains_forbidden_keys(item) for item in value)
    return False


def _is_cacheable_payload(data: Any, extra_secrets: Iterable[str] = ()) -> bool:
    if data in (None, {}, []):
        return False
    if isinstance(data, dict):
        source = str(data.get("source") or "").strip().lower()
        status = str(data.get("status") or "").strip().lower()
        if source in {"unavailable", "sample"} or status in {"unavailable", "sample", "missing", "error"}:
            return False
        if data.get("error") and not data.get("bars") and data.get("price") is None and "value" not in data:
            return False
    if _contains_forbidden_keys(data):
        return False

    try:
        encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return False

    secrets = [
        *(s for s in extra_secrets if s),
        settings.get_fallback_market_data_api_key(),
        settings.get_default_fred_api_key(),
    ]
    for secret in secrets:
        if secret and secret in encoded:
            logger.warning("Refused to cache payload containing credential material")
            return False
    return True


def _is_lua_unsupported(error: Exception) -> bool:
    message = str(error).lower()
    return "unknown command" in message or "eval" in message and "not" in message


def acquire_lock(redis: Any, lock_key: str, token: str, ttl_seconds: int = LOCK_TTL_SECONDS) -> bool:
    return bool(redis.set(lock_key, token, nx=True, ex=max(1, int(ttl_seconds))))


def release_lock(redis: Any, lock_key: str, token: str) -> bool:
    from redis.exceptions import RedisError, ResponseError, WatchError

    try:
        return bool(redis.eval(_COMPARE_DELETE_LUA, 1, lock_key, token))
    except ResponseError as error:
        if not _is_lua_unsupported(error):
            raise
    except RedisError:
        return False

    for _ in range(5):
        try:
            with redis.pipeline() as pipe:
                pipe.watch(lock_key)
                current = _decode_redis_value(pipe.get(lock_key))
                if current != token:
                    pipe.unwatch()
                    return False
                pipe.multi()
                pipe.delete(lock_key)
                pipe.execute()
                return True
        except WatchError:
            continue
        except RedisError:
            return False
    return False


def renew_lock(redis: Any, lock_key: str, token: str, ttl_seconds: int = LOCK_TTL_SECONDS) -> bool:
    from redis.exceptions import RedisError, ResponseError, WatchError

    ttl = max(1, int(ttl_seconds))
    try:
        return bool(redis.eval(_COMPARE_EXPIRE_LUA, 1, lock_key, token, ttl))
    except ResponseError as error:
        if not _is_lua_unsupported(error):
            raise
    except RedisError:
        return False

    for _ in range(5):
        try:
            with redis.pipeline() as pipe:
                pipe.watch(lock_key)
                current = _decode_redis_value(pipe.get(lock_key))
                if current != token:
                    pipe.unwatch()
                    return False
                pipe.multi()
                pipe.expire(lock_key, ttl)
                pipe.execute()
                return True
        except WatchError:
            continue
        except RedisError:
            return False
    return False


class LockRenewer:
    """Periodic background TTL renewal for long-running upstream fetches."""

    def __init__(
        self,
        redis: Any,
        lock_key: str,
        token: str,
        *,
        ttl_seconds: int = LOCK_TTL_SECONDS,
        renew_interval: float = LOCK_RENEW_INTERVAL_SECONDS,
    ) -> None:
        self._redis = redis
        self._lock_key = lock_key
        self._token = token
        self._ttl_seconds = ttl_seconds
        self._renew_interval = renew_interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> "LockRenewer":
        if self._redis is not None and self._renew_interval > 0:
            self._thread = threading.Thread(
                target=self._run,
                name=f"mkt-lock-renew-{self._token[:8]}",
                daemon=True,
            )
            self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop.wait(self._renew_interval):
            try:
                if not renew_lock(self._redis, self._lock_key, self._token, self._ttl_seconds):
                    break
            except Exception:
                break

    def __exit__(self, *_args: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)


def _serialize_envelope(
    data: Any,
    *,
    now: datetime,
    ttl_seconds: int,
    retain_seconds: int,
) -> tuple[str, str, str]:
    updated_at = now.isoformat()
    expires_at = (now + timedelta(seconds=max(1, int(ttl_seconds)))).isoformat()
    retain_until = (now + timedelta(seconds=max(ttl_seconds, int(retain_seconds)))).isoformat()
    envelope = json.dumps(
        {
            "data": data,
            "updated_at": updated_at,
            "expires_at": expires_at,
            "retain_until": retain_until,
        },
        ensure_ascii=False,
    )
    return envelope, updated_at, retain_until


def _parse_envelope(raw: str | bytes | None) -> dict[str, Any] | None:
    text = _decode_redis_value(raw)
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict) or "data" not in parsed:
        return None
    return parsed


def _read_pg_row(cache_key: str) -> dict[str, Any] | None:
    try:
        table = MarketDataCache.__table__
        with get_engine().connect() as db:
            row = db.execute(select(table).where(table.c.cache_key == cache_key)).one_or_none()
        if row is None:
            return None
        parsed = _parse_envelope(row.payload_json)
        if parsed is None:
            return None
        parsed.setdefault("updated_at", row.updated_at)
        parsed.setdefault("retain_until", row.retain_until)
        return parsed
    except Exception:
        logger.warning("Postgres MarketDataCache read failed for key=%s", cache_key)
        return None


def _write_pg_row(cache_key: str, envelope: str, updated_at: str, retain_until: str) -> None:
    try:
        table = MarketDataCache.__table__
        fields = {
            "payload_json": envelope,
            "updated_at": updated_at,
            "retain_until": retain_until,
        }
        with get_engine().begin() as db:
            builder = pg_insert(table) if db.dialect.name == "postgresql" else sqlite_insert(table)
            query = builder.values(cache_key=cache_key, **fields)
            db.execute(query.on_conflict_do_update(index_elements=[table.c.cache_key], set_=fields))
    except Exception:
        logger.warning("Postgres MarketDataCache write failed for key=%s", cache_key)


def _get_redis_safe() -> Any | None:
    if not settings.is_cloud_mode():
        return None
    try:
        return get_sync_redis()
    except Exception:
        logger.warning("Redis client unavailable")
        return None


def read_fresh_shared(
    cache_key: str,
    *,
    now: Callable[[], datetime] | datetime | None = None,
    min_updated_at: datetime | None = None,
) -> CacheResult | None:
    if not settings.is_cloud_mode():
        return None
    current = _utc_now(now)
    redis = _get_redis_safe()
    if redis is not None:
        try:
            envelope = _parse_envelope(redis.get(cache_key))
            if envelope is not None:
                expires_at = _parse_iso(envelope.get("expires_at"))
                updated_at_dt = _parse_iso(envelope.get("updated_at"))
                if (expires_at is None or expires_at > current) and (
                    min_updated_at is None or (updated_at_dt is not None and updated_at_dt >= min_updated_at)
                ):
                    return CacheResult(
                        data=envelope["data"],
                        is_stale=False,
                        updated_at=envelope.get("updated_at"),
                        cache_state="fresh_hit",
                    )
        except Exception:
            logger.warning("Redis fresh cache read failed for key=%s", cache_key)
    else:
        envelope = _read_pg_row(cache_key)
        if envelope is not None:
            expires_at = _parse_iso(envelope.get("expires_at"))
            updated_at_dt = _parse_iso(envelope.get("updated_at"))
            if expires_at is not None and expires_at > current and (
                min_updated_at is None or (updated_at_dt is not None and updated_at_dt >= min_updated_at)
            ):
                return CacheResult(
                    data=envelope["data"],
                    is_stale=False,
                    updated_at=envelope.get("updated_at"),
                    cache_state="fresh_hit",
                )
    return None


def read_stale_shared(
    cache_key: str,
    *,
    now: Callable[[], datetime] | datetime | None = None,
) -> CacheResult | None:
    if not settings.is_cloud_mode():
        return None
    current = _utc_now(now)
    redis = _get_redis_safe()
    candidates: list[dict[str, Any]] = []
    if redis is not None:
        for redis_key in (stale_redis_key(cache_key), cache_key):
            try:
                envelope = _parse_envelope(redis.get(redis_key))
                if envelope is not None:
                    candidates.append(envelope)
            except Exception:
                logger.warning("Redis stale cache read failed for key=%s", redis_key)

    pg_envelope = _read_pg_row(cache_key)
    if pg_envelope is not None:
        candidates.append(pg_envelope)

    best: dict[str, Any] | None = None
    best_updated: datetime | None = None
    for candidate in candidates:
        retain_until = _parse_iso(candidate.get("retain_until"))
        if retain_until is not None and retain_until <= current:
            continue
        if not _is_cacheable_payload(candidate.get("data")):
            continue
        updated_dt = _parse_iso(candidate.get("updated_at")) or datetime.min.replace(tzinfo=timezone.utc)
        if best is None or updated_dt > best_updated:
            best = candidate
            best_updated = updated_dt

    if best is None:
        return None
    return CacheResult(
        data=best["data"],
        is_stale=True,
        updated_at=best.get("updated_at"),
        cache_state="stale_hit",
    )


def write_shared_cache(
    cache_key: str,
    data: Any,
    *,
    ttl_seconds: int,
    retain_seconds: int = DEFAULT_RETAIN_SECONDS,
    now: Callable[[], datetime] | datetime | None = None,
    extra_secrets: Iterable[str] = (),
) -> str | None:
    if not settings.is_cloud_mode():
        return None
    if not _is_cacheable_payload(data, extra_secrets=extra_secrets):
        return None

    current = _utc_now(now)
    effective_ttl = max(1, int(ttl_seconds))
    effective_retain = max(effective_ttl, int(retain_seconds))
    envelope, updated_at, retain_until = _serialize_envelope(
        data,
        now=current,
        ttl_seconds=effective_ttl,
        retain_seconds=effective_retain,
    )

    redis = _get_redis_safe()
    if redis is not None:
        try:
            pipe = redis.pipeline()
            pipe.set(cache_key, envelope, ex=effective_ttl)
            pipe.set(stale_redis_key(cache_key), envelope, ex=effective_retain)
            pipe.execute()
        except Exception:
            logger.warning("Redis cache write failed for key=%s", cache_key)

    _write_pg_row(cache_key, envelope, updated_at, retain_until)
    return updated_at


def get_or_fetch_shared(
    cache_key: str,
    *,
    ttl_seconds: int,
    loader: Callable[[], Any],
    retain_seconds: int = DEFAULT_RETAIN_SECONDS,
    force_refresh: bool = False,
    now: Callable[[], datetime] | datetime | None = None,
    lock_ttl_seconds: int = LOCK_TTL_SECONDS,
    follower_timeout_seconds: float = FOLLOWER_WAIT_SECONDS,
    renew_interval_seconds: float = LOCK_RENEW_INTERVAL_SECONDS,
    extra_secrets: Iterable[str] = (),
) -> CacheResult:
    if not settings.is_cloud_mode():
        value = loader()
        return CacheResult(data=value, is_stale=False, updated_at=None, cache_state="local")

    if not force_refresh:
        fresh = read_fresh_shared(cache_key, now=now)
        if fresh is not None:
            return fresh

    redis = _get_redis_safe()
    if redis is None:
        with _local_lock(cache_key):
            if not force_refresh:
                fresh = read_fresh_shared(cache_key, now=now)
                if fresh is not None:
                    return fresh
            return _run_loader_with_stale_fallback(
                cache_key,
                ttl_seconds=ttl_seconds,
                retain_seconds=retain_seconds,
                loader=loader,
                now=now,
                extra_secrets=extra_secrets,
            )

    lock_key = lock_redis_key(cache_key)
    token = uuid4().hex
    wait_started = _utc_now(now)
    acquired = False
    try:
        acquired = acquire_lock(redis, lock_key, token, ttl_seconds=lock_ttl_seconds)
    except Exception:
        acquired = False

    if not acquired:
        deadline = time_module.monotonic() + max(0.0, float(follower_timeout_seconds))
        sleep_step = 0.05
        while True:
            remaining = deadline - time_module.monotonic()
            if remaining <= 0:
                break
            time_module.sleep(min(sleep_step, remaining))
            sleep_step = min(0.2, sleep_step * 1.5)

            fresh = read_fresh_shared(
                cache_key,
                now=now,
                min_updated_at=wait_started if force_refresh else None,
            )
            if fresh is not None:
                return fresh

            try:
                if acquire_lock(redis, lock_key, token, ttl_seconds=lock_ttl_seconds):
                    acquired = True
                    break
            except Exception:
                break

        if not acquired:
            fresh = read_fresh_shared(
                cache_key,
                now=now,
                min_updated_at=wait_started if force_refresh else None,
            )
            if fresh is not None:
                return fresh
            stale = read_stale_shared(cache_key, now=now)
            return stale if stale is not None else CacheResult(data=None, cache_state="miss")

    try:
        with LockRenewer(
            redis,
            lock_key,
            token,
            ttl_seconds=lock_ttl_seconds,
            renew_interval=renew_interval_seconds,
        ):
            if not force_refresh:
                fresh = read_fresh_shared(cache_key, now=now)
                if fresh is not None:
                    return fresh
            return _run_loader_with_stale_fallback(
                cache_key,
                ttl_seconds=ttl_seconds,
                retain_seconds=retain_seconds,
                loader=loader,
                now=now,
                extra_secrets=extra_secrets,
            )
    finally:
        release_lock(redis, lock_key, token)


def _run_loader_with_stale_fallback(
    cache_key: str,
    *,
    ttl_seconds: int,
    retain_seconds: int,
    loader: Callable[[], Any],
    now: Callable[[], datetime] | datetime | None,
    extra_secrets: Iterable[str],
) -> CacheResult:
    try:
        value = loader()
    except Exception as exc:
        sanitized = _sanitize_exception(exc, extra_secrets)
        logger.warning("Upstream loader failed for key=%s: %s", cache_key, sanitized)
        value = None

    if _is_cacheable_payload(value, extra_secrets=extra_secrets):
        updated_at = write_shared_cache(
            cache_key,
            value,
            ttl_seconds=ttl_seconds,
            retain_seconds=retain_seconds,
            now=now,
            extra_secrets=extra_secrets,
        )
        return CacheResult(
            data=value,
            is_stale=False,
            updated_at=updated_at or _utc_now(now).isoformat(),
            cache_state="miss_populated",
        )

    stale = read_stale_shared(cache_key, now=now)
    if stale is not None:
        return stale
    return CacheResult(data=None, is_stale=False, updated_at=None, cache_state="miss")


def _sanitize_exception(exc: Exception, extra_secrets: Iterable[str]) -> str:
    from app.services.security.log_filter import redact_sensitive_text

    secrets = [
        *(s for s in extra_secrets if s),
        settings.get_fallback_market_data_api_key(),
        settings.get_default_fred_api_key(),
    ]
    text = f"{exc.__class__.__name__}: {exc}"
    return redact_sensitive_text(text, extra_secrets=secrets)
