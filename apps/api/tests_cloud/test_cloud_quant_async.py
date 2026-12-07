import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Lock, get_ident
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from arq.connections import ArqRedis
from arq.worker import Worker
from cryptography.fernet import Fernet
import fakeredis
import fakeredis.aioredis
from fastapi.testclient import TestClient
import httpx
from sqlalchemy import update

import test_cloud_auth_and_isolation as baseline
from test_cloud_byok_security import dns
from app.core import auth, database, redis_client
from app.core.db.engine import dispose_engines, get_engine
from app.core.db.models import QuantRun
from app.modules.cloud_byok import runtime
from app.modules.quant_analysis.queue import cancel_flag_key
from app.modules.quant_analysis.store import (
    LeaseRevokedError,
    claim_analysis_run,
    expire_stale_quant_runs,
    fenced_update_analysis_run,
    fenced_upsert_analysis_step,
    finish_canceled_analysis_run,
)
from app.services.llm.client import LLMGateway
from app.worker import expire_stale_quant_runs_cron, run_quant_analysis_job

FIXTURE_KEY = "synthetic-quant-provider-key"


def _sample_sources(**kwargs):
    return {
        "technical": {
            "analyst": "technical",
            "status": "available",
            "data": {"asOf": kwargs.get("effective_date", "2026-08-28"), "metrics": {"RSI14": 54}},
            "sources": [{"provider": "yahoo", "isReal": True}],
        }
    }


def _sample_instrument(ticker: str):
    normalized = ticker.strip().upper()
    return {
        "ticker": normalized,
        "name": f"{normalized} Corp",
        "assetType": "ETF" if normalized == "QQQ" else "EQUITY",
        "exchange": "NASDAQ",
    }


class CloudQuantAsyncTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.local_path = Path(tmp.name) / "existing-local.db"
        self.local_path.write_bytes(b"synthetic local sentinel")
        self.redis_server = fakeredis.FakeServer()
        self.sync_redis = fakeredis.FakeRedis(server=self.redis_server)

        env = patch.dict(
            "os.environ",
            {
                "APP_MODE": "cloud",
                "FIREBASE_PROJECT_ID": baseline.PROJECT,
                "ENCRYPTION_MASTER_KEY": Fernet.generate_key().decode(),
                "DATABASE_URL": f"sqlite:///{Path(tmp.name) / 'cloud.db'}",
                "QUANT_MAX_ACTIVE_RUNS_PER_USER": "2",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(dispose_engines)

        path = patch.object(database, "DB_PATH", self.local_path)
        path.start()
        self.addCleanup(path.stop)

        auth.set_token_verifier(baseline.verifier)
        self.addCleanup(auth.set_token_verifier, None)

        redis_client.set_sync_redis(self.sync_redis)
        self.addCleanup(redis_client.set_sync_redis, None)
        redis_client.set_arq_pool(None)
        self.addCleanup(redis_client.set_arq_pool, None)

        arq_patch = patch.object(redis_client, "get_arq_pool", side_effect=self._fake_arq_pool)
        arq_patch.start()
        self.addCleanup(arq_patch.stop)

        from app.main import app

        self.app = app
        self.client = self.enterContext(TestClient(app))
        self.addCleanup(self._assert_local_untouched)

    def _assert_local_untouched(self):
        self.assertEqual(self.local_path.read_bytes(), b"synthetic local sentinel")

    async def _fake_arq_pool(self):
        loop = asyncio.get_running_loop()
        by_url = redis_client._arq_clients.setdefault(loop, {})
        if "fake" not in by_url:
            fake_async = fakeredis.aioredis.FakeRedis(server=self.redis_server)
            by_url["fake"] = ArqRedis(pool_or_conn=fake_async.connection_pool)
        return by_url["fake"]

    def request(self, method, url, account="a", **kwargs):
        headers = {"Authorization": f"Bearer session-{account}"} if account else {}
        return self.client.request(method, url, headers=headers, **kwargs)

    def _setup_byok(self, account="a"):
        self.request("GET", "/api/me", account)
        with patch("app.services.security.ssrf.socket.getaddrinfo", side_effect=dns("8.8.8.8")):
            created = self.request(
                "POST",
                "/api/ai-providers",
                account,
                json={
                    "display_name": "Quant Test Provider",
                    "api_format": "openai_compatible",
                    "base_url": "https://api.example.invalid",
                    "default_model": "quant-complex",
                    "api_key": FIXTURE_KEY,
                },
            )
            self.assertEqual(created.status_code, 201, created.text)
            provider_id = created.json()["id"]
            routed = self.request(
                "PUT",
                "/api/ai-routing",
                account,
                json={
                    "quant_provider_id": provider_id,
                    "quant_model": "quant-complex",
                    "quant_fast_provider_id": provider_id,
                    "quant_fast_model": "quant-simple",
                },
            )
            self.assertEqual(routed.status_code, 200, routed.text)
        return provider_id

    def _drain_worker(self):
        async def _run():
            fake_async = fakeredis.aioredis.FakeRedis(server=self.redis_server)
            pool = ArqRedis(pool_or_conn=fake_async.connection_pool)
            worker = Worker(
                functions=[run_quant_analysis_job],
                redis_pool=pool,
                burst=True,
                handle_signals=False,
                max_tries=1,
            )
            try:
                with patch("arq.worker.log_redis_info", return_value=None):
                    await worker.main()
                results = await pool.all_job_results()
                return results
            finally:
                await pool.aclose()

        return asyncio.run(_run())

    def _mock_gateway(self, on_call=None):
        def upstream(req):
            payload = json.loads(req.content)
            if on_call is not None:
                on_call(payload)
            content = json.dumps(
                {
                    "summary": "结构化量化研究结论",
                    "rating": "增持",
                    "confidence": 78,
                    "evidence": ["公开数据支撑"],
                    "risks": ["市场波动风险"],
                    "targetPrice": None,
                    "timeHorizon": "1-3 个月",
                },
                ensure_ascii=False,
            )
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 13, "completion_tokens": 9},
                },
            )

        fake_dns = dns("8.8.8.8")
        return (
            patch("app.services.security.ssrf.socket.getaddrinfo", side_effect=fake_dns),
            patch.object(runtime, "GATEWAY", LLMGateway(transport=httpx.MockTransport(upstream), resolver=fake_dns)),
        )

    def test_arq_delivery_token_counts_sse_and_cross_tenant_isolation(self):
        self._setup_byok("a")
        self.request("GET", "/api/me", "b")

        with (
            patch("app.modules.quant_analysis.manager.resolve_instrument", side_effect=_sample_instrument),
            patch("app.modules.quant_analysis.execution.collect_analysis_sources", side_effect=_sample_sources),
        ):
            submitted = self.request(
                "POST",
                "/api/quant-analysis/runs",
                "a",
                json={
                    "ticker": "QQQ",
                    "analysisDate": "2026-08-28",
                    "mode": "quick",
                    "analysts": ["technical"],
                    "reflectionEnabled": False,
                },
            )
            self.assertEqual(submitted.status_code, 200, submitted.text)
            queued = submitted.json()
            self.assertEqual(queued["status"], "queued")
            self.assertEqual(queued["estimatedCalls"], 9)
            self.assertEqual(queued["actualCalls"], 0)
            self.assertNotIn("leaseToken", queued)
            self.assertNotIn("lease_token", queued)
            self.assertNotIn(FIXTURE_KEY, submitted.text)

            dns_patch, gw_patch = self._mock_gateway()
            with dns_patch, gw_patch:
                results = self._drain_worker()
            self.assertEqual(len(results), 1)
            self.assertTrue(results[0].success)

        finished = self.request("GET", f"/api/quant-analysis/runs/{queued['id']}", "a")
        self.assertEqual(finished.status_code, 200, finished.text)
        body = finished.json()
        self.assertEqual(body["status"], "completed")
        self.assertEqual(body["progress"], 100)
        self.assertEqual(body["estimatedCalls"], 9)
        self.assertEqual(body["actualCalls"], 9)
        self.assertEqual(body["finalResult"]["rating"], "增持")
        self.assertEqual(len(body["steps"]), 9)
        self.assertTrue(all(step["tokensIn"] == 13 and step["tokensOut"] == 9 for step in body["steps"]))

        # Cross-tenant isolation across REST and SSE routes.
        for method, path in (
            ("GET", f"/api/quant-analysis/runs/{queued['id']}"),
            ("GET", f"/api/quant-analysis/runs/{queued['id']}/events"),
            ("POST", f"/api/quant-analysis/runs/{queued['id']}/cancel"),
            ("POST", f"/api/quant-analysis/runs/{queued['id']}/resume"),
            ("DELETE", f"/api/quant-analysis/runs/{queued['id']}"),
        ):
            self.assertEqual(self.request(method, path, "b").status_code, 404, f"{method} {path}")

        # SSE emits progress event with completed status for owner.
        with self.client.stream(
            "GET",
            f"/api/quant-analysis/runs/{queued['id']}/events",
            headers={"Authorization": "Bearer session-a"},
        ) as stream_res:
            self.assertEqual(stream_res.status_code, 200)
            lines = [line for line in stream_res.iter_lines() if line]
        self.assertIn("event: progress", lines)
        data_line = next(line for line in lines if line.startswith("data: "))
        event_payload = json.loads(data_line.removeprefix("data: "))
        self.assertEqual(event_payload["id"], queued["id"])
        self.assertEqual(event_payload["status"], "completed")

    def test_macro_source_thread_only_uses_the_active_tenant_fred_setting(self):
        from app.modules.quant_analysis import sources
        from app.modules.research_settings import update_research_settings

        for session, user_id in (("a", baseline.USER_A), ("b", baseline.USER_B)):
            self.request("GET", "/api/me", session)
            with auth.use_user(auth.CurrentUser(user_id, "")):
                update_research_settings({"fredApiKey": f"fixture-fred-{session}"})
        seen = []
        def fetch(url, *, params=None, timeout=10):
            if url == sources.FRED_OBSERVATIONS_URL:
                seen.append((auth.get_active_user_id(), params["api_key"]))
                return {"observations": [{"date": "2026-08-01", "value": "4"}]}
            return {"news": []}
        with (auth.use_user(auth.CurrentUser(baseline.USER_A, "")), patch.object(sources, "_fetch_json", side_effect=fetch)):
            result = sources.collect_analysis_sources(ticker="AAPL", asset_type="EQUITY", effective_date="2026-08-28",
                                                     today="2026-08-29", analysts=["macro"])
        self.assertEqual(result["macro"]["status"], "available")
        self.assertEqual(seen, [(baseline.USER_A, "fixture-fred-a")] * 4)
        self.assertNotIn("fixture-fred", json.dumps(result))

    def test_cloud_analyst_wave_preserves_tenant_context_and_usage(self):
        self._setup_byok("a")
        selected = ["technical", "news", "macro"]
        barrier = Barrier(3, timeout=8)
        identities = []
        def on_call(payload):
            context = json.loads(payload["messages"][-1]["content"])
            if "completedResearch" not in context:
                identities.append((auth.get_active_user_id(), get_ident()))
                barrier.wait()
        evidence = {name: {"status": "available", "data": {"asOf": "2026-08-28"}} for name in selected}
        with (patch("app.modules.quant_analysis.manager.resolve_instrument", side_effect=_sample_instrument),
              patch("app.modules.quant_analysis.execution.collect_analysis_sources", return_value=evidence)):
            res = self.request("POST", "/api/quant-analysis/runs", "a", json={"ticker": "AAPL", "analysisDate": "2026-08-28",
                               "mode": "quick", "analysts": selected})
            self.assertEqual(res.status_code, 200, res.text)
            run_id = res.json()["id"]
            dns_patch, gateway_patch = self._mock_gateway(on_call=on_call)
            with dns_patch, gateway_patch:
                self._drain_worker()
        run = self.request("GET", f"/api/quant-analysis/runs/{run_id}", "a").json()
        self.assertEqual(run["status"], "completed", run.get("errorMessage"))
        self.assertEqual({user for user, _ in identities}, {baseline.USER_A})
        self.assertEqual(len({thread for _, thread in identities}), 3)
        self.assertEqual(run["actualCalls"], 11)
        self.assertEqual(sum(step["tokensIn"] for step in run["steps"]), 11 * 13)
        self.assertEqual(sum(step["tokensOut"] for step in run["steps"]), 11 * 9)
        self.assertTrue(run["finalResult"]["provenance"]["parallelAnalysts"])
        self.assertEqual(self.request("GET", f"/api/quant-analysis/runs/{run_id}", "b").status_code, 404)

    def test_cancel_mid_wave_counts_calls_without_starting_next_wave(self):
        self._setup_byok("a")
        selected = ["technical", "fundamentals", "news", "social", "macro"]
        lock = Lock()
        calls = []
        def on_call(_payload):
            with lock:
                calls.append(1)
                if len(calls) == 1:
                    canceled = self.request("POST", f"/api/quant-analysis/runs/{run_id}/cancel", "a")
                    self.assertEqual(canceled.json()["status"], "cancel_requested")
        evidence = {name: {"status": "available", "data": {"asOf": "2026-08-28"}} for name in selected}
        with (patch("app.modules.quant_analysis.manager.resolve_instrument", side_effect=_sample_instrument),
              patch("app.modules.quant_analysis.execution.collect_analysis_sources", return_value=evidence)):
            res = self.request("POST", "/api/quant-analysis/runs", "a", json={"ticker": "MSFT", "analysisDate": "2026-08-28",
                               "mode": "quick", "analysts": selected})
            self.assertEqual(res.status_code, 200, res.text)
            run_id = res.json()["id"]
            dns_patch, gateway_patch = self._mock_gateway(on_call=on_call)
            with dns_patch, gateway_patch:
                self._drain_worker()
        run = self.request("GET", f"/api/quant-analysis/runs/{run_id}", "a").json()
        self.assertEqual(run["status"], "canceled")
        self.assertEqual(len(calls), 3)
        self.assertEqual(run["actualCalls"], 3)
        self.assertEqual(len(run["steps"]), 3)

    def test_tenant_active_limit_is_atomic_and_isolated(self):
        self._setup_byok("a")
        self._setup_byok("b")

        with patch("app.modules.quant_analysis.manager.resolve_instrument", side_effect=_sample_instrument):
            def submit_one(idx: int):
                return self.request(
                    "POST",
                    "/api/quant-analysis/runs",
                    "a",
                    json={
                        "ticker": f"T{idx}",
                        "analysisDate": "2026-08-28",
                        "mode": "quick",
                        "analysts": ["technical"],
                        "reflectionEnabled": False,
                        "forceRegenerate": True,
                    },
                )

            with ThreadPoolExecutor(max_workers=4) as pool:
                responses = list(pool.map(submit_one, range(4)))
            self.assertEqual(sorted(res.status_code for res in responses), [200, 200, 429, 429])

            # Account B has an independent quota.
            res_b = self.request(
                "POST",
                "/api/quant-analysis/runs",
                "b",
                json={
                    "ticker": "AAPL",
                    "analysisDate": "2026-08-28",
                    "mode": "quick",
                    "analysts": ["technical"],
                    "reflectionEnabled": False,
                },
            )
            self.assertEqual(res_b.status_code, 200, res_b.text)

            # Canceling a queued run frees the active slot immediately.
            first_id = next(res.json()["id"] for res in responses if res.status_code == 200)
            canceled = self.request("POST", f"/api/quant-analysis/runs/{first_id}/cancel", "a")
            self.assertEqual(canceled.status_code, 200)
            self.assertEqual(canceled.json()["status"], "canceled")
            self.assertEqual(submit_one(9).status_code, 200)

    def test_generation_claim_and_lease_fenced_writes_and_cancel(self):
        self._setup_byok("a")
        with patch("app.modules.quant_analysis.manager.resolve_instrument", side_effect=_sample_instrument):
            created = self.request(
                "POST",
                "/api/quant-analysis/runs",
                "a",
                json={
                    "ticker": "NVDA",
                    "analysisDate": "2026-08-28",
                    "mode": "quick",
                    "analysts": ["technical"],
                    "reflectionEnabled": False,
                },
            ).json()
        run_id = created["id"]

        # Generation 1 claimed by worker 1.
        claimed_1 = claim_analysis_run(baseline.USER_A, run_id, expected_generation=1, lease_seconds=60)
        self.assertIsNotNone(claimed_1)
        _, token_1 = claimed_1

        # Simulate worker 1 crash (expired lease) and cron recovery.
        past = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat().replace("+00:00", "Z")
        with get_engine().begin() as db:
            db.execute(
                update(QuantRun)
                .where(QuantRun.user_id == baseline.USER_A, QuantRun.id == run_id)
                .values(lease_expires_at=past)
            )
        cron_result = asyncio.run(expire_stale_quant_runs_cron({}))
        self.assertEqual(cron_result["interrupted"], 1)

        # Resume bumps generation to 2 and re-enqueues.
        resumed = self.request("POST", f"/api/quant-analysis/runs/{run_id}/resume", "a")
        self.assertEqual(resumed.status_code, 200, resumed.text)
        self.assertEqual(resumed.json()["status"], "queued")

        # Stale ARQ delivery for generation 1 must be ignored.
        self.assertIsNone(claim_analysis_run(baseline.USER_A, run_id, expected_generation=1, lease_seconds=60))

        # Worker 2 claims generation 2.
        claimed_2 = claim_analysis_run(baseline.USER_A, run_id, expected_generation=2, lease_seconds=60)
        self.assertIsNotNone(claimed_2)
        _, token_2 = claimed_2

        # Stale worker 1 cannot write steps, update progress/status, or cancel generation 2.
        with auth.use_user(auth.CurrentUser(baseline.USER_A, "")):
            with self.assertRaises(LeaseRevokedError):
                fenced_upsert_analysis_step(
                    run_id,
                    execution_generation=1,
                    lease_token=token_1,
                    step_key="analyst:technical",
                    sequence=1,
                    role="analyst_technical",
                    status="completed",
                    output={"summary": "stale"},
                )
            with self.assertRaises(LeaseRevokedError):
                fenced_update_analysis_run(
                    run_id,
                    execution_generation=1,
                    lease_token=token_1,
                    status="completed",
                    progress=100,
                )
            with self.assertRaises(LeaseRevokedError):
                finish_canceled_analysis_run(
                    run_id,
                    execution_generation=1,
                    lease_token=token_1,
                )

        # Generation 2 remains clean and running.
        current = self.request("GET", f"/api/quant-analysis/runs/{run_id}", "a").json()
        self.assertEqual(current["status"], "running")
        self.assertEqual(current["steps"], [])

        # Worker 2 can legitimately finish generation 2.
        with auth.use_user(auth.CurrentUser(baseline.USER_A, "")):
            fenced_upsert_analysis_step(
                run_id,
                execution_generation=2,
                lease_token=token_2,
                increment_actual_calls=1,
                step_key="analyst:technical",
                sequence=1,
                role="analyst_technical",
                status="completed",
                output={"summary": "fresh"},
                tokens_in=5,
                tokens_out=3,
            )
        after = self.request("GET", f"/api/quant-analysis/runs/{run_id}", "a").json()
        self.assertEqual(after["actualCalls"], 1)
        self.assertEqual(after["steps"][0]["output"], {"summary": "fresh"})

    def test_running_cancel_stops_subsequent_calls_and_preserves_completed_steps(self):
        self._setup_byok("a")
        with (
            patch("app.modules.quant_analysis.manager.resolve_instrument", side_effect=_sample_instrument),
            patch("app.modules.quant_analysis.execution.collect_analysis_sources", side_effect=_sample_sources),
        ):
            created = self.request(
                "POST",
                "/api/quant-analysis/runs",
                "a",
                json={
                    "ticker": "MSFT",
                    "analysisDate": "2026-08-28",
                    "mode": "quick",
                    "analysts": ["technical"],
                    "reflectionEnabled": False,
                },
            ).json()
            run_id = created["id"]

            call_count = 0

            def on_call(_payload):
                nonlocal call_count
                call_count += 1
                if call_count == 2:
                    # Cancel while step 2 LLM request is in flight.
                    res = self.request("POST", f"/api/quant-analysis/runs/{run_id}/cancel", "a")
                    self.assertEqual(res.status_code, 200)
                    self.assertEqual(res.json()["status"], "cancel_requested")
                    self.assertEqual(self.sync_redis.get(cancel_flag_key(run_id, 1)), b"1")

            dns_patch, gw_patch = self._mock_gateway(on_call=on_call)
            with dns_patch, gw_patch:
                self._drain_worker()

        self.assertEqual(call_count, 2)
        self.assertIsNone(self.sync_redis.get(cancel_flag_key(run_id, 1)))
        run = self.request("GET", f"/api/quant-analysis/runs/{run_id}", "a").json()
        self.assertEqual(run["status"], "canceled")
        self.assertEqual(run["errorCode"], "canceled_by_user")
        self.assertEqual(run["actualCalls"], 2)
        completed_steps = [s for s in run["steps"] if s["status"] == "completed"]
        self.assertEqual([s["stepKey"] for s in completed_steps], ["analyst:technical"])

    def test_cron_expires_crashed_running_and_cancel_requested_only_when_expired(self):
        self._setup_byok("a")
        with patch("app.modules.quant_analysis.manager.resolve_instrument", side_effect=_sample_instrument):
            run_ids = []
            for idx in range(3):
                res = self.request(
                    "POST",
                    "/api/quant-analysis/runs",
                    "a",
                    json={
                        "ticker": f"S{idx}",
                        "analysisDate": "2026-08-28",
                        "mode": "quick",
                        "analysts": ["technical"],
                        "reflectionEnabled": False,
                        "forceRegenerate": True,
                    },
                )
                if idx == 2:
                    # Only max 2 active runs per user, so cancel first or use account b for third.
                    self.assertEqual(res.status_code, 429)
                else:
                    self.assertEqual(res.status_code, 200)
                    run_ids.append(res.json()["id"])

        self._setup_byok("b")
        with patch("app.modules.quant_analysis.manager.resolve_instrument", side_effect=_sample_instrument):
            run_c_id = self.request(
                "POST",
                "/api/quant-analysis/runs",
                "b",
                json={
                    "ticker": "SPY",
                    "analysisDate": "2026-08-28",
                    "mode": "quick",
                    "analysts": ["technical"],
                    "reflectionEnabled": False,
                },
            ).json()["id"]

        run_a_id, run_b_id = run_ids
        claim_analysis_run(baseline.USER_A, run_a_id, expected_generation=1, lease_seconds=60)
        claim_analysis_run(baseline.USER_A, run_b_id, expected_generation=1, lease_seconds=60)
        claim_analysis_run(baseline.USER_B, run_c_id, expected_generation=1, lease_seconds=600)

        self.request("POST", f"/api/quant-analysis/runs/{run_b_id}/cancel", "a")

        past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
        with get_engine().begin() as db:
            db.execute(
                update(QuantRun)
                .where(QuantRun.id.in_([run_a_id, run_b_id]))
                .values(lease_expires_at=past)
            )

        summary = asyncio.run(expire_stale_quant_runs_cron({}))
        self.assertEqual(summary, {"interrupted": 1, "canceled": 1})

        self.assertEqual(self.request("GET", f"/api/quant-analysis/runs/{run_a_id}", "a").json()["status"], "interrupted")
        self.assertEqual(self.request("GET", f"/api/quant-analysis/runs/{run_b_id}", "a").json()["status"], "canceled")
        self.assertEqual(self.request("GET", f"/api/quant-analysis/runs/{run_c_id}", "b").json()["status"], "running")

        # Resuming interrupted run_a succeeds, then completes via ARQ worker.
        with (
            patch("app.modules.quant_analysis.execution.collect_analysis_sources", side_effect=_sample_sources),
        ):
            resumed = self.request("POST", f"/api/quant-analysis/runs/{run_a_id}/resume", "a")
            self.assertEqual(resumed.status_code, 200, resumed.text)
            dns_patch, gw_patch = self._mock_gateway()
            with dns_patch, gw_patch:
                self._drain_worker()
        self.assertEqual(self.request("GET", f"/api/quant-analysis/runs/{run_a_id}", "a").json()["status"], "completed")

    def test_queue_unavailable_rolls_back_without_leaking_active_slots(self):
        self._setup_byok("a")
        with (
            patch("app.modules.quant_analysis.manager.resolve_instrument", side_effect=_sample_instrument),
            patch.object(redis_client, "get_arq_pool", return_value=None),
        ):
            res = self.request(
                "POST",
                "/api/quant-analysis/runs",
                "a",
                json={
                    "ticker": "AAPL",
                    "analysisDate": "2026-08-28",
                    "mode": "quick",
                    "analysts": ["technical"],
                    "reflectionEnabled": False,
                },
            )
            self.assertEqual(res.status_code, 503)
        self.assertEqual(self.request("GET", "/api/quant-analysis/runs", "a").json()["items"], [])

    def test_resume_respects_active_limit_and_reverts_when_queue_unavailable(self):
        self._setup_byok("a")
        with patch("app.modules.quant_analysis.manager.resolve_instrument", side_effect=_sample_instrument):
            first = self.request(
                "POST",
                "/api/quant-analysis/runs",
                "a",
                json={
                    "ticker": "AAPL",
                    "analysisDate": "2026-08-28",
                    "mode": "quick",
                    "analysts": ["technical"],
                    "reflectionEnabled": False,
                },
            ).json()
            claim_analysis_run(baseline.USER_A, first["id"], expected_generation=1, lease_seconds=60)
            past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
            with get_engine().begin() as db:
                db.execute(update(QuantRun).where(QuantRun.id == first["id"]).values(lease_expires_at=past))
            asyncio.run(expire_stale_quant_runs_cron({}))

            # Fill both active slots while first is interrupted.
            for symbol in ("MSFT", "NVDA"):
                res = self.request(
                    "POST",
                    "/api/quant-analysis/runs",
                    "a",
                    json={
                        "ticker": symbol,
                        "analysisDate": "2026-08-28",
                        "mode": "quick",
                        "analysts": ["technical"],
                        "reflectionEnabled": False,
                    },
                )
                self.assertEqual(res.status_code, 200)
                if symbol == "MSFT":
                    msft_id = res.json()["id"]

            # Resume blocked by active limit (429).
            blocked = self.request("POST", f"/api/quant-analysis/runs/{first['id']}/resume", "a")
            self.assertEqual(blocked.status_code, 429)

            # Free one slot, then simulate queue outage on resume -> 503 and stays interrupted.
            self.request("POST", f"/api/quant-analysis/runs/{msft_id}/cancel", "a")
            with patch.object(redis_client, "get_arq_pool", return_value=None):
                unavailable = self.request("POST", f"/api/quant-analysis/runs/{first['id']}/resume", "a")
                self.assertEqual(unavailable.status_code, 503)
            self.assertEqual(self.request("GET", f"/api/quant-analysis/runs/{first['id']}", "a").json()["status"], "interrupted")

    def test_worker_exception_uses_constant_safe_text_and_stale_queued_recovers(self):
        self._setup_byok("a")
        with patch("app.modules.quant_analysis.manager.resolve_instrument", side_effect=_sample_instrument):
            first = self.request(
                "POST",
                "/api/quant-analysis/runs",
                "a",
                json={
                    "ticker": "AAPL",
                    "analysisDate": "2026-08-28",
                    "mode": "quick",
                    "analysts": ["technical"],
                    "reflectionEnabled": False,
                },
            ).json()
            second = self.request(
                "POST",
                "/api/quant-analysis/runs",
                "a",
                json={
                    "ticker": "MSFT",
                    "analysisDate": "2026-08-28",
                    "mode": "quick",
                    "analysts": ["technical"],
                    "reflectionEnabled": False,
                },
            ).json()

        # Worker error must never leak arbitrary exception text into DB or logs.
        with (
            patch("app.worker.execute_analysis_run", side_effect=RuntimeError("sensitive-internal-detail")),
            self.assertLogs("app.worker", level="WARNING") as worker_logs,
        ):
            outcome = asyncio.run(run_quant_analysis_job({}, baseline.USER_A, first["id"], 1))
        self.assertEqual(outcome["status"], "interrupted")
        failed_run = self.request("GET", f"/api/quant-analysis/runs/{first['id']}", "a").json()
        self.assertEqual(failed_run["errorCode"], "worker_error")
        self.assertNotIn("sensitive-internal-detail", failed_run["errorMessage"])
        self.assertNotIn("sensitive-internal-detail", "\n".join(worker_logs.output))

        # Redis cancel mirroring failure must not undo DB cancel state.
        claim_analysis_run(baseline.USER_A, second["id"], expected_generation=1, lease_seconds=60)
        with patch.object(redis_client, "get_sync_redis", side_effect=RuntimeError("redis down")):
            canceled = self.request("POST", f"/api/quant-analysis/runs/{second['id']}/cancel", "a")
            self.assertEqual(canceled.status_code, 200)
            self.assertEqual(canceled.json()["status"], "cancel_requested")

        # Stale queued run (e.g., crash-before-enqueue or Redis-lost job) recovers via timeout.
        with patch("app.modules.quant_analysis.manager.resolve_instrument", side_effect=_sample_instrument):
            lost = self.request(
                "POST",
                "/api/quant-analysis/runs",
                "a",
                json={
                    "ticker": "NVDA",
                    "analysisDate": "2026-08-28",
                    "mode": "quick",
                    "analysts": ["technical"],
                    "reflectionEnabled": False,
                },
            ).json()
        old_stamp = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
        with get_engine().begin() as db:
            db.execute(update(QuantRun).where(QuantRun.id == lost["id"]).values(updated_at=old_stamp))
        recovered = expire_stale_quant_runs(stale_queued_seconds=900)
        self.assertEqual(recovered["interrupted"], 1)
        lost_after = self.request("GET", f"/api/quant-analysis/runs/{lost['id']}", "a").json()
        self.assertEqual(lost_after["status"], "interrupted")
        self.assertEqual(lost_after["errorCode"], "queue_dispatch_expired")
