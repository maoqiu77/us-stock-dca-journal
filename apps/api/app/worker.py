"""Cloud ARQ worker entrypoint for async quantitative analysis jobs."""
from __future__ import annotations

import logging
from typing import Any

from anyio.to_thread import run_sync
from arq import cron
from arq.connections import RedisSettings

from app.core import settings
from app.core.auth import CurrentUser, use_user
from app.core.database import init_db
from app.core.db.engine import dispose_engines
from app.core.redis_client import close_redis_clients
from app.modules.quant_analysis.execution import execute_analysis_run
from app.modules.quant_analysis.queue import (
    DEFAULT_JOB_TIMEOUT_SECONDS,
    clear_cancel_flag,
    get_quant_lease_seconds,
)
from app.modules.quant_analysis.store import (
    LeaseRevokedError,
    RunCanceledError,
    claim_analysis_run,
    expire_stale_quant_runs,
    fenced_update_analysis_run,
    finish_canceled_analysis_run,
)
from app.services.security.crypto import validate_encryption_config
from app.services.security.log_filter import install_log_redaction_filter

log = logging.getLogger(__name__)


def _worker_redis_settings() -> RedisSettings:
    dsn = settings.get_redis_url()
    return RedisSettings.from_dsn(dsn) if dsn else RedisSettings()


async def on_startup(ctx: dict[str, Any]) -> None:
    if not settings.is_cloud_mode():
        return
    install_log_redaction_filter()
    validate_encryption_config()
    init_db()
    if ctx.get("run_startup_cleanup", True):
        await run_sync(expire_stale_quant_runs)


async def on_shutdown(ctx: dict[str, Any]) -> None:
    await close_redis_clients()
    if ctx.get("dispose_engines_on_shutdown", True):
        dispose_engines()


async def run_quant_analysis_job(
    ctx: dict[str, Any],
    user_id: str,
    run_id: str,
    execution_generation: int,
) -> dict[str, Any]:
    if not settings.is_cloud_mode():
        return {"run_id": run_id, "status": "skipped", "reason": "local_mode"}

    lease_seconds = int(ctx.get("lease_seconds") or get_quant_lease_seconds())
    generation = int(execution_generation)

    def _execute_sync() -> dict[str, Any]:
        with use_user(CurrentUser(user_id, "")):
            claimed = claim_analysis_run(
                user_id,
                run_id,
                expected_generation=generation,
                lease_seconds=lease_seconds,
            )
            if claimed is None:
                return {"run_id": run_id, "status": "ignored", "reason": "claim_rejected"}
            _, lease_token = claimed
            try:
                result = execute_analysis_run(
                    run_id,
                    execution_generation=generation,
                    lease_token=lease_token,
                    lease_seconds=lease_seconds,
                )
                return {"run_id": run_id, "status": result.get("status", "unknown")}
            except RunCanceledError:
                try:
                    canceled = finish_canceled_analysis_run(
                        run_id,
                        execution_generation=generation,
                        lease_token=lease_token,
                    )
                    return {"run_id": run_id, "status": canceled.get("status", "canceled")}
                except LeaseRevokedError:
                    return {"run_id": run_id, "status": "lease_revoked"}
            except LeaseRevokedError:
                return {"run_id": run_id, "status": "lease_revoked"}
            except Exception as exc:
                log.warning("Quant worker failed for run %s (%s)", run_id, type(exc).__name__)
                try:
                    fenced_update_analysis_run(
                        run_id,
                        execution_generation=generation,
                        lease_token=lease_token,
                        clear_lease=True,
                        status="interrupted",
                        error_code="worker_error",
                        error_message="后台任务执行异常，请重试或继续分析。",
                    )
                except (LeaseRevokedError, RunCanceledError, KeyError):
                    pass
                return {"run_id": run_id, "status": "interrupted", "error": "worker_error"}
            finally:
                clear_cancel_flag(run_id, generation)

    return await run_sync(_execute_sync)


async def expire_stale_quant_runs_cron(_ctx: dict[str, Any]) -> dict[str, int]:
    if not settings.is_cloud_mode():
        return {"interrupted": 0, "canceled": 0}
    return await run_sync(expire_stale_quant_runs)


class WorkerSettings:
    functions = [run_quant_analysis_job]
    cron_jobs = [cron(expire_stale_quant_runs_cron, second=0, run_at_startup=True)]
    redis_settings = _worker_redis_settings()
    max_jobs = settings.get_worker_max_jobs()
    job_timeout = DEFAULT_JOB_TIMEOUT_SECONDS
    health_check_interval = 30
    max_tries = 1
    on_startup = on_startup
    on_shutdown = on_shutdown
