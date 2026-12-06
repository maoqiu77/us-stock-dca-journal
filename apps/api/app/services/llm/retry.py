import asyncio
from contextlib import asynccontextmanager
from email.utils import parsedate_to_datetime
from math import isfinite
from threading import Lock
from time import time
from weakref import WeakValueDictionary

from .errors import LLMProviderError

BACKOFF_DELAYS = (2, 5, 12)
_guard = Lock()
_in_use = {}
_semaphores = WeakValueDictionary()


@asynccontextmanager
async def provider_slot(key, limit):
    semaphore_key = (id(asyncio.get_running_loop()), key, limit)
    with _guard:
        semaphore = _semaphores.get(semaphore_key)
        if semaphore is None:
            semaphore = asyncio.Semaphore(limit)
            _semaphores[semaphore_key] = semaphore
    async with semaphore, _process_slot(key, limit):
        yield


@asynccontextmanager
async def _process_slot(key, limit):
    # Existing synchronous endpoints and future async workers share the same process-wide limit.
    while True:
        with _guard:
            count = _in_use.get(key, 0)
            if count < limit:
                _in_use[key] = count + 1
                break
        await asyncio.sleep(0.025)
    try:
        yield
    finally:
        with _guard:
            if _in_use[key] == 1:
                del _in_use[key]
            else:
                _in_use[key] -= 1


def parse_retry_after(value):
    if not value:
        return None
    try:
        try:
            delay = float(value)
        except ValueError:
            delay = parsedate_to_datetime(value).timestamp() - time()
    except (ValueError, TypeError, OverflowError):
        return None
    return min(60, max(0, delay)) if isfinite(delay) else None


async def execute_with_retry(call, max_retries=3, sleep_fn=asyncio.sleep):
    for attempt in range(min(3, max(0, max_retries)) + 1):
        try:
            return await call()
        except LLMProviderError as error:
            if not error.retryable or attempt >= min(3, max_retries):
                raise
            await sleep_fn(error.retry_after if error.retry_after is not None else BACKOFF_DELAYS[attempt])
