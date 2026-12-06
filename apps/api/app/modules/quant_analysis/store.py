from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.core import database
from app.core.settings import DATA_HOME

if TYPE_CHECKING:
    from sqlalchemy import Connection, Engine, Table


REPORT_HOME = DATA_HOME / "quant-analysis"
ACTIVE_RUN_STATUSES = ("queued", "running", "cancel_requested")
TERMINAL_RUN_STATUSES = ("completed", "failed", "canceled")
_RUN_PATCH_COLUMNS = {
    "asset_type": "asset_type",
    "status": "status",
    "current_stage": "current_stage",
    "progress": "progress",
    "error_code": "error_code",
    "error_message": "error_message",
    "started_at": "started_at",
    "completed_at": "completed_at",
    "reflection_status": "reflection_status",
}


class ActiveRunLimitExceeded(RuntimeError):
    def __init__(self, limit: int) -> None:
        self.limit = limit
        super().__init__(f"Active quant analysis run limit reached ({limit})")


class LeaseRevokedError(RuntimeError):
    pass


class RunCanceledError(RuntimeError):
    pass


class RunAlreadyTerminalError(RuntimeError):
    pass


class RunNotResumableError(RuntimeError):
    pass


def _cloud_store() -> tuple[Engine, Table, Table, str]:
    from app.core.auth import get_active_user_id
    from app.core.db.engine import get_engine
    from app.core.db.models import QuantRun, QuantStep

    user_id = get_active_user_id()
    return get_engine(), QuantRun.__table__, QuantStep.__table__, user_id


