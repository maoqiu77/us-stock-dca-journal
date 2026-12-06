"""Cloud-only Redis connections, with explicit process-local test injection."""
import asyncio
from functools import lru_cache
from weakref import WeakKeyDictionary

from app.core import settings

_sync_override = None
_async_override = None
_arq_override = None
_async_clients = WeakKeyDictionary()
_arq_clients = WeakKeyDictionary()


def set_sync_redis(client):
    global _sync_override
    _sync_override = client


def set_async_redis(client):
    global _async_override
    _async_override = client


def set_arq_pool(client):
    global _arq_override
    _arq_override = client


def _url():
    return settings.get_redis_url() if settings.is_cloud_mode() else ''


@lru_cache(maxsize=1)
def _sync_client(url):
    from redis import Redis
    return Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2)


def get_sync_redis():
    if not settings.is_cloud_mode():
        return None
    if _sync_override is not None:
        return _sync_override
    if url := _url():
        return _sync_client(url)
    return None


def get_async_redis():
    if not settings.is_cloud_mode():
        return None
    if _async_override is not None:
        return _async_override
    if url := _url():
        from redis.asyncio import Redis
        by_url = _async_clients.setdefault(asyncio.get_running_loop(), {})
        if url not in by_url:
            by_url[url] = Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2)
        return by_url[url]
    return None


async def get_arq_pool():
    if not settings.is_cloud_mode():
        return None
    if _arq_override is not None:
        return _arq_override
    if url := _url():
        from arq.connections import ArqRedis
        by_url = _arq_clients.setdefault(asyncio.get_running_loop(), {})
        if url not in by_url:
            by_url[url] = ArqRedis.from_url(url, socket_timeout=3, socket_connect_timeout=3)
        return by_url[url]
    return None


async def close_async_redis_clients():
    loop = asyncio.get_running_loop()
    for clients in (_async_clients, _arq_clients):
        for client in clients.pop(loop, {}).values():
            await client.aclose()


async def close_redis_clients():
    await close_async_redis_clients()
    if (url := _url()) and _sync_client.cache_info().currsize:
        _sync_client(url).close()
        _sync_client.cache_clear()
