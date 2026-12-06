from __future__ import annotations

from typing import Literal, Optional

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware

from app.api_models import (
    AiAdviceBriefRequest,
    AiAdviceChatRequest,
    AiSettingsTestRequest,
    AiSettingsUpdateRequest,
    PositionScreenshotRequest,
    QuantAnalysisRunRequest,
    ResearchSettingsTestRequest,
    ResearchSettingsUpdateRequest,
    TradingStateRequest,
    UpdateStartRequest,
    UserDataImportRequest,
)
from app.core.auth import get_active_user, get_current_user, require_local_mode, use_user
from app.core.database import init_db
from app.modules.ai_advice import (
    create_ai_chat_reply,
    create_external_ai_advice,
    create_local_ai_advice_draft,
    clear_today_ai_advice_chat,
    get_ai_advice_calendar,
)
from app.modules.ai_settings import (
    get_ai_settings_public,
    test_ai_settings_connection,
    update_ai_settings,
)
from app.modules.market import get_chart, get_quotes
from app.modules.position_import import recognize_position_screenshot
from app.modules.quant_analysis.manager import quant_analysis_manager
from app.modules.research_settings import (
    get_research_settings_public,
    test_fred_connection,
    update_research_settings,
)
from app.modules.research import get_backtest_result, get_signal_rows
from app.modules.app_update import (
    check_for_update,
    get_runtime_info,
    get_update_status,
    start_update,
)
from app.modules.trading_data import (
    account_summary,
    derive_positions,
    get_effective_watchlist,
    infer_market,
    load_trading_state,
    validate_trading_state,
    preview_legacy_migration,
)
from app.modules.market_board.router import router as market_board_router
from app.modules.ai_journal.router import router as ai_journal_router
from app.modules.ai_journal.decisions import router as user_records_router
from app.modules.ai_journal.agent.manager import journal_agent_manager
from app.modules.ledger_store import read_ledger, write_ledger, read_receipt
from app.modules.local_backup import runtime_lock, create_backup
from app.core import settings
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
import uuid
import asyncio
import json
from anyio.to_thread import run_sync

from app.modules.cloud_byok.router import router as cloud_byok_router
from app.services.security.log_filter import install_log_redaction_filter
from app.services.security.rate_limit import market_read, market_refresh, provider_test, quant_submit, rate_limit

if settings.is_cloud_mode():
    install_log_redaction_filter()


app = FastAPI(title="Stock Trading Platform API", version=get_runtime_info().version)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.get_cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
authorized = [Depends(get_current_user)]
local_only = [*authorized, Depends(require_local_mode)]
market_access = [*authorized, Depends(market_read), Depends(market_refresh)]
quant_submission = [*authorized, Depends(quant_submit)]
app.include_router(cloud_byok_router, dependencies=authorized)
app.include_router(market_board_router, dependencies=authorized)
app.include_router(ai_journal_router, dependencies=authorized)
app.include_router(user_records_router, dependencies=authorized)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, error: RequestValidationError) -> Response:
    if settings.is_cloud_mode():
        return JSONResponse(status_code=422, content={"detail": "请求参数格式有误。"})
    return await request_validation_exception_handler(request, error)

@app.middleware("http")
async def protect_cloud_errors(request, call_next):
    if not settings.is_cloud_mode():
        return await call_next(request)
    try:
        return await call_next(request)
    except Exception:
        return JSONResponse(status_code=500, content={"detail": "服务暂时无法处理该请求。"})


_runtime_lock = None


@app.on_event("startup")
def on_startup() -> None:
    global _runtime_lock
    if settings.is_cloud_mode():
        from app.services.security.crypto import validate_encryption_config

        install_log_redaction_filter()
        validate_encryption_config()
        init_db()
        return
    _runtime_lock = runtime_lock(settings.DATA_HOME.resolve())
    _runtime_lock.__enter__()
    init_db()
    quant_analysis_manager.start()
    journal_agent_manager.start()


