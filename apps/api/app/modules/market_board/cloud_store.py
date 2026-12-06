"""Cloud persistence. Only selections are private to the authenticated user."""
from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
import json
import logging
from typing import Iterable

from sqlalchemy import and_, delete, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Connection

from app.core.auth import get_active_user_id
from app.core.db.engine import get_engine
from app.core.db.models import BoardCache, BoardInstrument, BoardPremium, BoardSelection, BoardSelectionItem
from app.core.redis_client import get_sync_redis

from .catalog import default_instruments
from .models import Instrument, Segment, Selection
from .store import SelectionConflict, _selection_instrument


_instruments = BoardInstrument.__table__
_selections = BoardSelection.__table__
_items = BoardSelectionItem.__table__
_cache = BoardCache.__table__
_premiums = BoardPremium.__table__


def _insert(db: Connection, table):
    return pg_insert(table) if db.dialect.name == "postgresql" else sqlite_insert(table)


@lru_cache(maxsize=1)
def _defaults() -> tuple[dict[Segment, list[Instrument]], dict[str, Instrument]]:
    defaults = default_instruments()
    return defaults, {item.key: item for items in defaults.values() for item in items}


def _save_instruments(db: Connection, items: Iterable[Instrument], *, overwrite: bool = False) -> None:
    payloads = {item.key: item.model_dump_json() for item in items}
    if not payloads:
        return
    query = _insert(db, _instruments).values([{"key": key, "payload": payloads[key]} for key in sorted(payloads)])
    if overwrite:
        query = query.on_conflict_do_update(index_elements=[_instruments.c.key], set_={"payload": query.excluded.payload})
    else:
        query = query.on_conflict_do_nothing(index_elements=[_instruments.c.key])
    db.execute(query)


def save_instruments(items: Iterable[Instrument]) -> None:
    with get_engine().begin() as db:
        _save_instruments(db, items, overwrite=True)


def get_instrument(key: str) -> Instrument | None:
    query = select(_instruments.c.payload).where(_instruments.c.key == key)
    with get_engine().begin() as db:
        payload = db.scalar(query)
        if payload is None and (item := _defaults()[1].get(key)) is not None:
            _save_instruments(db, [item])
            payload = db.scalar(query)
    return Instrument.model_validate_json(payload) if payload is not None else None


def list_instrument_keys() -> list[str]:
    with get_engine().begin() as db:
        keys = set(db.scalars(select(_instruments.c.key)))
        missing = _defaults()[1].keys() - keys
        _save_instruments(db, (_defaults()[1][key] for key in missing))
    return sorted(keys | missing)


def _write_items(db: Connection, user_id: str, segment: Segment, keys: list[str]) -> None:
    db.execute(delete(_items).where(_items.c.user_id == user_id, _items.c.segment == segment.value))
    if keys:
        db.execute(insert(_items), [
            {"user_id": user_id, "segment": segment.value, "instrument_key": key, "sort_order": order}
            for order, key in enumerate(keys)
        ])


def _initialize_segment(user_id: str, segment: Segment, defaults: list[Instrument]) -> None:
    with get_engine().begin() as db:
        # Claim initialization atomically. Concurrent first requests only seed once.
        query = _insert(db, _selections).values(user_id=user_id, segment=segment.value, revision=0, initialized=1)
        claim = query.on_conflict_do_update(
            index_elements=[_selections.c.user_id, _selections.c.segment],
            set_={"revision": 0, "initialized": 1},
            where=_selections.c.initialized == 0,
        ).returning(_selections.c.initialized)
        if db.scalar(claim) is None:
            return
        _save_instruments(db, defaults)
        _write_items(db, user_id, segment, [item.key for item in defaults])


def ensure_initialized(defaults: dict[Segment, list[Instrument]]) -> None:
    user_id = get_active_user_id()
    for segment in Segment:
        _initialize_segment(user_id, segment, defaults.get(segment, []))


def _read_selection(user_id: str, segment: Segment) -> Selection | None:
    # Read revision and ordered items in one statement, so both come from the same snapshot.
    source = _selections.outerjoin(
        _items, and_(_items.c.user_id == _selections.c.user_id, _items.c.segment == _selections.c.segment),
    ).outerjoin(_instruments, _instruments.c.key == _items.c.instrument_key)
    query = (
        select(_selections.c.revision, _instruments.c.payload)
        .select_from(source)
        .where(_selections.c.user_id == user_id, _selections.c.segment == segment.value, _selections.c.initialized == 1)
        .order_by(_items.c.sort_order)
    )
    with get_engine().connect() as db:
        rows = db.execute(query).all()
    if not rows:
        return None
    return Selection(segment=segment, revision=rows[0].revision, items=[
        Instrument.model_validate_json(row.payload) for row in rows if row.payload is not None
    ])


