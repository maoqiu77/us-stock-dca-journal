"""Cloud-only rolling-window quotas. Client IP comes from the ASGI peer."""
import logging
import math
import time
from uuid import uuid4

from fastapi import HTTPException, Request

from app.core import settings
from app.core.auth import get_active_user_id
from app.core.redis_client import get_sync_redis

log = logging.getLogger(__name__)
_overrides = {}
_SCRIPT = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ARGV[1] - ARGV[2])
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[3]) then
  local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
  return math.max(1, math.ceil((tonumber(oldest[2]) + ARGV[2] - ARGV[1]) / 1000))
end
redis.call('ZADD', KEYS[1], ARGV[1], ARGV[4])
redis.call('PEXPIRE', KEYS[1], ARGV[2])
return 0
"""


def set_rate_limit_overrides(overrides):
    global _overrides
    _overrides = overrides or {}


def _retry_after(redis, key, limit, window_ms):
    from redis.exceptions import ResponseError, WatchError
    now = time.time_ns() // 1_000_000
    member = uuid4().hex
    try:
        return redis.eval(_SCRIPT, 1, key, now, window_ms, limit, member)
    except ResponseError as error:
        if 'unknown command' not in str(error).lower():
            raise
    for _ in range(5):
        try:
            with redis.pipeline() as pipe:
                pipe.watch(key)
                recent = pipe.zrangebyscore(key, f'({now-window_ms}', '+inf', withscores=True)
                if len(recent) >= limit:
                    return max(1, math.ceil((recent[0][1] + window_ms - now) / 1000))
                pipe.multi()
                pipe.zremrangebyscore(key, '-inf', now - window_ms)
                pipe.zadd(key, {member: now})
                pipe.pexpire(key, window_ms)
                pipe.execute()
                return 0
        except WatchError:
            continue
    return 1


def rate_limit(bucket, *, limit, window_seconds, scope='user', only_when_query_true=None):
    def apply(request: Request):
        if not settings.is_cloud_mode():
            return
        if scope == 'ip':
            identity = 'ip:' + (request.client.host if request.client else 'unknown')
        else:
            identity = 'user:' + get_active_user_id()
        threshold, window = _overrides.get(bucket, (limit, window_seconds))
        try:
            redis = get_sync_redis()
            wait = _retry_after(redis, f'rl:{bucket}:{identity}', threshold, round(window * 1000)) if redis is not None else 0
        except Exception:
            log.warning('Cloud rate limiter unavailable; request allowed')
            return
        if wait:
            raise HTTPException(429, '请求过于频繁，请稍后再试。', headers={'Retry-After': str(wait)})
    def check(request: Request):
        if only_when_query_true and request.query_params.get(only_when_query_true, '').lower() not in {'1', 'true', 'yes', 'on', 't', 'y'}:
            return
        apply(request)

    return check


market_read = rate_limit('market_read', limit=120, window_seconds=60)
market_refresh = rate_limit('market_refresh', limit=30, window_seconds=60, only_when_query_true='refresh')
market_body_refresh = rate_limit('market_refresh', limit=30, window_seconds=60)
provider_test = rate_limit('provider_test', limit=10, window_seconds=60)
quant_submit = rate_limit('quant_submit', limit=10, window_seconds=300)
