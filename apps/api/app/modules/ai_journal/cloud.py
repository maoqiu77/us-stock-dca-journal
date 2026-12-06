"""Transaction and confirmation primitives for the owner-scoped journal."""
from contextlib import contextmanager
from uuid import uuid4

from .store import fail, now_iso


@contextmanager
def cloud_transaction(*, serialize=False):
    from sqlalchemy import select

    from app.core.auth import get_active_user_id
    from app.core.db.engine import get_engine
    from app.core.db.models import User

    owner = get_active_user_id()
    with get_engine().begin() as db:
        if serialize:
            if db.dialect.name == 'sqlite':
                db.exec_driver_sql('BEGIN IMMEDIATE')
            else:
                # Serialize this owner's compare-and-write operations even when
                # the entity or operation receipt does not exist yet.
                db.execute(select(User.id).where(User.id == owner).with_for_update()).scalar_one()
        yield db, owner


def claim_turn(db, owner, request, payload, session_id, *, status='pending', error=''):
    """Claim a turn in a serialized owner transaction shared with AgentStore."""
    from sqlalchemy import or_, select

    from app.core.db.models import JournalSession, JournalSnapshot, JournalTurn

    snapshot = JournalSnapshot.__table__
    session = JournalSession.__table__
    turn = JournalTurn.__table__
    snapshot_id, operation_id = request.snapshot_id, request.idempotency_key
    if not db.execute(select(snapshot.c.id).where(snapshot.c.user_id == owner, snapshot.c.id == snapshot_id)).scalar():
        fail('snapshot_not_found', 404)
    if session_id and not db.execute(select(session.c.id).where(session.c.user_id == owner, session.c.id == session_id)).scalar():
        fail('session_not_found', 404)
    prior = db.execute(select(turn).where(turn.c.user_id == owner, or_(
        turn.c.idempotency_key == operation_id, turn.c.snapshot_id == snapshot_id,
    ))).mappings().all()
    if prior:
        if len(prior) != 1:
            fail('idempotency_conflict')
        existing = prior[0]
        if (existing['snapshot_id'] != snapshot_id or existing['idempotency_key'] != operation_id
                or (session_id and existing['session_id'] != session_id)):
            fail('idempotency_conflict')
        return existing['session_id'], existing['id'], False
    stamp = now_iso()
    if not session_id:
        session_id = uuid4().hex
        scope = payload['request']
        db.execute(session.insert().values(user_id=owner, id=session_id, title=scope['question'][:120],
                                           task_type=scope['task_type'], instrument_key=scope['instrument_key'],
                                           created_at=stamp))
    turn_id = uuid4().hex
    db.execute(turn.insert().values(user_id=owner, id=turn_id, session_id=session_id, snapshot_id=snapshot_id,
                                    idempotency_key=operation_id, status=status, error_code=error,
                                    created_at=stamp, updated_at=stamp))
    return session_id, turn_id, True


def save_snapshot(payload, fingerprint):
    from app.core.db.models import JournalSnapshot
    from .store import digest, encoded

    snapshot_id = uuid4().hex
    value = {**payload, 'id': snapshot_id}
    checksum = digest(value)
    with cloud_transaction() as (db, owner):
        db.execute(JournalSnapshot.__table__.insert().values(
            user_id=owner, id=snapshot_id, payload=encoded(value), digest=checksum,
            model_fingerprint=fingerprint, created_at=value['created_at'],
        ))
    return {**value, 'digest': checksum}


def snapshot(snapshot_id):
    import json
    from sqlalchemy import select
    from app.core.db.models import JournalSnapshot

    table = JournalSnapshot.__table__
    with cloud_transaction() as (db, owner):
        row = db.execute(select(table.c.payload, table.c.digest, table.c.model_fingerprint).where(
            table.c.user_id == owner, table.c.id == snapshot_id,
        )).one_or_none()
    if row is None:
        fail('snapshot_not_found', 404)
    return json.loads(row.payload), row.digest, row.model_fingerprint


