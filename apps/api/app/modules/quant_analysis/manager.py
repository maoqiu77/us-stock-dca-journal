from __future__ import annotations

import queue
import threading
from typing import Any

import requests
from fastapi import HTTPException

from app.api_models import QuantAnalysisRunRequest
from app.core import database, settings as app_settings
from app.core.auth import CurrentUser, get_active_user, get_active_user_id, use_user
from app.modules.ai_settings import load_ai_settings
from app.modules.privacy_policy import ensure_ai_inference_allowed
from app.modules.quant_analysis.calendar import normalize_us_trading_date
from app.modules.quant_analysis.engine import build_input_signature, build_stage_plan
from app.modules.quant_analysis.execution import execute_analysis_run
from app.modules.quant_analysis.queue import (
    QueueUnavailableError,
    clear_cancel_flag,
    enqueue_quant_run,
    set_cancel_flag,
)
from app.modules.quant_analysis.reflection import generate_reflection
from app.modules.quant_analysis.sources import InstrumentResolutionError, resolve_instrument
from app.modules.quant_analysis.store import (
    ActiveRunLimitExceeded,
    RunAlreadyTerminalError,
    RunNotResumableError,
    cancel_analysis_run_with_generation,
    create_analysis_run,
    delete_analysis_run,
    find_reusable_analysis_run,
    get_analysis_run,
    list_analysis_runs,
    mark_active_runs_interrupted,
    resume_analysis_run,
    revert_failed_enqueue,
    update_analysis_run,
)