@app.on_event("shutdown")
async def on_shutdown() -> None:
    if settings.is_cloud_mode():
        from app.core.redis_client import close_redis_clients

        await close_redis_clients()
        return
    await run_sync(quant_analysis_manager.stop)
    await run_sync(journal_agent_manager.stop)
    # Hold until process exit: in-flight worker threads may outlive stop()'s
    # bounded join. Offline restoration requires the API process fully stopped.


@app.post("/api/local-backup", dependencies=local_only)
def download_local_backup(payload: Optional[dict] = Body(default=None)):
    path = settings.DATA_HOME / "backups" / ("local-" + uuid.uuid4().hex + ".zip")
    try:
        preferences = (payload or {}).get("browserPreferences", {})
        allowed = {key: value for key, value in preferences.items() if key in {"theme", "stock-platform-active-view-v1", "stock-platform-onboarding-v1"} and isinstance(value, str)} if isinstance(preferences, dict) else {}
        create_backup(settings.DATA_HOME, settings.DB_PATH, path, allowed)
    except Exception as exc:
        raise HTTPException(503, "备份校验失败，原库未修改。请使用恢复工具诊断数据或关联来源。") from exc
    return FileResponse(path, media_type="application/zip", filename=path.name)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/health")
def api_health() -> dict[str, str]:
    return {"status": "ok", "mode": settings.get_app_mode()}


@app.get("/api/meta")
def meta() -> dict[str, object]:
    return {"mode": settings.get_app_mode(), "version": app.version, "authRequired": settings.is_cloud_mode()}


@app.get("/api/me", dependencies=[Depends(rate_limit("auth_me", limit=60, window_seconds=60, scope="ip")), *authorized])
def me() -> dict[str, str]:
    user = get_active_user()
    return {"id": user.id, "email": user.email, "displayName": user.display_name, "mode": settings.get_app_mode()}


@app.get("/api/user-data/export", dependencies=authorized)
def export_user_data(format: Literal["json", "csv"] = Query(default="json")) -> Response:
    from app.modules.user_export import export_user_data_json, export_user_trades_csv

    if format == "csv":
        return Response(export_user_trades_csv(), media_type="text/csv", headers={
            "Content-Disposition": 'attachment; filename="trades-export.csv"',
            "Cache-Control": "no-store",
        })
    return JSONResponse(export_user_data_json(), headers={
        "Content-Disposition": 'attachment; filename="user-export.json"',
        "Cache-Control": "no-store",
    })


@app.post("/api/user-data/import", dependencies=authorized)
def import_user_data_endpoint(payload: UserDataImportRequest) -> dict:
    from app.modules.user_export import import_user_data

    return import_user_data(payload.model_dump(exclude_none=True))


@app.get("/api/update/check", dependencies=local_only)
def update_check() -> dict[str, object]:
    return check_for_update()


@app.get("/api/update/status", dependencies=local_only)
def update_status() -> dict[str, object]:
    return get_update_status()


@app.post("/api/update/start", dependencies=local_only)
def update_start(payload: UpdateStartRequest) -> dict[str, object]:
    return start_update(payload.localStorageSnapshot)


@app.get("/api/watchlist", dependencies=authorized)
def watchlist() -> dict[str, object]:
    return {"items": get_effective_watchlist()}


@app.get("/api/quotes", dependencies=market_access)
def quotes(
    ticker: list[str] = Query(default=[]),
    refresh: bool = Query(default=False),
) -> dict[str, object]:
    if ticker:
        saved_rows = {item["ticker"].upper(): item for item in get_effective_watchlist()}
        seen: set[str] = set()
        symbols = []
        for raw_ticker in ticker:
            requested_ticker = raw_ticker.strip().upper()
            if not requested_ticker or requested_ticker in seen:
                continue
            saved = saved_rows.get(requested_ticker, {})
            symbols.append(
                {
                    "ticker": requested_ticker,
                    "name": saved.get("name") or requested_ticker,
                    "market": saved.get("market") or infer_market(requested_ticker),
                }
            )
            seen.add(requested_ticker)
    else:
        symbols = get_effective_watchlist()
    return {"items": get_quotes(symbols, force_refresh=refresh)}