def session_rows(session_id):
    from sqlalchemy import select
    from app.core.db.models import JournalSession, JournalTurn

    session = JournalSession.__table__
    turn = JournalTurn.__table__
    with cloud_transaction() as (db, owner):
        data = db.execute(select(session).where(session.c.user_id == owner, session.c.id == session_id)).mappings().one_or_none()
        if data is None:
            fail('session_not_found', 404)
        rows = db.execute(select(turn).where(turn.c.user_id == owner, turn.c.session_id == session_id).order_by(
            turn.c.created_at, turn.c.id,
        )).mappings().all()
    return public_row(data), [public_row(row) for row in rows]


def public_row(row):
    return {key: value for key, value in row.items() if key != 'user_id'} if row is not None else None


def find_turn(**criteria):
    from sqlalchemy import select
    from app.core.db.models import JournalTurn

    table = JournalTurn.__table__
    with cloud_transaction() as (db, owner):
        row = db.execute(select(table).where(table.c.user_id == owner).filter_by(**criteria)).mappings().one_or_none()
    return public_row(row)


def find_agent_run(turn_id):
    from sqlalchemy import select
    from app.core.db.models import JournalAgentRun

    with cloud_transaction() as (db, owner):
        return db.scalar(select(JournalAgentRun.id).where(JournalAgentRun.user_id == owner, JournalAgentRun.turn_id == turn_id))


def finish(turn_id, answer, error):
    from sqlalchemy import update
    from app.core.db.models import JournalTurn

    with cloud_transaction() as (db, owner):
        db.execute(update(JournalTurn).where(JournalTurn.user_id == owner, JournalTurn.id == turn_id).values(
            status='failed' if error else 'completed', answer=answer, error_code=error, updated_at=now_iso(),
        ))


def save_note(body, note_id, journal_date):
    from sqlalchemy import delete, func, select, update
    from app.core import database
    from app.core.db.models import JournalNote, JournalNoteDate, JournalNoteVersion

    note, dates, versions = (model.__table__ for model in (JournalNote, JournalNoteDate, JournalNoteVersion))
    stamp = now_iso()
    with cloud_transaction(serialize=True) as (db, owner):
        if note_id:
            changed = db.execute(update(note).where(note.c.user_id == owner, note.c.id == note_id,
                                                   note.c.deleted_at.is_(None)).values(body=body, updated_at=stamp))
            if changed.rowcount != 1:
                fail('note_not_found', 404)
        else:
            note_id = uuid4().hex
            db.execute(note.insert().values(user_id=owner, id=note_id, body=body, created_at=stamp, updated_at=stamp))
        if journal_date:
            statement = database.cloud_insert(db, dates).values(user_id=owner, note_id=note_id, journal_date=journal_date)
            db.execute(statement.on_conflict_do_update(index_elements=[dates.c.user_id, dates.c.note_id],
                                                       set_={'journal_date': journal_date}))
        else:
            db.execute(delete(dates).where(dates.c.user_id == owner, dates.c.note_id == note_id))
        version = db.scalar(select(func.coalesce(func.max(versions.c.version), 0) + 1).where(
            versions.c.user_id == owner, versions.c.note_id == note_id,
        ))
        db.execute(versions.insert().values(user_id=owner, note_id=note_id, version=version, body=body,
                                           recorded_at=stamp, journal_date=journal_date))
    return {'id': note_id}


def list_notes(note_id=None, *, active=True, limit=None):
    from sqlalchemy import and_, select
    from app.core.db.models import JournalNote, JournalNoteDate

    note, dates = JournalNote.__table__, JournalNoteDate.__table__
    with cloud_transaction() as (db, owner):
        query = select(note, dates.c.journal_date).outerjoin(dates, and_(
            dates.c.user_id == owner, dates.c.note_id == note.c.id,
        )).where(note.c.user_id == owner).order_by(note.c.created_at.desc())
        if active:
            query = query.where(note.c.deleted_at.is_(None))
        if note_id is not None:
            query = query.where(note.c.id == note_id)
        if limit is not None:
            query = query.limit(limit)
        return [public_row(row) for row in db.execute(query).mappings()]


