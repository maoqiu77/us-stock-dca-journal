from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from app.core import settings
from app.core.settings import DB_PATH, TEMPLATE_HOME


CURRENT_DB_SCHEMA_VERSION = 9


def use_cloud_db() -> bool:
    return settings.is_cloud_mode()


def connect() -> sqlite3.Connection:
    if use_cloud_db():
        raise RuntimeError("Local SQLite connections are unavailable in cloud mode")
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def init_db() -> None:
    if use_cloud_db():
        from app.core.db.engine import init_cloud_db, verify_cloud_schema

        if settings.should_auto_create_cloud_schema():
            init_cloud_db()
        else:
            verify_cloud_schema()
        return
    with connect() as connection:
        from app.modules.ai_journal.migration import backup_before_upgrade
        backup_before_upgrade(connection)
        migrate_db(connection)
        existing = connection.execute("select count(*) from watchlist").fetchone()[0]
        if existing == 0:
            seed_watchlist(connection, TEMPLATE_HOME / "watchlist.example.json")


def migrate_db(connection: sqlite3.Connection) -> None:
    version = connection.execute("pragma user_version").fetchone()[0]
    if version > CURRENT_DB_SCHEMA_VERSION:
        raise RuntimeError("数据库版本较新，当前程序禁止写入，请使用兼容版本。")
    if version < 1:
        connection.execute(
            """
            create table if not exists watchlist (
              ticker text primary key,
              name text not null,
              market text not null,
              sort_order integer not null default 0
            )
            """
        )
        connection.execute(
            """
            create table if not exists app_state (
              key text primary key,
              payload text not null,
              updated_at text not null default current_timestamp
            )
            """
        )
        connection.execute("pragma user_version = 1")
        version = 1
    if version < 2:
        connection.execute(
            """
            create table if not exists quant_analysis_runs (
              id text primary key,
              ticker text not null,
              asset_type text not null default '',
              requested_date text not null,
              effective_date text not null,
              mode text not null,
              analysts_json text not null,
              reflection_enabled integer not null default 0,
              input_signature text not null,
              model text not null default '',
              version integer not null,
              status text not null,
              current_stage text not null default '',
              progress integer not null default 0,
              error_code text not null default '',
              error_message text not null default '',
              final_result_json text not null default '',
              reflection_status text not null default 'disabled',
              reflection_json text not null default '',
              created_at text not null default current_timestamp,
              started_at text not null default '',
              completed_at text not null default '',
              updated_at text not null default current_timestamp
            )
            """
        )
        connection.execute(
            """
            create table if not exists quant_analysis_steps (
              run_id text not null,
              step_key text not null,
              sequence integer not null,
              role text not null,
              status text not null,
              attempt integer not null default 1,
              input_summary_json text not null default '{}',
              output_json text not null default '',
              data_sources_json text not null default '[]',
              error_message text not null default '',
              tokens_in integer not null default 0,
              tokens_out integer not null default 0,
              started_at text not null default '',
              completed_at text not null default '',
              primary key (run_id, step_key)
            )
            """
        )
        connection.execute(
            """
            create index if not exists idx_quant_runs_ticker_date
            on quant_analysis_runs (ticker, effective_date, created_at desc)
            """
        )
        connection.execute(
            """
            create index if not exists idx_quant_runs_signature
            on quant_analysis_runs (input_signature, status, created_at desc)
            """
        )
        connection.execute("pragma user_version = 2")
        version = 2
    if version < 3:
        step_columns = {
            str(row["name"])
            for row in connection.execute(
                "pragma table_info(quant_analysis_steps)"
            ).fetchall()
        }
        if "duration_ms" not in step_columns:
            connection.execute(
                "alter table quant_analysis_steps add column duration_ms integer not null default 0"
            )
        connection.execute("pragma user_version = 3")
        version = 3
    if version < 4:
        run_columns = {
            str(row["name"])
            for row in connection.execute(
                "pragma table_info(quant_analysis_runs)"
            ).fetchall()
        }
        if "simple_model" not in run_columns:
            connection.execute(
                "alter table quant_analysis_runs add column simple_model text not null default ''"
            )
        if "complex_model" not in run_columns:
            connection.execute(
                "alter table quant_analysis_runs add column complex_model text not null default ''"
            )
        connection.execute(
            "update quant_analysis_runs set simple_model = model where simple_model = ''"
        )
        connection.execute(
            "update quant_analysis_runs set complex_model = model where complex_model = ''"
        )
        step_columns = {
            str(row["name"])
            for row in connection.execute(
                "pragma table_info(quant_analysis_steps)"
            ).fetchall()
        }
        if "model" not in step_columns:
            connection.execute(
                "alter table quant_analysis_steps add column model text not null default ''"
            )
        connection.execute("pragma user_version = 4")
        version = 4
    if version < 5:
        from app.modules.market_board.migration import migrate_board_db

        migrate_board_db(connection)
        connection.execute("pragma user_version = 5")
    if version < 6:
        from app.modules.ai_journal.migration import migrate_journal_db
        migrate_journal_db(connection)
    if version < 7:
        from app.modules.ai_journal.agent.migration import migrate_agent_db
        migrate_agent_db(connection)
    if version < 8:
        connection.execute("create table if not exists ledger_revision (id integer primary key check(id=1), revision text not null)")
        connection.execute("insert or ignore into ledger_revision values (1, lower(hex(randomblob(16))))")
        connection.execute("create table if not exists ledger_receipts (operation_id text primary key, request_digest text not null, response text not null, created_at text not null default current_timestamp)")
        for event, ref in (("insert", "new"), ("update", "new"), ("delete", "old")):
            connection.execute(f"create trigger if not exists ledger_revision_{event} after {event} on app_state when {ref}.key='trading_data_v1' begin update ledger_revision set revision=lower(hex(randomblob(16))) where id=1; end")
        connection.execute("pragma user_version = 8")
    if version < 9:
        # Includes the U04 date table for databases already at schema 8.
        from app.modules.ai_journal.migration import migrate_journal_db
        migrate_journal_db(connection)
        connection.execute("pragma user_version = 9")