class QuantAnalysisManager:
    def __init__(self) -> None:
        self._queue: queue.Queue[tuple[CurrentUser, str] | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._delete_lock = threading.Lock()
        self._deleted_runs: set[tuple[str, str]] = set()

    def start(self) -> None:
        if database.use_cloud_db():
            return
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            mark_active_runs_interrupted()
            self._thread = threading.Thread(
                target=self._worker,
                name="quant-analysis-worker",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            thread = self._thread
            if not thread:
                return
            self._queue.put(None)
            thread.join(timeout=3)
            self._thread = None

    def submit(self, request: QuantAnalysisRunRequest) -> dict[str, Any]:
        ensure_ai_inference_allowed()
        if database.use_cloud_db():
            from app.modules.cloud_byok.runtime import resolve_scenario_runtime

            simple_model = resolve_scenario_runtime("quant_fast").model
            complex_model = resolve_scenario_runtime("quant").model
        else:
            ai_config = load_ai_settings()
            simple_model = str(ai_config.get("simpleModel") or ai_config.get("model") or "").strip()
            complex_model = str(ai_config.get("complexModel") or ai_config.get("model") or "").strip()
            if not (
                str(ai_config.get("baseUrl") or "").strip()
                and simple_model
                and complex_model
                and str(ai_config.get("apiKey") or "").strip()
            ):
                raise HTTPException(status_code=400, detail="请先在数据管理中配置完整的 AI 接口。")
        try:
            instrument = resolve_instrument(request.ticker)
        except InstrumentResolutionError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except requests.RequestException as exc:
            raise HTTPException(status_code=502, detail=f"标的身份解析失败：{exc}") from exc

        effective_date = normalize_us_trading_date(request.analysisDate)
        analysts = [analyst.value for analyst in request.analysts]
        signature = build_input_signature(
            ticker=instrument["ticker"],
            effective_date=effective_date,
            mode=request.mode.value,
            analysts=analysts,
            simple_model=simple_model,
            complex_model=complex_model,
        )
        if not request.forceRegenerate:
            reusable = find_reusable_analysis_run(signature)
            if reusable:
                return {
                    **reusable,
                    "reused": True,
                    "dateAdjusted": request.analysisDate != effective_date,
                    "instrument": instrument,
                }
        if database.use_cloud_db():
            estimated_calls = len(build_stage_plan(request.mode.value, analysts))
            try:
                run = create_analysis_run(
                    ticker=instrument["ticker"],
                    requested_date=request.analysisDate,
                    effective_date=effective_date,
                    mode=request.mode.value,
                    analysts=analysts,
                    reflection_enabled=request.reflectionEnabled,
                    input_signature=signature,
                    simple_model=simple_model,
                    complex_model=complex_model,
                    asset_type=instrument["assetType"],
                    estimated_calls=estimated_calls,
                    max_active_runs=app_settings.get_quant_max_active_runs_per_user(),
                )
            except ActiveRunLimitExceeded as exc:
                raise HTTPException(
                    status_code=429,
                    detail=f"最多同时运行 {exc.limit} 个量化分析任务，请等待当前任务完成或取消后再试。",
                ) from exc
            user_id = get_active_user_id()
            try:
                enqueue_quant_run(user_id, run["id"], execution_generation=1)
            except QueueUnavailableError as exc:
                revert_failed_enqueue(user_id, run["id"], expected_generation=1, is_initial_create=True)
                raise HTTPException(status_code=503, detail=str(exc)) from exc
        else:
            run = create_analysis_run(
                ticker=instrument["ticker"],
                requested_date=request.analysisDate,
                effective_date=effective_date,
                mode=request.mode.value,
                analysts=analysts,
                reflection_enabled=request.reflectionEnabled,
                input_signature=signature,
                simple_model=simple_model,
                complex_model=complex_model,
            )
            run = update_analysis_run(run["id"], asset_type=instrument["assetType"])
            self._enqueue(run["id"])
        return {
            **run,
            "reused": False,
            "dateAdjusted": request.analysisDate != effective_date,
            "instrument": instrument,
        }

    def get(self, run_id: str) -> dict[str, Any]:
        try:
            return get_analysis_run(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="量化分析任务不存在。") from exc

    def list(
        self,
        *,
        ticker: str | None = None,
        effective_date: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        return list_analysis_runs(
            ticker=ticker.strip().upper() if ticker else None,
            effective_date=effective_date,
            status=status,
        )

    def delete(self, run_id: str) -> dict[str, Any]:
        run = self.get(run_id)
        if not database.use_cloud_db() and run["status"] in {"queued", "running", "cancel_requested"}:
            job_key = (get_active_user().id, run_id)
            with self._delete_lock:
                self._deleted_runs.add(job_key)
        try:
            return delete_analysis_run(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="量化分析任务不存在。") from exc

    def cancel(self, run_id: str) -> dict[str, Any]:
        if database.use_cloud_db():
            try:
                run, generation = cancel_analysis_run_with_generation(run_id)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="量化分析任务不存在。") from exc
            except RunAlreadyTerminalError as exc:
                raise HTTPException(status_code=409, detail="该任务已经结束。") from exc
            if run["status"] == "cancel_requested":
                set_cancel_flag(run_id, generation)
            else:
                clear_cancel_flag(run_id, generation)
            return run
        run = self.get(run_id)
        if run["status"] in {"completed", "failed", "canceled"}:
            raise HTTPException(status_code=409, detail="该任务已经结束。")
        return update_analysis_run(run_id, status="cancel_requested")

    def resume(self, run_id: str) -> dict[str, Any]:
        ensure_ai_inference_allowed()
        if database.use_cloud_db():
            try:
                resumed, new_generation = resume_analysis_run(
                    run_id,
                    max_active_runs=app_settings.get_quant_max_active_runs_per_user(),
                )
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="量化分析任务不存在。") from exc
            except RunNotResumableError as exc:
                raise HTTPException(status_code=409, detail="只有已中断任务可以继续。") from exc
            except ActiveRunLimitExceeded as exc:
                raise HTTPException(
                    status_code=429,
                    detail=f"最多同时运行 {exc.limit} 个量化分析任务，请等待当前任务完成或取消后再试。",
                ) from exc
            user_id = get_active_user_id()
            try:
                enqueue_quant_run(user_id, run_id, execution_generation=new_generation)
            except QueueUnavailableError as exc:
                revert_failed_enqueue(
                    user_id,
                    run_id,
                    expected_generation=new_generation,
                    is_initial_create=False,
                )
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            return resumed
        run = self.get(run_id)
        if run["status"] != "interrupted":
            raise HTTPException(status_code=409, detail="只有已中断任务可以继续。")
        resumed = update_analysis_run(
            run_id,
            status="queued",
            error_code="",
            error_message="",
        )
        self._enqueue(run_id)
        return resumed

    def reflect(self, run_id: str) -> dict[str, Any]:
        return generate_reflection(run_id)

    def _enqueue(self, run_id: str) -> None:
        # Phase 1 persists cloud runs without adding jobs to an inactive queue.
        if not database.use_cloud_db():
            self._queue.put((get_active_user(), run_id))

    def _worker(self) -> None:
        while True:
            job = self._queue.get()
            try:
                if job is None:
                    return
                user, run_id = job
                with use_user(user):
                    self._execute_job(user.id, run_id)
            finally:
                self._queue.task_done()

    def _execute_job(self, user_id: str, run_id: str) -> None:
        try:
            execute_analysis_run(run_id)
        except Exception as exc:
            try:
                update_analysis_run(
                    run_id,
                    status="interrupted",
                    error_code="worker_error",
                    error_message=f"后台任务异常：{exc}",
                )
            except Exception:
                pass
        finally:
            job_key = (user_id, run_id)
            with self._delete_lock:
                deleted = job_key in self._deleted_runs
            if deleted:
                try:
                    delete_analysis_run(run_id)
                except KeyError:
                    pass
                finally:
                    with self._delete_lock:
                        self._deleted_runs.discard(job_key)


quant_analysis_manager = QuantAnalysisManager()
