"""Cloud journal jobs. A request can only address its own run and evidence."""
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

from sqlalchemy import delete, func, select, update

from app.core import database
from app.core.db.engine import get_engine
from app.core.db.models import JournalAgentCapability, JournalAgentEvent, JournalAgentRun, JournalAgentSource, JournalTurn
from ..cloud import claim_turn, cloud_transaction, public_row
from ..store import encoded, fail, now_iso
from .capabilities import ModelCapability
from .contracts import RunResponse, ToolEvent
from .runtime import AccessRevoked

RUN = JournalAgentRun.__table__
TURN = JournalTurn.__table__
SOURCE = JournalAgentSource.__table__
EVENT = JournalAgentEvent.__table__
CAPABILITY = JournalAgentCapability.__table__
ACTIVE = ('queued', 'running', 'cancel_requested')


def _run(db, owner, run_id):
    row = db.execute(select(RUN).where(RUN.c.user_id == owner, RUN.c.id == run_id)).mappings().one_or_none()
    if row is None:
        fail('agent_run_not_found', 404)
    return row


def _children(table, owner, run_id):
    return (table.c.user_id == owner, table.c.run_id == run_id)


def _change(db, owner, run_id, values, *conditions):
    return db.execute(update(RUN).where(RUN.c.user_id == owner, RUN.c.id == run_id, *conditions).values(**values)).rowcount == 1


def _change_turn(db, owner, turn_id, **values):
    db.execute(update(TURN).where(TURN.c.user_id == owner, TURN.c.id == turn_id).values(**values))


def create(request, snapshot, fingerprint, session_id, *, disabled=False):
    error = 'agent_execution_not_ready' if disabled else ''
    with cloud_transaction(serialize=True) as (db, owner):
        session_id, turn_id, claimed = claim_turn(db, owner, request, snapshot, session_id,
                                                  status='failed' if disabled else 'pending', error=error)
        if not claimed:
            run_id = db.scalar(select(RUN.c.id).where(RUN.c.user_id == owner, RUN.c.turn_id == turn_id))
            if run_id is None:
                fail('agent_run_missing')
        else:
            run_id, stamp = uuid4().hex, now_iso()
            db.execute(RUN.insert().values(user_id=owner, id=run_id, turn_id=turn_id,
                                           snapshot_id=request.snapshot_id, engine_version='2', model_fingerprint=fingerprint,
                                           status='failed' if disabled else 'queued', error_code=error, created_at=stamp, updated_at=stamp))
        return {'session_id': session_id, 'run_id': run_id}


def get(run_id):
    with cloud_transaction() as (db, owner):
        row = public_row(_run(db, owner, run_id))
        row.pop('lease_token')
        row.pop('lease_expires_at')
        result, usage = row.pop('result_json'), row.pop('usage_json')
        row['result'] = json.loads(result) if result else None
        row['usage'] = json.loads(usage) if usage else None
        row['events'] = [json.loads(value) for value in db.scalars(select(EVENT.c.event_json).where(
            *_children(EVENT, owner, run_id),
        ).order_by(EVENT.c.seq))]
        row['source_count'] = db.scalar(select(func.count()).select_from(SOURCE).where(*_children(SOURCE, owner, run_id)))
    return RunResponse.model_validate(row).model_dump(mode='json')


def sources(journal, run_id):
    with cloud_transaction() as (db, owner):
        _run(db, owner, run_id)
        items = [json.loads(value) for value in db.scalars(select(SOURCE.c.payload_json).where(
            *_children(SOURCE, owner, run_id),
        ).order_by(SOURCE.c.source_id))]
    for item in items:
        if item['kind'] == 'note':
            current = journal.get_active_note(item['payload'].get('id'))
            item['original_deleted'] = not current
            item['original_changed'] = bool(current and (current['body'] != item['payload'].get('body') or
                                                         current['updated_at'] != item['payload'].get('updated_at')))
    return items


def claim_queued(run_id, lease_seconds):
    token, stamp = uuid4().hex, now_iso()
    expiry = (datetime.now(timezone.utc) + timedelta(seconds=lease_seconds)).isoformat()
    with cloud_transaction(serialize=True) as (db, owner):
        row = _run(db, owner, run_id)
        session_id = db.scalar(select(TURN.c.session_id).where(TURN.c.user_id == owner, TURN.c.id == row['turn_id']))
        active = db.execute(select(TURN.c.session_id).join(RUN, (RUN.c.user_id == owner) & (RUN.c.turn_id == TURN.c.id)).where(
            TURN.c.user_id == owner, RUN.c.status.in_(('running', 'cancel_requested')),
        )).scalars().all()
        if len(active) >= 2 or session_id in active:
            return None
        changed = _change(db, owner, run_id, dict(status='running', lease_token=token, lease_expires_at=expiry, updated_at=stamp),
                          RUN.c.status == 'queued', RUN.c.cancel_requested == 0)
        return token if changed else None


def cancel(run_id):
    stamp = now_iso()
    with cloud_transaction(serialize=True) as (db, owner):
        row = _run(db, owner, run_id)
        if _change(db, owner, run_id, dict(status='cancelled', cancel_requested=1, lease_token=None, updated_at=stamp),
                   RUN.c.status.in_(ACTIVE)):
            _change_turn(db, owner, row['turn_id'], status='failed', error_code='agent_cancelled', updated_at=stamp)
    return get(run_id)


