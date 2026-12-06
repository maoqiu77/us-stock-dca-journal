from __future__ import annotations

from datetime import datetime, timedelta, timezone
from threading import Lock
from collections import defaultdict
from contextlib import nullcontext
import time as time_module
from uuid import uuid4

from app.core import settings
from .models import ObservationStatus


TTL_SECONDS = {
    "quote": 30,
    "bars": 60,
    "catalog": 24 * 60 * 60,
    "nav": 15 * 60,
    "purchase_limit": 15 * 60,
    "holdings": 6 * 60 * 60,
    "shares": 6 * 60 * 60,
    "trading_dates": 6 * 60 * 60,
    "metrics": 30,
    "allocation": 6 * 60 * 60,
}
RETAIN_SECONDS = {
    "quote": 7 * 24 * 60 * 60,
    "bars": 7 * 24 * 60 * 60,
    "nav": 7 * 24 * 60 * 60,
    "purchase_limit": 7 * 24 * 60 * 60,
    "holdings": 30 * 24 * 60 * 60,
    "shares": 30 * 24 * 60 * 60,
    "trading_dates": 30 * 24 * 60 * 60,
    "metrics": 7 * 24 * 60 * 60,
    "allocation": 30 * 24 * 60 * 60,
}


def cache_window(kind: str, now: datetime | None = None) -> tuple[str, str]:
    current = now or datetime.now(timezone.utc)
    return (current + timedelta(seconds=TTL_SECONDS[kind])).isoformat(), (current + timedelta(seconds=RETAIN_SECONDS.get(kind, TTL_SECONDS[kind]))).isoformat()


def cache_key(provider: str, identity: str, data_kind: str, period: str = "", range_: str = "", adjustment: str = "raw", schema_version: int = 1) -> str:
    return ":".join((provider, identity, data_kind, period, range_, adjustment, str(schema_version)))