def _cloud_public_runs(
    db: Connection, steps: Table, user_id: str, rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not rows:
        return []
    step_rows = db.execute(
        steps.select().where(
            steps.c.user_id == user_id,
            steps.c.run_id.in_([row["id"] for row in rows]),
        ).order_by(steps.c.sequence, steps.c.step_key)
    ).mappings()
    steps_by_run: dict[str, list[dict[str, Any]]] = {}
    for step in step_rows:
        steps_by_run.setdefault(step["run_id"], []).append(dict(step))
    return [_run_to_public(row, steps_by_run.get(row["id"], [])) for row in rows]


def _lock_user(db: Connection, user_id: str) -> None:
    from sqlalchemy import select, update
    from app.core.db.models import User

    users = User.__table__
    if db.dialect.name == "sqlite":
        # Acquire SQLite's RESERVED write lock up front so active-run checks serialize.
        db.execute(update(users).where(users.c.id == user_id).values(last_login_at=users.c.last_login_at))
    else:
        db.execute(select(users.c.id).where(users.c.id == user_id).with_for_update()).scalar_one_or_none()


def _cloud_create_analysis_run(
    values: dict[str, Any],
    *,
    max_active_runs: int | None = None,
) -> dict[str, Any]:
    from sqlalchemy import func, literal, select

    engine, runs, steps, user_id = _cloud_store()
    values = {
        **values,
        "user_id": user_id,
        "status": "queued",
        "actual_calls": 0,
        "execution_generation": 1,
    }
    # Allocate a per-user version in the insert statement. If a concurrent
    # insert takes the same version, retry with a fresh transaction snapshot.
    next_version = select(
        *(literal(value) for value in values.values()),
        func.coalesce(func.max(runs.c.version), 0) + 1,
    ).where(
        runs.c.user_id == user_id,
        runs.c.ticker == values["ticker"],
        runs.c.effective_date == values["effective_date"],
    )
    version_key = [runs.c.user_id, runs.c.ticker, runs.c.effective_date, runs.c.version]
    for _ in range(8):
        with engine.begin() as db:
            _lock_user(db, user_id)
            if max_active_runs is not None:
                active_count = int(
                    db.scalar(
                        select(func.count())
                        .select_from(runs)
                        .where(runs.c.user_id == user_id, runs.c.status.in_(ACTIVE_RUN_STATUSES))
                    )
                    or 0
                )
                if active_count >= max_active_runs:
                    raise ActiveRunLimitExceeded(max_active_runs)
            insert = database.cloud_insert(db, runs).from_select([*values, "version"], next_version)
            row = db.execute(
                insert.on_conflict_do_nothing(index_elements=version_key).returning(*runs.c)
            ).mappings().one_or_none()
            if row is not None:
                return _cloud_public_runs(db, steps, user_id, [dict(row)])[0]
    raise RuntimeError("Could not allocate a quant analysis run version")


def _write_cloud_step(
    db: Connection,
    runs: Table,
    steps: Table,
    user_id: str,
    run_id: str,
    step_key: str,
    values: dict[str, Any],
) -> bool:
    from sqlalchemy import literal, select

    owned_run = (runs.c.user_id == user_id, runs.c.id == run_id)
    new_step = {"step_key": step_key, **values}
    source = select(
        runs.c.user_id, runs.c.id, *(literal(value) for value in new_step.values()),
    ).where(*owned_run)
    insert = database.cloud_insert(db, steps).from_select(["user_id", "run_id", *new_step], source)
    upsert = insert.on_conflict_do_update(
        index_elements=[steps.c.user_id, steps.c.run_id, steps.c.step_key],
        set_={column: insert.excluded[column] for column in values},
        where=steps.c.user_id == user_id,
    ).returning(steps.c.run_id)
    return db.execute(upsert).scalar_one_or_none() is not None


def _cloud_upsert_analysis_step(run_id: str, step_key: str, values: dict[str, Any]) -> dict[str, Any]:
    engine, runs, steps, user_id = _cloud_store()
    owned_run = (runs.c.user_id == user_id, runs.c.id == run_id)
    with engine.begin() as db:
        if not _write_cloud_step(db, runs, steps, user_id, run_id, step_key, values):
            raise KeyError(run_id)
        row = db.execute(runs.select().where(*owned_run)).mappings().one()
        return _cloud_public_runs(db, steps, user_id, [dict(row)])[0]


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def utc_timestamp_after(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def create_analysis_run(
    *,
    ticker: str,
    requested_date: str,
    effective_date: str,
    mode: str,
    analysts: list[str],
    reflection_enabled: bool,
    input_signature: str,
    model: str = "",
    simple_model: str = "",
    complex_model: str = "",
    asset_type: str = "",
    estimated_calls: int | None = None,
    max_active_runs: int | None = None,
) -> dict[str, Any]:
    run_id = uuid.uuid4().hex
    now = utc_timestamp()
    values = {
        "id": run_id,
        "ticker": ticker,
        "requested_date": requested_date,
        "effective_date": effective_date,
        "mode": mode,
        "analysts_json": json.dumps(analysts, ensure_ascii=False),
        "reflection_enabled": int(reflection_enabled),
        "input_signature": input_signature,
        "model": complex_model or model,
        "simple_model": simple_model or model,
        "complex_model": complex_model or model,
        "reflection_status": "pending" if reflection_enabled else "disabled",
        "created_at": now,
        "updated_at": now,
    }
    if database.use_cloud_db():
        from app.modules.quant_analysis.engine import build_stage_plan

        planned_calls = (
            int(estimated_calls)
            if estimated_calls is not None
            else len(build_stage_plan(mode, analysts))
        )
        return _cloud_create_analysis_run(
            {**values, "asset_type": asset_type, "estimated_calls": planned_calls},
            max_active_runs=max_active_runs,
        )

    database.init_db()
    with database.connect() as connection:
        row = connection.execute(
            """
            select coalesce(max(version), 0) + 1
            from quant_analysis_runs
            where ticker = ? and effective_date = ?
            """,
            (ticker, effective_date),
        ).fetchone()
        version = int(row[0])
        connection.execute(
            """
            insert into quant_analysis_runs (
              id, ticker, requested_date, effective_date, mode, analysts_json,
              reflection_enabled, input_signature, model, simple_model,
              complex_model, version, status,
              reflection_status, created_at, updated_at
            ) values (
              :id, :ticker, :requested_date, :effective_date, :mode, :analysts_json,
              :reflection_enabled, :input_signature, :model, :simple_model,
              :complex_model, :version, 'queued', :reflection_status, :created_at, :updated_at
            )
            """,
            {**values, "version": version},
        )
    return get_analysis_run(run_id)


def get_analysis_run(run_id: str) -> dict[str, Any]:
    if database.use_cloud_db():
        engine, runs, steps, user_id = _cloud_store()
        with engine.connect() as db:
            row = db.execute(
                runs.select().where(runs.c.user_id == user_id, runs.c.id == run_id)
            ).mappings().one_or_none()
            if row is None:
                raise KeyError(run_id)
            return _cloud_public_runs(db, steps, user_id, [dict(row)])[0]

    database.init_db()
    with database.connect() as connection:
        row = connection.execute(
            "select * from quant_analysis_runs where id = ?", (run_id,)
        ).fetchone()
        if row is None:
            raise KeyError(run_id)
        steps = connection.execute(
            """
            select * from quant_analysis_steps
            where run_id = ?
            order by sequence asc, step_key asc
            """,
            (run_id,),
        ).fetchall()
    return _run_to_public(dict(row), [dict(step) for step in steps])


def list_analysis_runs(
    *,
    ticker: str | None = None,
    effective_date: str | None = None,
    status: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    filters = {column: value for column, value in (
        ("ticker", ticker), ("effective_date", effective_date), ("status", status),
    ) if value}
    limit = max(1, min(int(limit), 500))
    if database.use_cloud_db():
        engine, runs, steps, user_id = _cloud_store()
        query = runs.select().where(
            runs.c.user_id == user_id,
            *(runs.c[column] == value for column, value in filters.items()),
        ).order_by(runs.c.created_at.desc()).limit(limit)
        with engine.connect() as db:
            rows = [dict(row) for row in db.execute(query).mappings()]
            return _cloud_public_runs(db, steps, user_id, rows)

    database.init_db()
    clauses = [f"{column} = ?" for column in filters]
    where = f"where {' and '.join(clauses)}" if clauses else ""
    values = [*filters.values(), limit]
    with database.connect() as connection:
        rows = connection.execute(
            f"select id from quant_analysis_runs {where} order by created_at desc limit ?",
            values,
        ).fetchall()
    return [get_analysis_run(str(row["id"])) for row in rows]


def delete_analysis_run(run_id: str) -> dict[str, Any]:
    if database.use_cloud_db():
        engine, runs, _, user_id = _cloud_store()
        with engine.begin() as db:
            # The composite foreign key cascades deletion to this user's steps.
            deleted = db.execute(runs.delete().where(runs.c.user_id == user_id, runs.c.id == run_id))
            if deleted.rowcount == 0:
                raise KeyError(run_id)
        return {"id": run_id, "deleted": True}

    database.init_db()
    with database.connect() as connection:
        row = connection.execute(
            "select ticker, effective_date from quant_analysis_runs where id = ?", (run_id,)
        ).fetchone()
        if row is None:
            raise KeyError(run_id)
        connection.execute("delete from quant_analysis_steps where run_id = ?", (run_id,))
        connection.execute("delete from quant_analysis_runs where id = ?", (run_id,))

    safe_ticker = re.sub(r"[^A-Z0-9.-]", "_", str(row["ticker"]).upper())
    report_path = REPORT_HOME / safe_ticker / str(row["effective_date"]) / f"{run_id}.json"
    report_path.unlink(missing_ok=True)
    for directory in (report_path.parent, report_path.parent.parent):
        try:
            directory.rmdir()
        except OSError:
            pass
    return {"id": run_id, "deleted": True}


def find_reusable_analysis_run(input_signature: str) -> dict[str, Any] | None:
    if database.use_cloud_db():
        engine, runs, steps, user_id = _cloud_store()
        with engine.connect() as db:
            row = db.execute(runs.select().where(
                runs.c.user_id == user_id,
                runs.c.input_signature == input_signature,
                runs.c.status == "completed",
            ).order_by(runs.c.created_at.desc()).limit(1)).mappings().one_or_none()
            return _cloud_public_runs(db, steps, user_id, [dict(row)])[0] if row is not None else None

    database.init_db()
    with database.connect() as connection:
        row = connection.execute(
            """
            select id from quant_analysis_runs
            where input_signature = ? and status = 'completed'
            order by created_at desc limit 1
            """,
            (input_signature,),
        ).fetchone()
    return get_analysis_run(str(row["id"])) if row else None


def _patch_changes(patch: dict[str, Any]) -> dict[str, Any]:
    changes = {column: patch[key] for key, column in _RUN_PATCH_COLUMNS.items() if key in patch}
    for key in ("final_result", "reflection"):
        if key in patch:
            changes[f"{key}_json"] = json.dumps(patch[key], ensure_ascii=False)
    return changes


def update_analysis_run(run_id: str, **patch: Any) -> dict[str, Any]:
    changes = _patch_changes(patch)
    if not changes:
        return get_analysis_run(run_id)
    changes["updated_at"] = utc_timestamp()
    if database.use_cloud_db():
        engine, runs, steps, user_id = _cloud_store()
        query = runs.update().where(
            runs.c.user_id == user_id, runs.c.id == run_id,
        ).values(**changes).returning(*runs.c)
        with engine.begin() as db:
            row = db.execute(query).mappings().one_or_none()
            if row is None:
                raise KeyError(run_id)
            return _cloud_public_runs(db, steps, user_id, [dict(row)])[0]

    assignments = ", ".join(f"{column} = ?" for column in changes)
    database.init_db()
    with database.connect() as connection:
        cursor = connection.execute(
            f"update quant_analysis_runs set {assignments} where id = ?", [*changes.values(), run_id]
        )
        if cursor.rowcount == 0:
            raise KeyError(run_id)
    return get_analysis_run(run_id)


def _step_values(
    *,
    sequence: int,
    role: str,
    status: str,
    model: str = "",
    input_summary: dict[str, Any] | None = None,
    output: dict[str, Any] | None = None,
    data_sources: list[dict[str, Any]] | None = None,
    error_message: str = "",
    tokens_in: int = 0,
    tokens_out: int = 0,
    duration_ms: int = 0,
    started_at: str = "",
    completed_at: str = "",
) -> dict[str, Any]:
    return {
        "sequence": int(sequence),
        "role": role,
        "status": status,
        "model": model,
        "input_summary_json": json.dumps(input_summary or {}, ensure_ascii=False),
        "output_json": json.dumps(output, ensure_ascii=False) if output is not None else "",
        "data_sources_json": json.dumps(data_sources or [], ensure_ascii=False),
        "error_message": error_message,
        "tokens_in": int(tokens_in),
        "tokens_out": int(tokens_out),
        "started_at": started_at,
        "completed_at": completed_at,
        "duration_ms": max(0, int(duration_ms)),
    }


def upsert_analysis_step(
    run_id: str,
    *,
    step_key: str,
    sequence: int,
    role: str,
    status: str,
    model: str = "",
    input_summary: dict[str, Any] | None = None,
    output: dict[str, Any] | None = None,
    data_sources: list[dict[str, Any]] | None = None,
    error_message: str = "",
    tokens_in: int = 0,
    tokens_out: int = 0,
    duration_ms: int = 0,
    started_at: str = "",
    completed_at: str = "",
) -> dict[str, Any]:
    values = _step_values(
        sequence=sequence,
        role=role,
        status=status,
        model=model,
        input_summary=input_summary,
        output=output,
        data_sources=data_sources,
        error_message=error_message,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        duration_ms=duration_ms,
        started_at=started_at,
        completed_at=completed_at,
    )
    if database.use_cloud_db():
        return _cloud_upsert_analysis_step(run_id, step_key, values)

    database.init_db()
    with database.connect() as connection:
        connection.execute(
            """
            insert into quant_analysis_steps (
              run_id, step_key, sequence, role, status, model, input_summary_json,
              output_json, data_sources_json, error_message, tokens_in, tokens_out,
              started_at, completed_at, duration_ms
            ) values (
              :run_id, :step_key, :sequence, :role, :status, :model, :input_summary_json,
              :output_json, :data_sources_json, :error_message, :tokens_in, :tokens_out,
              :started_at, :completed_at, :duration_ms
            )
            on conflict(run_id, step_key) do update set
              sequence = excluded.sequence,
              role = excluded.role,
              status = excluded.status,
              model = excluded.model,
              input_summary_json = excluded.input_summary_json,
              output_json = excluded.output_json,
              data_sources_json = excluded.data_sources_json,
              error_message = excluded.error_message,
              tokens_in = excluded.tokens_in,
              tokens_out = excluded.tokens_out,
              started_at = excluded.started_at,
              completed_at = excluded.completed_at,
              duration_ms = excluded.duration_ms
            """,
            {"run_id": run_id, "step_key": step_key, **values},
        )
    return get_analysis_run(run_id)


def _raise_for_failed_fence(
    db: Connection,
    runs: Table,
    user_id: str,
    run_id: str,
    *,
    execution_generation: int,
    lease_token: str,
    now: str,
    allow_cancel_requested: bool,
) -> None:
    current = db.execute(
        runs.select().where(runs.c.user_id == user_id, runs.c.id == run_id)
    ).mappings().one_or_none()
    if (
        not allow_cancel_requested
        and current is not None
        and int(current["execution_generation"] or 0) == execution_generation
        and current["lease_token"] == lease_token
        and (current["lease_expires_at"] or "") > now
        and current["status"] == "cancel_requested"
    ):
        raise RunCanceledError(run_id)
    raise LeaseRevokedError(run_id)


def claim_analysis_run(
    user_id: str,
    run_id: str,
    *,
    expected_generation: int,
    lease_seconds: int = 300,
) -> tuple[dict[str, Any], str] | None:
    from sqlalchemy import case
    from app.core.db.engine import get_engine
    from app.core.db.models import QuantRun, QuantStep

    runs = QuantRun.__table__
    steps = QuantStep.__table__
    now = utc_timestamp()
    token = uuid.uuid4().hex
    expires_at = utc_timestamp_after(lease_seconds)
    with get_engine().begin() as db:
        row = db.execute(
            runs.update()
            .where(
                runs.c.user_id == user_id,
                runs.c.id == run_id,
                runs.c.status == "queued",
                runs.c.execution_generation == int(expected_generation),
            )
            .values(
                status="running",
                lease_token=token,
                lease_expires_at=expires_at,
                started_at=case((runs.c.started_at == "", now), else_=runs.c.started_at),
                error_code="",
                error_message="",
                updated_at=now,
            )
            .returning(*runs.c)
        ).mappings().one_or_none()
        if row is None:
            return None
        return _cloud_public_runs(db, steps, user_id, [dict(row)])[0], token


def fenced_heartbeat_or_check(
    run_id: str,
    *,
    execution_generation: int,
    lease_token: str,
    lease_seconds: int = 300,
) -> dict[str, Any]:
    return fenced_update_analysis_run(
        run_id,
        execution_generation=execution_generation,
        lease_token=lease_token,
        lease_seconds=lease_seconds,
    )


def fenced_update_analysis_run(
    run_id: str,
    *,
    execution_generation: int,
    lease_token: str,
    lease_seconds: int = 300,
    allow_cancel_requested: bool = False,
    clear_lease: bool = False,
    increment_actual_calls: int = 0,
    **patch: Any,
) -> dict[str, Any]:
    engine, runs, steps, user_id = _cloud_store()
    now = utc_timestamp()
    changes = _patch_changes(patch)
    changes["updated_at"] = now
    if clear_lease:
        changes["lease_token"] = None
        changes["lease_expires_at"] = None
    else:
        changes["lease_expires_at"] = utc_timestamp_after(lease_seconds)
    if increment_actual_calls > 0:
        changes["actual_calls"] = runs.c.actual_calls + int(increment_actual_calls)
    allowed_statuses = ("running", "cancel_requested") if allow_cancel_requested else ("running",)
    with engine.begin() as db:
        row = db.execute(
            runs.update()
            .where(
                runs.c.user_id == user_id,
                runs.c.id == run_id,
                runs.c.status.in_(allowed_statuses),
                runs.c.execution_generation == int(execution_generation),
                runs.c.lease_token == lease_token,
                runs.c.lease_expires_at > now,
            )
            .values(**changes)
            .returning(*runs.c)
        ).mappings().one_or_none()
        if row is None:
            _raise_for_failed_fence(
                db,
                runs,
                user_id,
                run_id,
                execution_generation=int(execution_generation),
                lease_token=lease_token,
                now=now,
                allow_cancel_requested=allow_cancel_requested,
            )
        return _cloud_public_runs(db, steps, user_id, [dict(row)])[0]


def fenced_upsert_analysis_step(
    run_id: str,
    *,
    execution_generation: int,
    lease_token: str,
    lease_seconds: int = 300,
    increment_actual_calls: int = 0,
    step_key: str,
    sequence: int,
    role: str,
    status: str,
    model: str = "",
    input_summary: dict[str, Any] | None = None,
    output: dict[str, Any] | None = None,
    data_sources: list[dict[str, Any]] | None = None,
    error_message: str = "",
    tokens_in: int = 0,
    tokens_out: int = 0,
    duration_ms: int = 0,
    started_at: str = "",
    completed_at: str = "",
) -> dict[str, Any]:
    engine, runs, steps, user_id = _cloud_store()
    now = utc_timestamp()
    values = _step_values(
        sequence=sequence,
        role=role,
        status=status,
        model=model,
        input_summary=input_summary,
        output=output,
        data_sources=data_sources,
        error_message=error_message,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        duration_ms=duration_ms,
        started_at=started_at,
        completed_at=completed_at,
    )
    run_updates: dict[str, Any] = {
        "lease_expires_at": utc_timestamp_after(lease_seconds),
        "updated_at": now,
    }
    if increment_actual_calls > 0:
        run_updates["actual_calls"] = runs.c.actual_calls + int(increment_actual_calls)
    with engine.begin() as db:
        locked = db.execute(
            runs.update()
            .where(
                runs.c.user_id == user_id,
                runs.c.id == run_id,
                runs.c.status == "running",
                runs.c.execution_generation == int(execution_generation),
                runs.c.lease_token == lease_token,
                runs.c.lease_expires_at > now,
            )
            .values(**run_updates)
            .returning(*runs.c)
        ).mappings().one_or_none()
        if locked is None:
            _raise_for_failed_fence(
                db,
                runs,
                user_id,
                run_id,
                execution_generation=int(execution_generation),
                lease_token=lease_token,
                now=now,
                allow_cancel_requested=False,
            )
        _write_cloud_step(db, runs, steps, user_id, run_id, step_key, values)
        return _cloud_public_runs(db, steps, user_id, [dict(locked)])[0]


def finish_canceled_analysis_run(
    run_id: str,
    *,
    execution_generation: int,
    lease_token: str,
    increment_actual_calls: int = 0,
) -> dict[str, Any]:
    return fenced_update_analysis_run(
        run_id,
        execution_generation=execution_generation,
        lease_token=lease_token,
        allow_cancel_requested=True,
        clear_lease=True,
        increment_actual_calls=increment_actual_calls,
        status="canceled",
        current_stage="canceled",
        completed_at=utc_timestamp(),
        error_code="canceled_by_user",
        error_message="任务已按用户请求停止。",
    )


def cancel_analysis_run_with_generation(run_id: str) -> tuple[dict[str, Any], int]:
    engine, runs, steps, user_id = _cloud_store()
    for _ in range(4):
        now = utc_timestamp()
        with engine.begin() as db:
            query = runs.select().where(runs.c.user_id == user_id, runs.c.id == run_id)
            if db.dialect.name != "sqlite":
                query = query.with_for_update()
            row = db.execute(query).mappings().one_or_none()
            if row is None:
                raise KeyError(run_id)
            status = str(row["status"])
            generation = int(row["execution_generation"] or 1)
            if status in TERMINAL_RUN_STATUSES:
                raise RunAlreadyTerminalError(run_id)
            if status == "cancel_requested":
                return _cloud_public_runs(db, steps, user_id, [dict(row)])[0], generation
            if status in ("queued", "interrupted"):
                updated = db.execute(
                    runs.update()
                    .where(
                        runs.c.user_id == user_id,
                        runs.c.id == run_id,
                        runs.c.status == status,
                        runs.c.execution_generation == row["execution_generation"],
                    )
                    .values(
                        status="canceled",
                        current_stage="canceled",
                        completed_at=now,
                        error_code="canceled_by_user",
                        error_message="任务已按用户请求停止。",
                        lease_token=None,
                        lease_expires_at=None,
                        updated_at=now,
                    )
                    .returning(*runs.c)
                ).mappings().one_or_none()
                if updated is not None:
                    return _cloud_public_runs(db, steps, user_id, [dict(updated)])[0], generation
                continue
            if status == "running":
                updated = db.execute(
                    runs.update()
                    .where(
                        runs.c.user_id == user_id,
                        runs.c.id == run_id,
                        runs.c.status == "running",
                        runs.c.execution_generation == row["execution_generation"],
                        runs.c.lease_token == row["lease_token"],
                    )
                    .values(status="cancel_requested", updated_at=now)
                    .returning(*runs.c)
                ).mappings().one_or_none()
                if updated is not None:
                    return _cloud_public_runs(db, steps, user_id, [dict(updated)])[0], generation
                continue
    raise RuntimeError("Could not update cancellation state for quant analysis run")


def cancel_analysis_run(run_id: str) -> dict[str, Any]:
    run, _ = cancel_analysis_run_with_generation(run_id)
    return run


def resume_analysis_run(
    run_id: str,
    *,
    max_active_runs: int | None = None,
) -> tuple[dict[str, Any], int]:
    from sqlalchemy import func, select

    engine, runs, steps, user_id = _cloud_store()
    now = utc_timestamp()
    with engine.begin() as db:
        _lock_user(db, user_id)
        row = db.execute(
            runs.select().where(runs.c.user_id == user_id, runs.c.id == run_id)
        ).mappings().one_or_none()
        if row is None:
            raise KeyError(run_id)
        if row["status"] != "interrupted":
            raise RunNotResumableError(run_id)
        if max_active_runs is not None:
            active_count = int(
                db.scalar(
                    select(func.count())
                    .select_from(runs)
                    .where(runs.c.user_id == user_id, runs.c.status.in_(ACTIVE_RUN_STATUSES))
                )
                or 0
            )
            if active_count >= max_active_runs:
                raise ActiveRunLimitExceeded(max_active_runs)
        current_generation = int(row["execution_generation"] or 1)
        new_generation = current_generation + 1
        updated = db.execute(
            runs.update()
            .where(
                runs.c.user_id == user_id,
                runs.c.id == run_id,
                runs.c.status == "interrupted",
                runs.c.execution_generation == row["execution_generation"],
            )
            .values(
                status="queued",
                execution_generation=new_generation,
                lease_token=None,
                lease_expires_at=None,
                error_code="",
                error_message="",
                updated_at=now,
            )
            .returning(*runs.c)
        ).mappings().one_or_none()
        if updated is None:
            raise RunNotResumableError(run_id)
        return _cloud_public_runs(db, steps, user_id, [dict(updated)])[0], new_generation


def revert_failed_enqueue(
    user_id: str,
    run_id: str,
    *,
    expected_generation: int,
    is_initial_create: bool,
) -> None:
    from app.core.db.engine import get_engine
    from app.core.db.models import QuantRun

    runs = QuantRun.__table__
    with get_engine().begin() as db:
        condition = (
            runs.c.user_id == user_id,
            runs.c.id == run_id,
            runs.c.status == "queued",
            runs.c.execution_generation == int(expected_generation),
        )
        if is_initial_create:
            db.execute(runs.delete().where(*condition))
        else:
            db.execute(
                runs.update()
                .where(*condition)
                .values(
                    status="interrupted",
                    lease_token=None,
                    lease_expires_at=None,
                    error_code="queue_unavailable",
                    error_message="任务投递队列失败，请稍后重试恢复。",
                    updated_at=utc_timestamp(),
                )
            )


DEFAULT_STALE_QUEUED_SECONDS = 900


def _get_stale_queued_seconds() -> int:
    raw = os.getenv("QUANT_STALE_QUEUED_SECONDS", str(DEFAULT_STALE_QUEUED_SECONDS)).strip()
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_STALE_QUEUED_SECONDS
    return max(60, min(86400, value))


def _timestamp_before(iso_utc: str, seconds: int) -> str:
    parsed = datetime.fromisoformat(iso_utc.replace("Z", "+00:00"))
    return (parsed - timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def expire_stale_quant_runs(
    *,
    now: str | None = None,
    stale_queued_seconds: int | None = None,
) -> dict[str, int]:
    from app.core.db.engine import get_engine
    from app.core.db.models import QuantRun

    runs = QuantRun.__table__
    cutoff = now or utc_timestamp()
    queued_age = (
        _get_stale_queued_seconds()
        if stale_queued_seconds is None
        else max(1, int(stale_queued_seconds))
    )
    queued_cutoff = _timestamp_before(cutoff, queued_age)
    with get_engine().begin() as db:
        interrupted_running = db.execute(
            runs.update()
            .where(
                runs.c.status == "running",
                runs.c.lease_expires_at.is_not(None),
                runs.c.lease_expires_at <= cutoff,
            )
            .values(
                status="interrupted",
                lease_token=None,
                lease_expires_at=None,
                error_code="worker_lease_expired",
                error_message="后台执行超时或意外中断，请点击继续恢复分析。",
                updated_at=cutoff,
            )
        ).rowcount
        interrupted_queued = db.execute(
            runs.update()
            .where(
                runs.c.status == "queued",
                runs.c.updated_at <= queued_cutoff,
            )
            .values(
                status="interrupted",
                lease_token=None,
                lease_expires_at=None,
                error_code="queue_dispatch_expired",
                error_message="任务排队超时或投递中断，请点击继续恢复分析。",
                updated_at=cutoff,
            )
        ).rowcount
        canceled = db.execute(
            runs.update()
            .where(
                runs.c.status == "cancel_requested",
                runs.c.lease_expires_at.is_not(None),
                runs.c.lease_expires_at <= cutoff,
            )
            .values(
                status="canceled",
                current_stage="canceled",
                completed_at=cutoff,
                lease_token=None,
                lease_expires_at=None,
                error_code="canceled_by_user",
                error_message="任务已按用户请求停止。",
                updated_at=cutoff,
            )
        ).rowcount
    return {
        "interrupted": int((interrupted_running or 0) + (interrupted_queued or 0)),
        "canceled": int(canceled or 0),
    }


def mark_active_runs_interrupted() -> int:
    if database.use_cloud_db():
        engine, runs, _, user_id = _cloud_store()
        query = runs.update().where(
            runs.c.user_id == user_id,
            runs.c.status.in_(("queued", "running", "cancel_requested")),
        ).values(status="interrupted", updated_at=utc_timestamp())
        with engine.begin() as db:
            return int(db.execute(query).rowcount)

    database.init_db()
    with database.connect() as connection:
        cursor = connection.execute(
            """
            update quant_analysis_runs
            set status = 'interrupted', updated_at = ?
            where status in ('queued', 'running', 'cancel_requested')
            """,
            (utc_timestamp(),),
        )
        return int(cursor.rowcount)


def export_analysis_run(run_id: str) -> Path | None:
    run = get_analysis_run(run_id)
    if database.use_cloud_db():
        return None
    safe_ticker = re.sub(r"[^A-Z0-9.-]", "_", str(run["ticker"]).upper())
    directory = REPORT_HOME / safe_ticker / str(run["effectiveDate"])
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{run_id}.json"
    path.write_text(json.dumps(run, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _run_to_public(row: dict[str, Any], steps: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "ticker": row["ticker"],
        "assetType": row["asset_type"],
        "requestedDate": row["requested_date"],
        "effectiveDate": row["effective_date"],
        "mode": row["mode"],
        "analysts": _json_value(row["analysts_json"], []),
        "reflectionEnabled": bool(row["reflection_enabled"]),
        "inputSignature": row["input_signature"],
        "model": row["model"],
        "simpleModel": row.get("simple_model") or row["model"],
        "complexModel": row.get("complex_model") or row["model"],
        "version": int(row["version"]),
        "status": row["status"],
        "currentStage": row["current_stage"],
        "progress": int(row["progress"]),
        "estimatedCalls": int(row.get("estimated_calls") or 0),
        "actualCalls": int(row.get("actual_calls") or 0),
        "errorCode": row["error_code"],
        "errorMessage": row["error_message"],
        "finalResult": _json_value(row["final_result_json"], None),
        "reflectionStatus": row["reflection_status"],
        "reflectionEligible": bool(row["reflection_enabled"])
        and row["status"] == "completed"
        and _reflection_eligible(str(row["effective_date"])),
        "reflection": _json_value(row["reflection_json"], None),
        "createdAt": row["created_at"],
        "startedAt": row["started_at"],
        "completedAt": row["completed_at"],
        "updatedAt": row["updated_at"],
        "steps": [_step_to_public(step) for step in steps],
    }


def _step_to_public(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "stepKey": row["step_key"],
        "sequence": int(row["sequence"]),
        "role": row["role"],
        "status": row["status"],
        "model": row.get("model") or "",
        "attempt": int(row["attempt"]),
        "inputSummary": _json_value(row["input_summary_json"], {}),
        "output": _json_value(row["output_json"], None),
        "dataSources": _json_value(row["data_sources_json"], []),
        "errorMessage": row["error_message"],
        "tokensIn": int(row["tokens_in"]),
        "tokensOut": int(row["tokens_out"]),
        "durationMs": int(row.get("duration_ms") or 0),
        "startedAt": row["started_at"],
        "completedAt": row["completed_at"],
    }


def _json_value(raw: str, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return fallback


def _reflection_eligible(effective_date: str) -> bool:
    from app.modules.quant_analysis.calendar import reflection_eligible

    try:
        return reflection_eligible(effective_date)
    except ValueError:
        return False