def _lease(token, stamp):
    return (RUN.c.lease_token == token, RUN.c.status == 'running', RUN.c.cancel_requested == 0, RUN.c.lease_expires_at > stamp)


def assert_owned(run_id, token):
    with cloud_transaction() as (db, owner):
        allowed = db.scalar(select(RUN.c.id).where(RUN.c.user_id == owner, RUN.c.id == run_id, *_lease(token, now_iso())))
    if not allowed:
        raise AccessRevoked('stale_or_cancelled_worker')


def _write_evidence(db, owner, run_id, events, sources, stamp):
    for seq, event in enumerate(events):
        query = database.cloud_insert(db, EVENT).values(user_id=owner, run_id=run_id, seq=seq,
                                                       event_json=ToolEvent.model_validate(event).model_dump_json(), created_at=stamp)
        db.execute(query.on_conflict_do_nothing(index_elements=[EVENT.c.user_id, EVENT.c.run_id, EVENT.c.seq]))
    for source in sources:
        query = database.cloud_insert(db, SOURCE).values(user_id=owner, run_id=run_id, source_id=source.id, payload_json=source.model_dump_json())
        db.execute(query.on_conflict_do_nothing(index_elements=[SOURCE.c.user_id, SOURCE.c.run_id, SOURCE.c.source_id]))


def finish(run_id, token, report, answer, sources, events, usage):
    stamp = now_iso()
    with cloud_transaction() as (db, owner):
        row = _run(db, owner, run_id)
        if not _change(db, owner, run_id, dict(status='succeeded', result_json=report.model_dump_json(),
                                               usage_json=encoded(usage), updated_at=stamp), *_lease(token, stamp)):
            fail('stale_or_cancelled_worker')
        _change_turn(db, owner, row['turn_id'], status='completed', answer=answer, error_code='', updated_at=stamp)
        db.execute(delete(SOURCE).where(*_children(SOURCE, owner, run_id)))
        db.execute(delete(EVENT).where(*_children(EVENT, owner, run_id)))
        _write_evidence(db, owner, run_id, events, sources, stamp)


def progress(run_id, token, usage, events, sources):
    stamp = now_iso()
    with cloud_transaction() as (db, owner):
        if not _change(db, owner, run_id, dict(usage_json=encoded(usage), updated_at=stamp), *_lease(token, stamp)):
            raise AccessRevoked('stale_or_cancelled_worker')
        _write_evidence(db, owner, run_id, events, sources, stamp)


def terminate(run_id, token, status, error_code, usage):
    stamp = now_iso()
    with cloud_transaction() as (db, owner):
        values = dict(status=status, error_code=error_code, lease_token=None, updated_at=stamp)
        if usage is not None:
            values['usage_json'] = encoded(usage)
        row = _run(db, owner, run_id)
        if not _change(db, owner, run_id, values, RUN.c.lease_token == token, RUN.c.status == 'running'):
            return False
        _change_turn(db, owner, row['turn_id'], status='failed', error_code=error_code, updated_at=stamp)
        return True


def queued():
    """Internal scheduler only: return owner/run pairs, never private payloads."""
    with get_engine().connect() as db:
        return [tuple(row) for row in db.execute(select(RUN.c.id, RUN.c.user_id).where(RUN.c.status == 'queued').order_by(
            RUN.c.created_at, RUN.c.id,
        ).limit(20))]


def recover_expired():
    stamp = now_iso()
    condition = RUN.c.status.in_(('running', 'cancel_requested')) & (RUN.c.lease_expires_at <= stamp)
    with get_engine().begin() as db:
        rows = db.execute(select(RUN.c.user_id, RUN.c.id, RUN.c.turn_id).where(condition)).all()
        recovered = 0
        for owner, run_id, turn_id in rows:
            if _change(db, owner, run_id, dict(status='outcome_unknown', error_code='interrupted_outcome_unknown',
                                              lease_token=None, updated_at=stamp), condition):
                _change_turn(db, owner, turn_id, status='failed', error_code='interrupted_outcome_unknown', updated_at=stamp)
                recovered += 1
        return recovered


def save_capability(checked):
    stamp = now_iso()
    with cloud_transaction() as (db, owner):
        values = dict(payload_json=checked.model_dump_json(), updated_at=stamp)
        query = database.cloud_insert(db, CAPABILITY).values(user_id=owner, model_fingerprint=checked.model_fingerprint, **values)
        db.execute(query.on_conflict_do_update(index_elements=[CAPABILITY.c.user_id, CAPABILITY.c.model_fingerprint], set_=values))


def capability(fingerprint, endpoint):
    with cloud_transaction() as (db, owner):
        raw = db.scalar(select(CAPABILITY.c.payload_json).where(CAPABILITY.c.user_id == owner,
                                                                CAPABILITY.c.model_fingerprint == fingerprint))
    return ModelCapability.model_validate_json(raw) if raw else ModelCapability(model_fingerprint=fingerprint, endpoint=endpoint)