def seed_watchlist(connection: sqlite3.Connection, template_path: Path) -> None:
    if not template_path.exists():
        return

    rows: list[dict[str, Any]] = json.loads(template_path.read_text(encoding="utf-8"))
    for index, item in enumerate(rows):
        connection.execute(
            """
            insert or ignore into watchlist (ticker, name, market, sort_order)
            values (?, ?, ?, ?)
            """,
            (
                item["ticker"].upper(),
                item["name"],
                item.get("market", "UNKNOWN"),
                index,
            ),
        )


def get_watchlist() -> list[dict[str, Any]]:
    if use_cloud_db():
        return _cloud_watchlist()
    init_db()
    with connect() as connection:
        rows = connection.execute(
            """
            select ticker, name, market
            from watchlist
            order by sort_order asc, ticker asc
            """
        ).fetchall()
    return [dict(row) for row in rows]


def get_state_payload(key: str) -> str | None:
    if use_cloud_db():
        from sqlalchemy import select
        from app.core.auth import get_active_user_id
        from app.core.db.engine import get_engine
        from app.core.db.models import AppState

        with get_engine().connect() as db:
            return db.scalar(select(AppState.payload).where(AppState.user_id == get_active_user_id(), AppState.key == key))
    init_db()
    with connect() as connection:
        row = connection.execute(
            "select payload from app_state where key = ?",
            (key,),
        ).fetchone()
    return str(row["payload"]) if row else None


def set_state_payload(key: str, payload: str) -> None:
    if use_cloud_db():
        _cloud_mutate_state(key, payload)
        return
    init_db()
    with connect() as connection:
        connection.execute(
            """
            insert into app_state (key, payload, updated_at)
            values (?, ?, current_timestamp)
            on conflict(key) do update set
              payload = excluded.payload,
              updated_at = current_timestamp
            """,
            (key, payload),
        )


def delete_state_payload(key: str) -> None:
    if use_cloud_db():
        _cloud_mutate_state(key, None)
        return
    init_db()
    with connect() as connection:
        connection.execute("delete from app_state where key = ?", (key,))



def _cloud_watchlist() -> list[dict[str, Any]]:
    from sqlalchemy import select
    from app.core.auth import get_active_user_id
    from app.core.db.engine import get_engine
    from app.core.db.models import Watchlist

    user_id = get_active_user_id()
    table = Watchlist.__table__
    statement = select(table.c.ticker, table.c.name, table.c.market).where(
        table.c.user_id == user_id
    ).order_by(table.c.sort_order, table.c.ticker)
    with get_engine().begin() as db:
        rows = db.execute(statement).mappings().all()
        template = TEMPLATE_HOME / "watchlist.example.json"
        if not rows and template.is_file():
            for index, item in enumerate(json.loads(template.read_text(encoding="utf-8"))):
                mutation = cloud_insert(db, table).values(
                    user_id=user_id, ticker=item["ticker"].upper(), name=item["name"],
                    market=item.get("market", "UNKNOWN"), sort_order=index,
                )
                db.execute(mutation.on_conflict_do_nothing(index_elements=[table.c.user_id, table.c.ticker]))
            rows = db.execute(statement).mappings().all()
    return [dict(row) for row in rows]


def cloud_insert(db, table):
    if db.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    return insert(table)


def cloud_write_state(db, user_id: str, key: str, payload: str, stamp: str) -> None:
    from app.core.db.models import AppState

    if key in {"ai_settings_v1", "research_settings_v1"}:
        raise RuntimeError("Legacy credential settings cannot be persisted in the cloud schema")
    table = AppState.__table__
    mutation = cloud_insert(db, table).values(user_id=user_id, key=key, payload=payload, updated_at=stamp)
    db.execute(mutation.on_conflict_do_update(
        index_elements=[table.c.user_id, table.c.key], set_={"payload": payload, "updated_at": stamp},
    ))


def _cloud_mutate_state(key: str, payload: str | None) -> None:
    from sqlalchemy import delete
    from app.core.auth import get_active_user_id
    from app.core.db.engine import get_engine
    from app.core.db.models import AppState
    from app.modules.ledger_store import cloud_bump_revision, cloud_lock_revision, cloud_stamp
    from app.modules.trading_data import APP_STATE_KEY

    user_id = get_active_user_id()
    with get_engine().begin() as db:
        if key == APP_STATE_KEY:
            cloud_lock_revision(db, user_id)
        if payload is None:
            db.execute(delete(AppState).where(AppState.user_id == user_id, AppState.key == key))
        else:
            cloud_write_state(db, user_id, key, payload, cloud_stamp())
        if key == APP_STATE_KEY:
            cloud_bump_revision(db, user_id)