class FieldCache:
    """Field-scoped real observations only; failures never replace retained facts."""
    def __init__(self, store, now):
        self.store, self.now = store, now
        self.locks = defaultdict(Lock)
        self.attempted = {}

    def _read_entry(self, key, model, now):
        raw = self.store.read_cache(key)
        cached = None
        if raw and datetime.fromisoformat(raw['retain_until']) > now:
            try:
                cached = model.model_validate({k: v for k, v in raw.items() if k not in ('expires_at', 'retain_until')})
                if cached.meta.status in (ObservationStatus.SAMPLE, ObservationStatus.MISSING):
                    cached = None
            except ValueError:
                pass
        fresh = cached is not None and datetime.fromisoformat(raw['expires_at']) > now
        return cached, fresh

    def _is_cooling(self, key, now, redis=None):
        if now.timestamp() - self.attempted.get(key, float('-inf')) < 10:
            return True
        if redis is not None:
            try:
                raw = redis.get(f'mkt:cooldown:board:{key}')
                if raw is not None:
                    text = raw.decode('utf-8', errors='ignore') if isinstance(raw, bytes) else str(raw)
                    return now.timestamp() - float(text) < 10
            except Exception:
                pass
        return False

    def _mark_attempted(self, key, now, redis=None):
        self.attempted[key] = now.timestamp()
        if redis is not None:
            try:
                redis.set(f'mkt:cooldown:board:{key}', str(now.timestamp()), ex=10)
            except Exception:
                pass

    @staticmethod
    def _stale(cached):
        if cached is not None:
            cached.meta.status = ObservationStatus.STALE
            cached.meta.cache_state = 'stale_hit'
            cached.meta.reason = '上游不可用或刷新冷却；保留原观察时间'
        return cached

    def get(self, provider, identity, kind, model, loader, *, refresh=False, period='', range_='', adjustment='raw', cached_only=False):
        key = cache_key(provider, identity, kind, period, range_, adjustment)
        if not settings.is_cloud_mode():
            with (nullcontext() if cached_only else self.locks[key]):
                now = self.now()
                cached, fresh = self._read_entry(key, model, now)
                cooling = now.timestamp() - self.attempted.get(key, float('-inf')) < 10
                force = refresh and kind in ('quote', 'bars', 'metrics')
                if fresh and (not force or cooling or cached_only):
                    cached.meta.cache_state = 'fresh_hit'
                    return cached
                if not cached_only:
                    return self._run_attempt(key, kind, loader, now, cached, cooling)
                return self._stale(cached)

        return self._get_cloud(key, kind, model, loader, refresh=refresh, cached_only=cached_only)

    def _get_cloud(self, key, kind, model, loader, *, refresh=False, cached_only=False):
        from app.core.redis_client import get_sync_redis
        from app.services.market_cache.shared_cache import (
            FOLLOWER_WAIT_SECONDS,
            LOCK_RENEW_INTERVAL_SECONDS,
            LOCK_TTL_SECONDS,
            LockRenewer,
            acquire_lock,
            release_lock,
        )

        now = self.now()
        force = refresh and kind in ('quote', 'bars', 'metrics')
        if cached_only:
            cached, fresh = self._read_entry(key, model, now)
            if fresh:
                cached.meta.cache_state = 'fresh_hit'
                return cached
            return self._stale(cached)

        redis = None
        try:
            redis = get_sync_redis()
        except Exception:
            redis = None

        cached, fresh = self._read_entry(key, model, now)
        cooling = self._is_cooling(key, now, redis)
        if fresh and (not force or cooling):
            cached.meta.cache_state = 'fresh_hit'
            return cached

        if redis is None:
            with self.locks[key]:
                now = self.now()
                cached, fresh = self._read_entry(key, model, now)
                cooling = self._is_cooling(key, now)
                if fresh and (not force or cooling):
                    cached.meta.cache_state = 'fresh_hit'
                    return cached
                return self._run_attempt(key, kind, loader, now, cached, cooling)

        lock_key = f'mkt:lock:board:{key}'
        token = uuid4().hex
        acquired = False
        try:
            acquired = acquire_lock(redis, lock_key, token, ttl_seconds=LOCK_TTL_SECONDS)
        except Exception:
            acquired = False

        if not acquired:
            deadline = time_module.monotonic() + FOLLOWER_WAIT_SECONDS
            sleep_step = 0.05
            while True:
                remaining = deadline - time_module.monotonic()
                if remaining <= 0:
                    break
                time_module.sleep(min(sleep_step, remaining))
                sleep_step = min(0.2, sleep_step * 1.5)
                now = self.now()
                cached, fresh = self._read_entry(key, model, now)
                cooling = self._is_cooling(key, now, redis)
                if fresh and (not force or cooling):
                    cached.meta.cache_state = 'fresh_hit'
                    return cached
                try:
                    if acquire_lock(redis, lock_key, token, ttl_seconds=LOCK_TTL_SECONDS):
                        acquired = True
                        break
                except Exception:
                    break

            if not acquired:
                now = self.now()
                cached, fresh = self._read_entry(key, model, now)
                if fresh and (not force or self._is_cooling(key, now, redis)):
                    cached.meta.cache_state = 'fresh_hit'
                    return cached
                return self._stale(cached)

        try:
            with LockRenewer(
                redis,
                lock_key,
                token,
                ttl_seconds=LOCK_TTL_SECONDS,
                renew_interval=LOCK_RENEW_INTERVAL_SECONDS,
            ):
                now = self.now()
                cached, fresh = self._read_entry(key, model, now)
                cooling = self._is_cooling(key, now, redis)
                if fresh and (not force or cooling):
                    cached.meta.cache_state = 'fresh_hit'
                    return cached
                return self._run_attempt(key, kind, loader, now, cached, cooling, redis)
        finally:
            release_lock(redis, lock_key, token)

    def _run_attempt(self, key, kind, loader, now, cached, cooling, redis=None):
        if not cooling:
            self._mark_attempted(key, now, redis)
            try:
                value = loader()
                if value is not None and value.meta.status in (ObservationStatus.AVAILABLE, ObservationStatus.PARTIAL, ObservationStatus.STALE):
                    # An unknown supplemental field is not a replacement for real evidence.
                    usable = not (kind == 'purchase_limit' and value.state == 'unknown')
                    if usable:
                        expires, retain = cache_window(kind, now)
                        self.store.write_cache(key, value.model_dump(mode='json'), expires, retain)
                        return value
            except Exception:
                pass
        return self._stale(cached)
