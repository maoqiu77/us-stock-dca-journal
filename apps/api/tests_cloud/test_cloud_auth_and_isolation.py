from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from io import StringIO
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from cryptography.fernet import Fernet
from sqlalchemy import inspect
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from app.core import auth, database
from app.core.db.engine import dispose_engines, get_engine
from app.core.db.models import CloudBase
from app.core.db.users import get_user

PROJECT = "stocklab-test"
USER_A = "account-a"
USER_B = "account-b"


def verifier(value: str) -> dict:
    if value in ("session-a", "session-b"):
        suffix = value[-1]
        return {"uid": f"account-{suffix}", "email": f"{suffix}@example.invalid", "aud": PROJECT}
    if value == "different-project":
        return {"uid": "account-a", "aud": "different-project"}
    raise ValueError("Synthetic invalid or expired identity")


class CloudApiTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.local_path = Path(tmp.name) / "existing-local.db"
        self.local_path.write_bytes(b"synthetic local sentinel")
        env = patch.dict("os.environ", {
            "APP_MODE": "cloud", "FIREBASE_PROJECT_ID": PROJECT,
            "ENCRYPTION_MASTER_KEY": Fernet.generate_key().decode(),
            "DATABASE_URL": f"sqlite:///{Path(tmp.name) / 'cloud.db'}",
        })
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(dispose_engines)
        path = patch.object(database, "DB_PATH", self.local_path)
        path.start()
        self.addCleanup(path.stop)
        auth.set_token_verifier(verifier)
        self.addCleanup(auth.set_token_verifier, None)
        with patch("app.modules.quant_analysis.manager.quant_analysis_manager.start") as quant_start, \
             patch("app.modules.ai_journal.agent.manager.journal_agent_manager.start") as agent_start:
            from app.main import app
            self.client = self.enterContext(TestClient(app))
            quant_start.assert_not_called()
            agent_start.assert_not_called()
        self.addCleanup(self.assert_local_untouched)

    def assert_local_untouched(self):
        self.assertEqual(self.local_path.read_bytes(), b"synthetic local sentinel")

    def request(self, method, url, account="a", **kwargs):
        headers = {"Authorization": f"Bearer session-{account}"} if account else {}
        return self.client.request(method, url, headers=headers, **kwargs)

    def test_mode_public_routes_and_auth(self):
        for url in ("/health", "/api/health", "/api/meta"):
            self.assertEqual(self.client.get(url).status_code, 200)
        self.assertTrue(self.client.get("/api/meta").json()["authRequired"])
        self.assertEqual(self.client.get("/api/me").status_code, 401)
        for token in ("invalid", "expired", "different-project"):
            self.assertEqual(self.client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).status_code, 401)
        for url in ("/api/watchlist", "/api/market-board/selection/us", "/api/ai-journal/notes/synthetic", "/api/ai-journal/user-records"):
            self.assertEqual(self.client.get(url).status_code, 401, url)
        self.assertIsNone(get_user(USER_A))
        self.assertEqual(self.request("GET", "/api/me").json()["id"], USER_A)
        self.assertEqual(get_user(USER_A)["email"], "a@example.invalid")
        self.assertEqual(self.request("GET", "/api/me", "b").json()["id"], USER_B)
        with self.assertRaises(RuntimeError):
            database.get_state_payload("trading_data_v1")

    def test_local_operations_and_unready_byok_are_disabled(self):
        local_only = [("GET", "/api/update/check"), ("GET", "/api/update/status"), ("POST", "/api/update/start"),
                      ("POST", "/api/local-backup")]
        byok = [("POST", "/api/ai-journal/agent-capabilities/test")]
        for routes, code in ((local_only, 403), (byok, 503)):
            for method, url in routes:
                with self.subTest(method=method, url=url):
                    args = {"json": {}} if method != "GET" else {}
                    self.assertEqual(self.request(method, url, account=None, **args).status_code, 401)
                    self.assertEqual(self.request(method, url, **args).status_code, code)
        payload = {"ticker": "QQQ", "analysisDate": "2025-12-10", "mode": "quick", "analysts": ["technical"]}
        self.assertEqual(self.request("POST", "/api/quant-analysis/runs", json=payload).status_code, 400)
        fixture_value = "synthetic-setting-value"
        self.assertEqual(self.request("PUT", "/api/ai-settings", json={"apiKey": fixture_value}).status_code, 400)
        self.assertEqual(self.request("PUT", "/api/research-settings", json={"fredApiKey": fixture_value}).status_code, 200)
        with auth.use_user(auth.CurrentUser(USER_A, "")):
            self.assertIsNone(database.get_state_payload("ai_settings_v1"))
            self.assertIsNone(database.get_state_payload("research_settings_v1"))

    def test_ledger_receipts_and_watchlists_are_isolated(self):
        path = "/api/trading-state"
        first = self.request("GET", path).json()
        second = self.request("GET", path, "b").json()
        self.assertNotEqual(first["revision"], second["revision"])
        original = deepcopy(second["state"])
        first["state"]["account"]["totalAssets"] = 501.0
        first["state"]["stockPool"] = ["NVDA"]
        first["state"]["positions"] = []
        first["state"]["trades"] = []
        operation = {"state": first["state"], "expectedRevision": first["revision"], "operationId": "same-operation"}
        a = self.request("PUT", path, json=operation)
        self.assertEqual(a.status_code, 200, a.text)
        self.assertEqual(self.request("GET", path, "b").json()["state"], original)
        self.assertEqual(self.request("PUT", path, "b", json=operation).status_code, 409)
        self.assertEqual(self.request("GET", path + "/receipts/same-operation", "b").json()["status"], "unknown")
        self.assertEqual(self.request("GET", path + "/receipts/same-operation").json()["status"], "committed")
        self.assertEqual([item["ticker"] for item in self.request("GET", "/api/watchlist").json()["items"]], ["NVDA"])
        self.assertNotIn("NVDA", [item["ticker"] for item in self.request("GET", "/api/watchlist", "b").json()["items"]])
        self.assertEqual(self.request("PUT", path, "b", json={**operation, "state": original, "expectedRevision": second["revision"]}).status_code, 200)

    def test_concurrent_writes_keep_revision_consistent(self):
        path = "/api/trading-state"
        start = self.request("GET", path).json()

        def send(value):
            candidate = deepcopy(start["state"])
            candidate["account"]["totalAssets"] = value
            payload = {"state": candidate, "expectedRevision": start["revision"], "operationId": f"op-{value}"}
            return self.request("PUT", path, json=payload).status_code

        with ThreadPoolExecutor(2) as workers:
            self.assertEqual(sorted(workers.map(send, (501, 502))), [200, 409])

    def test_records_notes_and_calendar_are_isolated(self):
        path = "/api/ai-journal/notes"
        note = self.request("POST", path, json={"body": "private note from account A", "journal_date": "2025-12-15"})
        self.assertEqual(note.status_code, 200, note.text)
        note_url = path + "/" + note.json()["id"]
        self.assertEqual(self.request("GET", note_url).json()["body"], "private note from account A")
        self.assertEqual(self.request("GET", note_url, "b").status_code, 404)
        self.assertEqual(self.request("GET", note_url + "/versions", "b").status_code, 404)
        self.assertEqual(self.request("PUT", note_url, "b", json={"body": "independent update"}).status_code, 404)
        self.assertEqual(self.request("DELETE", note_url, "b", json={"confirmed": True}).status_code, 404)
        for url in ("/api/ai-journal/calendar", "/api/ai-journal/context-options"):
            with self.subTest(url=url):
                self.assertIn("private note from account A", self.request("GET", url).text)
                self.assertNotIn("private note from account A", self.request("GET", url, "b").text)
        record_path = "/api/ai-journal/user-records/synthetic-record"
        payload = {"operation_id": "operation-synthetic", "expected_version": 0, "confirmed": True,
                   "kind": "user_decision", "scope": "A", "reason": "private record from account A"}
        a = self.request("PUT", record_path, json=payload)
        self.assertEqual(a.status_code, 200, a.text)
        self.assertEqual(self.request("GET", record_path, "b").status_code, 404)
        self.assertNotIn("private record from account A", self.request("GET", "/api/ai-journal/user-records", "b").text)
        b = self.request("PUT", record_path, "b", json={**payload, "reason": "account B record"})
        self.assertEqual(b.status_code, 200, b.text)
        self.assertIn("private record from account A", self.request("GET", record_path).text)

    def test_quant_and_journal_jobs_are_isolated(self):
        from types import SimpleNamespace
        from app.modules.ai_journal.agent.store import AgentStore
        from app.modules.ai_journal.store import JournalStore, now_iso
        from app.modules.market_board.router import _store as board_store
        from app.modules.quant_analysis.store import create_analysis_run, upsert_analysis_step

        self.request('GET', '/api/me')
        self.request('GET', '/api/me', 'b')
        journal = JournalStore()
        with auth.use_user(auth.CurrentUser(USER_A, '')):
            quant = create_analysis_run(ticker='QQQ', requested_date='2025-01-01', effective_date='2025-01-01',
                                        mode='quick', analysts=['technical'], reflection_enabled=False, input_signature='same-input')
            upsert_analysis_step(quant['id'], step_key='technical', sequence=1, role='technical', status='completed')
            snap = journal.save_snapshot({'request': {'question': 'A journal question', 'task_type': 'conversation',
                                         'instrument_key': None, 'engine': 'agent'}, 'private_context': {}, 'created_at': now_iso()}, 'test-model')
            created = AgentStore(journal).create(SimpleNamespace(snapshot_id=snap['id'], idempotency_key='shared-op'), snap, 'test-model', None)
            board_store.write_cache('shared-fixture', {'quote': 100}, now_iso(), now_iso())
            instruments = board_store.list_instrument_keys()
        with auth.use_user(auth.CurrentUser(USER_B, '')):
            self.assertEqual(board_store.list_instrument_keys(), instruments)
            self.assertTrue(instruments)
            self.assertEqual(board_store.read_cache('shared-fixture')['quote'], 100)
            with self.assertRaises(KeyError):
                upsert_analysis_step(quant['id'], step_key='technical', sequence=1, role='technical', status='failed')
        quant_path = '/api/quant-analysis/runs'
        self.assertEqual(self.request('GET', quant_path, 'b').json(), {'items': []})
        self.assertEqual(self.request('GET', quant_path).json()['items'][0]['steps'][0]['status'], 'completed')
        quant_url = quant_path + '/' + quant['id']
        for method, url in [('GET', quant_url), ('DELETE', quant_url), ('POST', quant_url + '/cancel')]:
            self.assertEqual(self.request(method, url, 'b').status_code, 404)
        root = '/api/ai-journal'
        session_url = root + '/sessions/' + created['session_id']
        snap_url = root + '/snapshots/' + snap['id'] + '/session'
        run_url = root + '/runs/' + created['run_id']
        for url in (session_url, snap_url, run_url, run_url + '/sources'):
            self.assertEqual(self.request('GET', url).status_code, 200, url)
            self.assertEqual(self.request('GET', url, 'b').status_code, 404, url)
        self.assertEqual(self.request('POST', run_url + '/cancel', 'b').status_code, 404)
        self.assertEqual(self.request('POST', run_url + '/cancel').json()['status'], 'cancelled')

    def test_per_user_export_csv_import_board_and_draft(self):
        self.request("GET", "/api/me", "b")
        csv_data = 'id,date,ticker,action,shares,unitPrice,amount,note\nfixture-trade,2025-01-01,QQQ,买入,1,250,250,account A trade\n'
        import_path = "/api/user-data/import"
        result = self.request("POST", import_path, json={"format": "trades-csv-v1", "csvText": csv_data})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.request("POST", import_path, json={"format": "trades-csv-v1", "csvText": "invalid"}).status_code, 422)
        export_path = "/api/user-data/export"
        self.assertIn("account A trade", self.request("GET", export_path + "?format=csv").text)
        self.assertNotIn("account A trade", self.request("GET", export_path + "?format=csv", "b").text)
        path = "/api/market-board/selection/us"
        original_b = self.request("GET", path, "b").json()
        original_a = self.request("GET", path).json()
        cleared = self.request("PUT", path, json={"keys": [], "expected_revision": original_a["revision"]})
        self.assertEqual(cleared.status_code, 200, cleared.text)
        self.assertEqual(self.request("GET", path, "b").json(), original_b)
        with patch("app.modules.ai_advice.get_signal_rows", return_value=[]):
            self.assertEqual(self.request("POST", "/api/ai-advice/draft", json={"brief": "account A advice"}).status_code, 200)
        self.assertIn("account A advice", self.request("GET", "/api/ai-advice").text)
        self.assertNotIn("account A advice", self.request("GET", "/api/ai-advice", "b").text)
        exported = self.request("GET", export_path)
        self.assertEqual(exported.status_code, 200, exported.text)
        self.assertEqual(exported.json()["user"]["id"], USER_A)
        self.assertNotIn("apiKey", exported.text)
        self.assertNotIn("account A trade", self.request("GET", export_path, "b").text)
        payload = {"format": exported.json()["format"], "tradingState": exported.json()["tradingState"]}
        self.assertEqual(self.request("POST", import_path, json=payload).status_code, 200)