@app.get("/api/charts/{ticker}", dependencies=market_access)
def chart(
    ticker: str,
    range_: str = Query(default="1y", alias="range"),
    interval: str = Query(default="1d"),
    refresh: bool = Query(default=False),
) -> dict[str, object]:
    return get_chart(ticker, range_, interval, force_refresh=refresh)


@app.get("/api/trading-state", dependencies=authorized)
def trading_state() -> dict[str, object]:
    result = read_ledger()
    state = result["state"]
    return {
        **result,
        "state": state,
        "derivedPositions": derive_positions(state),
        "accountSummary": account_summary(state),
        "validationIssues": validate_trading_state(state),
    }


@app.put("/api/trading-state", dependencies=authorized)
def update_trading_state(payload: TradingStateRequest) -> dict[str, object]:
    data = payload.model_dump(mode="python")
    if not isinstance(data.get("state"), dict):
        raise HTTPException(428, "保存需要 state、expectedRevision、operationId，请升级客户端。")
    result = write_ledger(data["state"], data.get("expectedRevision", ""), data.get("operationId", ""))
    state = result["state"]
    return {
        **result,
        "state": state,
        "derivedPositions": derive_positions(state),
        "accountSummary": account_summary(state),
        "validationIssues": validate_trading_state(state),
    }


@app.post("/api/trading-state/reset", dependencies=authorized)
def reset_state() -> dict[str, object]:
    raise HTTPException(428, "无版本重置已停用；请先备份，再通过带版本的保存操作明确替换账本。")


@app.get("/api/trading-state/receipts/{operation_id}", dependencies=authorized)
def trading_receipt(operation_id: str) -> dict:
    return read_receipt(operation_id)


@app.get("/api/trading-state/migration-preview", dependencies=authorized)
def legacy_migration_preview() -> dict:
    current = read_ledger()
    return preview_legacy_migration(current["state"], current["revision"])


@app.get("/api/signals", dependencies=authorized)
def signals() -> dict[str, object]:
    return {"items": get_signal_rows()}


@app.get("/api/backtests/{ticker}", dependencies=authorized)
def backtest(
    ticker: str,
    initial_cash: Optional[float] = Query(default=None, alias="initialCash"),
    range_: str = Query(default="10y", alias="range"),
) -> dict[str, object]:
    return get_backtest_result(ticker, initial_cash=initial_cash, range_=range_)


@app.get("/api/ai-advice", dependencies=authorized)
def ai_advice(date: Optional[str] = Query(default=None)) -> dict[str, object]:
    return get_ai_advice_calendar(date)


@app.post("/api/ai-advice/draft", dependencies=authorized)
def create_ai_advice_draft(payload: AiAdviceBriefRequest) -> dict[str, object]:
    return create_local_ai_advice_draft(payload.brief)


@app.post("/api/ai-advice/generate", dependencies=authorized)
def generate_ai_advice(payload: AiAdviceBriefRequest) -> dict[str, object]:
    return create_external_ai_advice(payload.brief)


@app.post("/api/ai-advice/chat", dependencies=authorized)
def ai_advice_chat(payload: AiAdviceChatRequest) -> dict[str, object]:
    return create_ai_chat_reply(payload.prompt)


@app.post("/api/ai-advice/chat/clear", dependencies=authorized)
def clear_ai_advice_chat() -> dict[str, object]:
    return clear_today_ai_advice_chat()


@app.post("/api/position-import/recognize", dependencies=[*authorized, Depends(rate_limit("vision_ocr", limit=15, window_seconds=60))])
def position_import_recognize(payload: PositionScreenshotRequest) -> dict[str, object]:
    return recognize_position_screenshot(payload.imageDataUrl, payload.mode)


