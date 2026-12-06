"""Profile persistence for Firebase identities."""
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .engine import get_engine
from .models import User


def upsert_user(user_id: str, email: str, display_name: str = "") -> dict[str, str]:
    table = User.__table__
    stamp = datetime.now(timezone.utc).isoformat()
    fields = {"email": email, "display_name": display_name, "last_login_at": stamp}
    with get_engine().begin() as db:
        insert = pg_insert if db.dialect.name == "postgresql" else sqlite_insert
        query = insert(table).values(id=user_id, created_at=stamp, **fields)
        query = query.on_conflict_do_update(index_elements=[table.c.id], set_=fields)
        return dict(db.execute(query.returning(*table.c)).mappings().one())


def get_user(user_id: str) -> dict[str, str] | None:
    table = User.__table__
    with get_engine().connect() as db:
        row = db.execute(select(table).where(table.c.id == user_id)).mappings().one_or_none()
        return dict(row) if row is not None else None