class CloudSchemaTest(TestCase):
    def test_alembic_idempotency_and_postgresql_compilation(self):
        with TemporaryDirectory() as directory:
            url = f"sqlite:///{Path(directory) / 'migration.db'}"
            conf = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
            with patch.dict("os.environ", {"DATABASE_URL": url}):
                command.upgrade(conf, "0001_initial_cloud_schema")
                self.assertFalse(inspect(get_engine(url)).has_table("user_ai_providers"))
                self.assertNotIn("estimated_calls", {col['name'] for col in inspect(get_engine(url)).get_columns('quant_analysis_runs')})
                command.upgrade(conf, "0002_cloud_byok_tables")
                self.assertFalse(inspect(get_engine(url)).has_table("market_data_cache"))
                command.upgrade(conf, "head")
                command.downgrade(conf, "0002_cloud_byok_tables")
                self.assertFalse(inspect(get_engine(url)).has_table("market_data_cache"))
                command.downgrade(conf, "0001_initial_cloud_schema")
                self.assertFalse(inspect(get_engine(url)).has_table("user_ai_routing"))
                command.upgrade(conf, "head")
                command.upgrade(conf, "head")
                inspector = inspect(get_engine(url))
                self.assertEqual(set(inspector.get_table_names()), set(CloudBase.metadata.tables) | {"alembic_version"})
                for table in CloudBase.metadata.sorted_tables:
                    CreateTable(table).compile(dialect=postgresql.dialect())
                    for index in table.indexes:
                        CreateIndex(index).compile(dialect=postgresql.dialect())
                    if "user_id" in table.c:
                        columns = {column["name"]: column for column in inspector.get_columns(table.name)}
                        self.assertFalse(columns["user_id"]["nullable"])
            dispose_engines()


    def test_postgresql_offline_migration_has_no_duplicate_stage_three_columns(self):
        sql = StringIO()
        conf = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"), output_buffer=sql)
        with patch.dict('os.environ', DATABASE_URL='postgresql+psycopg://fixture.example.invalid/fixture'):
            command.upgrade(conf, 'head', sql=True)
        script = sql.getvalue()
        self.assertIn('CREATE TABLE market_data_cache', script)
        for column in ('estimated_calls', 'actual_calls', 'execution_generation', 'lease_token', 'lease_expires_at'):
            self.assertEqual(script.count(f'ADD COLUMN {column}'), 1)
            self.assertNotIn(column, script.split('CREATE TABLE quant_analysis_runs (', 1)[1].split(');', 1)[0])
