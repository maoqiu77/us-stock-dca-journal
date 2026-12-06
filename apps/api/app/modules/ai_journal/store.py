from __future__ import annotations

import json
import hashlib
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException
from app.core import database


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def fail(code, status=409):
    raise HTTPException(status_code=status, detail={'code': code})


class JournalStore:
    def connect(self):
        return database.connect()

    def save_snapshot(self, payload, fingerprint):
        if database.use_cloud_db():
            from . import cloud

            return cloud.save_snapshot(payload, fingerprint)
        snapshot_id = uuid4().hex
        value = {**payload, 'id': snapshot_id}
        checksum = digest(value)
        with self.connect() as db:
            db.execute('insert into ai_journal_snapshots values (?,?,?,?,?)', (snapshot_id, encoded(value), checksum, fingerprint, value['created_at']))
        return {**value, 'digest': checksum}

    def snapshot(self, snapshot_id):
        if database.use_cloud_db():
            from . import cloud

            return cloud.snapshot(snapshot_id)
        with self.connect() as db:
            row = db.execute('select * from ai_journal_snapshots where id=?', (snapshot_id,)).fetchone()
        if not row:
            fail('snapshot_not_found', 404)
        return json.loads(row['payload']), row['digest'], row['model_fingerprint']

    def session(self, session_id):
        if database.use_cloud_db():
            from .cloud import session_rows

            result, turns = session_rows(session_id)
        else:
            with self.connect() as db:
                session = db.execute('select * from ai_journal_sessions where id=?', (session_id,)).fetchone()
                turns = db.execute('select * from ai_journal_turns where session_id=? order by created_at,id', (session_id,)).fetchall()
            if not session:
                fail('session_not_found', 404)
            result = dict(session)
        result['turns'] = []
        for row in turns:
            turn = dict(row)
            payload, checksum, _ = self.snapshot(turn['snapshot_id'])
            turn['snapshot'] = {**payload, 'digest': checksum}
            if payload['request'].get('engine') == 'agent':
                from .agent.store import AgentStore
                run_id = self._agent_run_id(turn['id'])
                turn['engine'] = 'agent'
                turn['run_id'] = run_id
                turn['run'] = AgentStore(self).get(run_id) if run_id else None
            turn['deleted_note_ids'] = [
                note['id'] for note in payload['private_context'].get('notes', [])
                if not self.get_active_note(note['id'])
            ]
            if payload['request'].get('engine', 'llm') == 'llm' and turn['status'] == 'pending' and (datetime.now(timezone.utc) - datetime.fromisoformat(turn['updated_at'])).total_seconds() > 600:
                turn['status'], turn['error_code'] = 'failed', 'interrupted_repreview'
            result['turns'].append(turn)
        return result

    def session_for_snapshot(self, snapshot_id):
        if database.use_cloud_db():
            from . import cloud

            row = cloud.find_turn(snapshot_id=snapshot_id)
            if not row:
                fail('confirmation_not_found', 404)
            return self.session(row['session_id'])
        with self.connect() as db:
            row = db.execute('select session_id from ai_journal_turns where snapshot_id=?', (snapshot_id,)).fetchone()
        if not row:
            fail('confirmation_not_found', 404)
        return self.session(row['session_id'])

    def claim(self, request, payload, session_id):
        if database.use_cloud_db():
            from . import cloud

            with cloud.cloud_transaction(serialize=True) as (db, owner):
                return cloud.claim_turn(db, owner, request, payload, session_id)
        stamp = now_iso()
        with self.connect() as db:
            db.execute('begin immediate')
            existing = db.execute('select * from ai_journal_turns where idempotency_key=? or snapshot_id=?', (request.idempotency_key, request.snapshot_id)).fetchone()
            if existing:
                if existing['snapshot_id'] != request.snapshot_id or existing['idempotency_key'] != request.idempotency_key or (session_id and existing['session_id'] != session_id):
                    fail('idempotency_conflict')
                return existing['session_id'], existing['id'], False
            if session_id:
                if not db.execute('select id from ai_journal_sessions where id=?', (session_id,)).fetchone():
                    fail('session_not_found', 404)
            else:
                session_id = uuid4().hex
                scope = payload['request']
                db.execute('insert into ai_journal_sessions values (?,?,?,?,?)', (session_id, scope['question'][:120], scope['task_type'], scope['instrument_key'], stamp))
            turn_id = uuid4().hex
            db.execute("insert into ai_journal_turns (id,session_id,snapshot_id,idempotency_key,status,created_at,updated_at) values (?,?,?,?,'pending',?,?)", (turn_id, session_id, request.snapshot_id, request.idempotency_key, stamp, stamp))
        return session_id, turn_id, True

    def finish(self, turn_id, answer='', error=''):
        if database.use_cloud_db():
            from . import cloud

            return cloud.finish(turn_id, answer, error)
        with self.connect() as db:
            db.execute('update ai_journal_turns set status=?,answer=?,error_code=?,updated_at=? where id=?', ('failed' if error else 'completed', answer, error, now_iso(), turn_id))

    def save_note(self, body, note_id=None, journal_date=None):
        if database.use_cloud_db():
            from . import cloud

            return cloud.save_note(body, note_id, journal_date)
        stamp = now_iso()
        with self.connect() as db:
            db.execute('begin immediate')
            if note_id:
                if db.execute('update ai_journal_notes set body=?,updated_at=? where id=? and deleted_at is null', (body, stamp, note_id)).rowcount != 1:
                    fail('note_not_found', 404)
            else:
                note_id = uuid4().hex
                db.execute('insert into ai_journal_notes values (?,?,?,?,null)', (note_id, body, stamp, stamp))
            if journal_date:
                db.execute('insert into ai_journal_note_dates(note_id,journal_date) values (?,?) on conflict(note_id) do update set journal_date=excluded.journal_date', (note_id, journal_date))
            else:
                db.execute('delete from ai_journal_note_dates where note_id=?', (note_id,))
            version = db.execute('select coalesce(max(version),0)+1 from ai_journal_note_versions where note_id=?', (note_id,)).fetchone()[0]
            db.execute('insert into ai_journal_note_versions values (?,?,?,?,?)', (note_id, version, body, stamp, journal_date))
        return {'id': note_id}

    def note_versions(self, note_id):
        if database.use_cloud_db():
            from . import cloud

            return cloud.note_versions(note_id)
        with self.connect() as db:
            if not db.execute('select id from ai_journal_notes where id=? and deleted_at is null', (note_id,)).fetchone():
                fail('note_not_found', 404)
            return {'versions': [dict(row) for row in db.execute('select * from ai_journal_note_versions where note_id=? order by version desc', (note_id,))]}

    def delete_note(self, note_id):
        if database.use_cloud_db():
            from . import cloud

            return cloud.delete_note(note_id)
        with self.connect() as db:
            if db.execute('update ai_journal_notes set deleted_at=? where id=? and deleted_at is null', (now_iso(), note_id)).rowcount != 1:
                fail('note_not_found', 404)
            # Same U04 policy: frozen evidence is retained, live original revisions are inaccessible.
            db.execute('delete from ai_journal_note_versions where note_id=?', (note_id,))
        return {'id': note_id, 'deleted': True}


    def _agent_run_id(self, turn_id):
        if database.use_cloud_db():
            from .cloud import find_agent_run

            return find_agent_run(turn_id)
        with self.connect() as db:
            row = db.execute('select id from ai_journal_agent_runs where turn_id=?', (turn_id,)).fetchone()
        return row['id'] if row else None

    def get_active_note(self, note_id):
        if database.use_cloud_db():
            from .cloud import list_notes

            rows = list_notes(note_id)
            if not rows:
                return None
            row = rows[0]
            row.pop('journal_date', None)
            return row
        with self.connect() as db:
            row = db.execute('select * from ai_journal_notes where id=? and deleted_at is null', (note_id,)).fetchone()
        return dict(row) if row else None

    def list_active_notes(self, limit=None):
        if database.use_cloud_db():
            from .cloud import list_notes

            return list_notes(limit=limit)
        query = 'select n.*,d.journal_date from ai_journal_notes n left join ai_journal_note_dates d on d.note_id=n.id where n.deleted_at is null order by n.created_at desc'
        with self.connect() as db:
            return [dict(row) for row in db.execute(query if limit is None else query + ' limit ?', () if limit is None else (limit,))]

    def get_completed_turn(self, turn_id):
        if database.use_cloud_db():
            from .cloud import find_turn

            return find_turn(id=turn_id, status='completed')
        with self.connect() as db:
            return db.execute("select id,snapshot_id,answer from ai_journal_turns where id=? and status='completed'", (turn_id,)).fetchone()

    def get_operation_turn(self, operation_id):
        if database.use_cloud_db():
            from .cloud import find_turn

            return find_turn(idempotency_key=operation_id)
        with self.connect() as db:
            return db.execute('select * from ai_journal_turns where idempotency_key=?', (operation_id,)).fetchone()

    def context_options_data(self):
        if database.use_cloud_db():
            from .cloud import context_history

            history = context_history()
        else:
            with self.connect() as db:
                history = db.execute("select t.id,s.payload from ai_journal_turns t join ai_journal_snapshots s on s.id=t.snapshot_id where t.status='completed' order by t.created_at desc limit 200").fetchall()
        notes = [{'id': row['id'], 'label': row['body'][:80], 'length': len(row['body'])} for row in self.list_active_notes(limit=200)]
        return notes, [{'id': row['id'], 'label': json.loads(row['payload'])['request']['question'][:100]} for row in history]

    def calendar_rows(self):
        if database.use_cloud_db():
            from .cloud import calendar_rows

            return calendar_rows()
        with self.connect() as db:
            return (
                db.execute('select t.id,t.session_id,t.status,t.created_at,s.title,s.task_type,p.payload from ai_journal_turns t join ai_journal_sessions s on s.id=t.session_id left join ai_journal_snapshots p on p.id=t.snapshot_id order by t.created_at desc').fetchall(),
                db.execute('select n.*,d.journal_date from ai_journal_notes n left join ai_journal_note_dates d on d.note_id=n.id where n.deleted_at is null order by coalesce(d.journal_date, n.created_at) desc, n.created_at desc').fetchall(),
                db.execute('select l.*,r.status,r.ticker from ai_journal_quant_links l left join quant_analysis_runs r on r.id=l.run_id order by l.created_at desc').fetchall(),
                db.execute("select payload from app_state where key='ai_advice_v1'").fetchone(),
            )

    def link_quant_run(self, run_id, session_id, question, symbols):
        if database.use_cloud_db():
            from .cloud import link_quant_run

            return link_quant_run(run_id, session_id, question, symbols)
        with self.connect() as db:
            run = db.execute('select ticker,status from quant_analysis_runs where id=?', (run_id,)).fetchone()
            if not run:
                fail('quant_run_not_found', 404)
            if run['ticker'] not in symbols:
                fail('quant_instrument_mismatch', 422)
            existing = db.execute('select session_id from ai_journal_quant_links where run_id=?', (run_id,)).fetchone()
            if existing and existing['session_id'] != session_id:
                fail('quant_link_conflict')
            db.execute('insert or ignore into ai_journal_quant_links values (?,?,?,?)', (run_id, session_id, question, now_iso()))
