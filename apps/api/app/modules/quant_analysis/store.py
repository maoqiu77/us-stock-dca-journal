from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.core import database
from app.core.settings import DATA_HOME

if TYPE_CHECKING:
    from sqlalchemy import Connection, Engine, Table


REPORT_HOME = DATA_HOME / "quant-analysis"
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


def _cloud_create_analysis_run(values: dict[str, Any]) -> dict[str, Any]:
    from sqlalchemy import func, literal, select

    engine, runs, steps, user_id = _cloud_store()
    values = {**values, "user_id": user_id, "status": "queued"}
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
            insert = database.cloud_insert(db, runs).from_select([*values, "version"], next_version)
            row = db.execute(
                insert.on_conflict_do_nothing(index_elements=version_key).returning(*runs.c)
            ).mappings().one_or_none()
            if row is not None:
                return _cloud_public_runs(db, steps, user_id, [dict(row)])[0]
    raise RuntimeError("Could not allocate a quant analysis run version")


def _cloud_upsert_analysis_step(run_id: str, step_key: str, values: dict[str, Any]) -> dict[str, Any]:
    from sqlalchemy import literal, select

    engine, runs, steps, user_id = _cloud_store()
    owned_run = (runs.c.user_id == user_id, runs.c.id == run_id)
    new_step = {"step_key": step_key, **values}
    source = select(
        runs.c.user_id, runs.c.id, *(literal(value) for value in new_step.values()),
    ).where(*owned_run)
    with engine.begin() as db:
        insert = database.cloud_insert(db, steps).from_select(["user_id", "run_id", *new_step], source)
        upsert = insert.on_conflict_do_update(
            index_elements=[steps.c.user_id, steps.c.run_id, steps.c.step_key],
            set_={column: insert.excluded[column] for column in values},
            where=steps.c.user_id == user_id,
        ).returning(steps.c.run_id)
        if db.execute(upsert).scalar_one_or_none() is None:
            raise KeyError(run_id)
        row = db.execute(runs.select().where(*owned_run)).mappings().one()
        return _cloud_public_runs(db, steps, user_id, [dict(row)])[0]


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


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
        return _cloud_create_analysis_run(values)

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


def update_analysis_run(run_id: str, **patch: Any) -> dict[str, Any]:
    changes = {column: patch[key] for key, column in _RUN_PATCH_COLUMNS.items() if key in patch}
    for key in ("final_result", "reflection"):
        if key in patch:
            changes[f"{key}_json"] = json.dumps(patch[key], ensure_ascii=False)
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
    values = {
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