def note_versions(note_id):
    from sqlalchemy import select
    from app.core.db.models import JournalNote, JournalNoteVersion

    note, versions = JournalNote.__table__, JournalNoteVersion.__table__
    with cloud_transaction() as (db, owner):
        query = select(versions).join(note, (note.c.user_id == owner) & (note.c.id == versions.c.note_id)).where(
            versions.c.user_id == owner, versions.c.note_id == note_id, note.c.deleted_at.is_(None),
        ).order_by(versions.c.version.desc())
        rows = db.execute(query).mappings().all()
        if not rows:
            fail('note_not_found', 404)
        return {'versions': [public_row(row) for row in rows]}


def delete_note(note_id):
    from sqlalchemy import delete, update
    from app.core.db.models import JournalNote, JournalNoteVersion

    with cloud_transaction(serialize=True) as (db, owner):
        changed = db.execute(update(JournalNote).where(JournalNote.user_id == owner, JournalNote.id == note_id,
                                                      JournalNote.deleted_at.is_(None)).values(deleted_at=now_iso()))
        if changed.rowcount != 1:
            fail('note_not_found', 404)
        db.execute(delete(JournalNoteVersion).where(JournalNoteVersion.user_id == owner, JournalNoteVersion.note_id == note_id))
    return {'id': note_id, 'deleted': True}


def context_history():
    from sqlalchemy import and_, select
    from app.core.db.models import JournalSnapshot, JournalTurn

    turn, snapshot = JournalTurn.__table__, JournalSnapshot.__table__
    with cloud_transaction() as (db, owner):
        return db.execute(select(turn.c.id, snapshot.c.payload).join(snapshot, and_(
            snapshot.c.user_id == owner, snapshot.c.id == turn.c.snapshot_id,
        )).where(turn.c.user_id == owner, turn.c.status == 'completed').order_by(turn.c.created_at.desc()).limit(200)).mappings().all()


def calendar_rows():
    from sqlalchemy import and_, select
    from app.core.db.models import AppState, JournalQuantLink, JournalSession, JournalSnapshot, JournalTurn, QuantRun

    turn, session, snap, link, run = (model.__table__ for model in (JournalTurn, JournalSession, JournalSnapshot, JournalQuantLink, QuantRun))
    with cloud_transaction() as (db, owner):
        sessions = db.execute(select(turn.c.id, turn.c.session_id, turn.c.status, turn.c.created_at,
                                     session.c.title, session.c.task_type, snap.c.payload).join(
            session, and_(session.c.user_id == owner, session.c.id == turn.c.session_id),
        ).outerjoin(snap, and_(snap.c.user_id == owner, snap.c.id == turn.c.snapshot_id)).where(
            turn.c.user_id == owner,
        ).order_by(turn.c.created_at.desc())).mappings().all()
        links = db.execute(select(link, run.c.status, run.c.ticker).outerjoin(
            run, and_(run.c.user_id == owner, run.c.id == link.c.run_id),
        ).where(link.c.user_id == owner).order_by(link.c.created_at.desc())).mappings().all()
        legacy = db.execute(select(AppState.payload).where(AppState.user_id == owner, AppState.key == 'ai_advice_v1')).mappings().one_or_none()
    notes = sorted(list_notes(), key=lambda row: (row['journal_date'] or row['created_at'], row['created_at']), reverse=True)
    return sessions, notes, links, legacy


def link_quant_run(run_id, session_id, question, symbols):
    from sqlalchemy import select
    from app.core.db.models import JournalQuantLink, JournalSession, QuantRun

    table = JournalQuantLink.__table__
    with cloud_transaction(serialize=True) as (db, owner):
        ticker = db.scalar(select(QuantRun.ticker).where(QuantRun.user_id == owner, QuantRun.id == run_id))
        if ticker is None:
            fail('quant_run_not_found', 404)
        if ticker not in symbols:
            fail('quant_instrument_mismatch', 422)
        if db.scalar(select(JournalSession.id).where(JournalSession.user_id == owner, JournalSession.id == session_id)) is None:
            fail('session_not_found', 404)
        current = db.scalar(select(table.c.session_id).where(table.c.user_id == owner, table.c.run_id == run_id))
        if current is not None and current != session_id:
            fail('quant_link_conflict')
        if current is None:
            db.execute(table.insert().values(user_id=owner, run_id=run_id, session_id=session_id, question=question, created_at=now_iso()))