def get_selection(segment: Segment) -> Selection:
    user_id = get_active_user_id()
    selection = _read_selection(user_id, segment)
    if selection is None:
        _initialize_segment(user_id, segment, _defaults()[0].get(segment, []))
        selection = _read_selection(user_id, segment)
    if selection is None:
        raise RuntimeError("Unable to initialize board selection")
    return selection


def replace_selection(segment: Segment, keys: list[str], expected_revision: int) -> Selection:
    user_id = get_active_user_id()
    with get_engine().connect() as db:
        initialized = db.scalar(select(_selections.c.initialized).where(
            _selections.c.user_id == user_id, _selections.c.segment == segment.value,
        ))
    if not initialized:
        _initialize_segment(user_id, segment, _defaults()[0].get(segment, []))

    with get_engine().begin() as db:
        change_revision = (
            update(_selections)
            .where(_selections.c.user_id == user_id, _selections.c.segment == segment.value,
                   _selections.c.revision == expected_revision)
            .values(revision=_selections.c.revision + 1)
            .returning(_selections.c.revision)
        )
        revision = db.scalar(change_revision)
        if revision is None:
            raise SelectionConflict("selection revision conflict")

        payloads = dict(db.execute(select(_instruments.c.key, _instruments.c.payload).where(
            _instruments.c.key.in_(keys),
        )).all()) if keys else {}
        curated = _defaults()[1]
        missing = {key: curated[key] for key in keys if key not in payloads and key in curated}
        _save_instruments(db, missing.values())
        if missing:
            payloads.update(db.execute(select(_instruments.c.key, _instruments.c.payload).where(
                _instruments.c.key.in_(missing),
            )).all())
        instruments = [_selection_instrument(segment, payloads.get(key)) for key in keys]
        _write_items(db, user_id, segment, keys)
    return Selection(segment=segment, revision=revision, items=instruments)


_logger = logging.getLogger(__name__)


def _board_redis_key(key: str) -> str:
    return f"mkt:board:{key}"


def _board_redis_ttl(retain_until: str) -> int:
    try:
        parsed = datetime.fromisoformat(retain_until.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        remaining = int((parsed - datetime.now(timezone.utc)).total_seconds())
        return max(1, remaining)
    except ValueError:
        return 7 * 24 * 60 * 60


def _write_board_redis(key: str, data: dict, retain_until: str) -> None:
    try:
        redis = get_sync_redis()
        if redis is None:
            return
        redis.set(_board_redis_key(key), json.dumps(data, ensure_ascii=False), ex=_board_redis_ttl(retain_until))
    except Exception:
        _logger.warning("Redis L1 board cache write failed for key=%s", key)


def read_cache(key: str) -> dict | None:
    try:
        redis = get_sync_redis()
        if redis is not None:
            raw = redis.get(_board_redis_key(key))
            if raw is not None:
                text = raw.decode("utf-8", errors="ignore") if isinstance(raw, bytes) else str(raw)
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
    except Exception:
        _logger.warning("Redis L1 board cache read failed for key=%s", key)

    with get_engine().connect() as db:
        row = db.execute(select(_cache).where(_cache.c.cache_key == key)).one_or_none()
    if row is None:
        return None
    payload = json.loads(row.payload)
    payload["expires_at"], payload["retain_until"] = row.expires_at, row.retain_until
    _write_board_redis(key, payload, row.retain_until)
    return payload


def write_cache(key: str, payload: dict, expires_at: str, retain_until: str) -> None:
    fields = {"payload": json.dumps(payload, ensure_ascii=False), "expires_at": expires_at, "retain_until": retain_until}
    with get_engine().begin() as db:
        query = _insert(db, _cache).values(cache_key=key, **fields)
        db.execute(query.on_conflict_do_update(index_elements=[_cache.c.cache_key], set_=fields))
    cached_doc = {**payload, "expires_at": expires_at, "retain_until": retain_until}
    _write_board_redis(key, cached_doc, retain_until)


def upsert_premium(key: str, basis: str, trade_date: str, premium: str, is_final: bool) -> None:
    fields = {"premium": premium, "is_final": int(is_final)}
    with get_engine().begin() as db:
        query = _insert(db, _premiums).values(instrument_key=key, basis=basis, trade_date=trade_date, **fields)
        db.execute(query.on_conflict_do_update(index_elements=list(_premiums.primary_key.columns), set_=fields))


def read_premiums(key: str, basis: str, since: str) -> list[dict]:
    query = select(_premiums).where(
        _premiums.c.instrument_key == key, _premiums.c.basis == basis, _premiums.c.trade_date >= since,
    ).order_by(_premiums.c.trade_date)
    with get_engine().connect() as db:
        return [dict(row) for row in db.execute(query).mappings()]
