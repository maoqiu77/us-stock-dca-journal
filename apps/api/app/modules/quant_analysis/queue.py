"""Cloud ARQ queue dispatch helpers for quantitative analysis runs."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import logging
import os

from app.core import redis_client

log = logging.getLogger(__name__)
QUANT_JOB_NAME = "run_quant_analysis_job"
DEFAULT_LEASE_SECONDS = 300
DEFAULT_JOB_TIMEOUT_SECONDS = 1800


class QueueUnavailableError(RuntimeError):
    """Raised when the cloud async task queue cannot accept a job."""


def get_quant_lease_seconds() -> int:
    raw = os.getenv("QUANT_LEASE_SECONDS", str(DEFAULT_LEASE_SECONDS)).strip()
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_LEASE_SECONDS
    return max(30, min(1800, value))


async def enqueue_quant_run_async(
    user_id: str,
    run_id: str,
    execution_generation: int,
) -> str:
    pool = await redis_client.get_arq_pool()
    if pool is None:
        raise QueueUnavailableError("云端异步队列暂不可用，请稍后重试。")
    job_id = f"quant:{run_id}:{int(execution_generation)}"
    try:
        job = await pool.enqueue_job(
            QUANT_JOB_NAME,
            user_id,
            run_id,
            int(execution_generation),
            _job_id=job_id,
        )
    except Exception as exc:
        raise QueueUnavailableError("云端异步队列暂不可用，请稍后重试。") from exc
    return job.job_id if job is not None else job_id


async def _enqueue_with_ephemeral_cleanup(
    user_id: str,
    run_id: str,
    execution_generation: int,
) -> str:
    try:
        return await enqueue_quant_run_async(user_id, run_id, execution_generation)
    finally:
        if redis_client._arq_override is None:
            await redis_client.close_async_redis_clients()


def enqueue_quant_run(
    user_id: str,
    run_id: str,
    execution_generation: int,
) -> str:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(
            _enqueue_with_ephemeral_cleanup(user_id, run_id, execution_generation)
        )
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(
            asyncio.run,
            _enqueue_with_ephemeral_cleanup(user_id, run_id, execution_generation),
        ).result()


def cancel_flag_key(run_id: str, execution_generation: int) -> str:
    return f"quant:cancel:{run_id}:{int(execution_generation)}"


def set_cancel_flag(
    run_id: str,
    execution_generation: int,
    *,
    ttl_seconds: int = DEFAULT_JOB_TIMEOUT_SECONDS,
) -> None:
    try:
        client = redis_client.get_sync_redis()
        if client is not None:
            client.setex(cancel_flag_key(run_id, execution_generation), max(60, int(ttl_seconds)), "1")
    except Exception:
        log.warning("Failed to mirror quant cancel flag for run %s", run_id)


def has_cancel_flag(run_id: str, execution_generation: int) -> bool:
    try:
        client = redis_client.get_sync_redis()
        if client is None:
            return False
        return bool(client.exists(cancel_flag_key(run_id, execution_generation)))
    except Exception:
        return False


def clear_cancel_flag(run_id: str, execution_generation: int) -> None:
    try:
        client = redis_client.get_sync_redis()
        if client is not None:
            client.delete(cancel_flag_key(run_id, execution_generation))
    except Exception:
        pass