@app.get("/api/ai-settings", dependencies=authorized)
def ai_settings() -> dict[str, object]:
    return get_ai_settings_public()


@app.put("/api/ai-settings", dependencies=authorized)
def put_ai_settings(payload: AiSettingsUpdateRequest) -> dict[str, object]:
    return update_ai_settings(payload.model_dump(exclude_none=True))


@app.post("/api/ai-settings/test", dependencies=[*authorized, Depends(provider_test)])
def test_ai_settings(payload: AiSettingsTestRequest) -> dict[str, object]:
    return test_ai_settings_connection(payload.model_dump(exclude_none=True))


@app.post("/api/quant-analysis/runs", dependencies=quant_submission)
def create_quant_analysis_run(payload: QuantAnalysisRunRequest) -> dict[str, object]:
    return quant_analysis_manager.submit(payload)


@app.get("/api/quant-analysis/runs", dependencies=authorized)
def quant_analysis_runs(
    ticker: Optional[str] = Query(default=None),
    date: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
) -> dict[str, object]:
    return {
        "items": quant_analysis_manager.list(
            ticker=ticker,
            effective_date=date,
            status=status,
        )
    }


@app.get("/api/quant-analysis/runs/{run_id}", dependencies=authorized)
def quant_analysis_run(run_id: str) -> dict[str, object]:
    return quant_analysis_manager.get(run_id)


@app.get("/api/quant-analysis/runs/{run_id}/events", dependencies=authorized)
async def quant_analysis_events(run_id: str, request: Request):
    user = get_active_user()

    def read_run():
        with use_user(user):
            return quant_analysis_manager.get(run_id)

    initial = await run_sync(read_run)

    async def events():
        run = initial
        previous = None
        # A bounded stream allows reconnect without pinning a connection indefinitely.
        for _ in range(150):
            if await request.is_disconnected():
                return
            snapshot = json.dumps(run, ensure_ascii=False, separators=(",", ":"))
            if snapshot != previous:
                yield f"event: progress\ndata: {snapshot}\n\n"
                previous = snapshot
            else:
                yield ": heartbeat\n\n"
            if run['status'] not in {'queued', 'running', 'cancel_requested'}:
                return
            await asyncio.sleep(2)
            try:
                run = await run_sync(read_run)
            except HTTPException as exc:
                if exc.status_code == 404:
                    return
                raise

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.delete("/api/quant-analysis/runs/{run_id}", dependencies=authorized)
def delete_quant_analysis_run(run_id: str) -> dict[str, object]:
    return quant_analysis_manager.delete(run_id)


@app.post("/api/quant-analysis/runs/{run_id}/cancel", dependencies=authorized)
def cancel_quant_analysis_run(run_id: str) -> dict[str, object]:
    return quant_analysis_manager.cancel(run_id)


@app.post("/api/quant-analysis/runs/{run_id}/resume", dependencies=quant_submission)
def resume_quant_analysis_run(run_id: str) -> dict[str, object]:
    return quant_analysis_manager.resume(run_id)


@app.post("/api/quant-analysis/runs/{run_id}/reflection", dependencies=authorized)
def reflect_quant_analysis_run(run_id: str) -> dict[str, object]:
    return quant_analysis_manager.reflect(run_id)


@app.get("/api/research-settings", dependencies=authorized)
def research_settings() -> dict[str, object]:
    return get_research_settings_public()


@app.put("/api/research-settings", dependencies=authorized)
def put_research_settings(payload: ResearchSettingsUpdateRequest) -> dict[str, object]:
    return update_research_settings(payload.model_dump(exclude_none=True))


@app.post("/api/research-settings/fred/test", dependencies=[*authorized, Depends(provider_test)])
def test_research_fred(payload: ResearchSettingsTestRequest) -> dict[str, object]:
    return test_fred_connection(payload.model_dump(exclude_none=True))
