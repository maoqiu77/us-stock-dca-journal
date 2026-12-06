import json
from unittest import TestCase
from unittest.mock import patch

import httpx
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

import test_cloud_auth_and_isolation as baseline
from test_cloud_byok_security import dns
from app.core.db.engine import get_engine
from app.core.db.models import UserAiProvider, UserAiRouting, UserResearchSetting
from app.modules.cloud_byok import runtime
from app.services.llm.client import LLMGateway
from app.services.security.crypto import decrypt_secret

PROVIDERS = '/api/ai-providers'
ROUTING = '/api/ai-routing'
FIXTURE = 'synthetic-provider-credential'
FRED = 'synthetic-fred-credential'


def create(test, **changes):
    return test.request('POST', PROVIDERS, json={
        'display_name': 'Mock provider', 'api_format': 'openai_compatible', 'base_url': 'https://api.example.invalid',
        'default_model': 'chat-model', 'api_key': FIXTURE, **changes,
    })


def ciphertext(provider_id):
    with get_engine().connect() as db:
        return db.scalar(select(UserAiProvider.api_key_encrypted).where(UserAiProvider.id == provider_id,
                                                                        UserAiProvider.user_id == baseline.USER_A))


class ByokApiTests(TestCase):
    setUp = baseline.CloudApiTest.setUp
    request = baseline.CloudApiTest.request
    assert_local_untouched = baseline.CloudApiTest.assert_local_untouched

    def test_storage_and_tenant_boundaries(self):
        with patch('socket.getaddrinfo', side_effect=dns('8.8.8.8')):
            self.assertEqual(self.request('GET', PROVIDERS, account=None).status_code, 401)
            added = create(self)
            self.assertEqual(added.status_code, 201, added.text)
            row = added.json()
            self.assertEqual(row['api_key_mask'], 'syn...tial')
            self.assertNotIn(FIXTURE, added.text)
            self.assertNotIn('api_key_encrypted', added.text)
            path = f'{PROVIDERS}/{row["id"]}'
            encrypted = ciphertext(row['id'])
            self.assertNotIn(FIXTURE, encrypted)
            self.assertEqual(decrypt_secret(encrypted), FIXTURE)
            self.assertEqual(self.request('PUT', path, json={'api_key': '', 'display_name': 'Renamed'}).status_code, 200)
            self.assertEqual(ciphertext(row['id']), encrypted)
            self.assertEqual(self.request('PUT', path, json={'base_url': 'https://other.example.invalid'}).status_code, 400)
            self.assertEqual(self.request('GET', PROVIDERS, 'b').json()['items'], [])
            saved = self.request('PUT', ROUTING, 'b', json={})
            self.assertEqual(saved.status_code, 200, saved.text)
            for method in ('GET', 'PUT', 'DELETE'):
                result = self.request(method, path, 'b', **({'json': {}} if method == 'PUT' else {}))
                self.assertEqual(result.status_code, 404, result.text)
            self.assertEqual(self.request('POST', PROVIDERS + '/test', 'b', json={'provider_id': row['id']}).status_code, 404)
            self.assertEqual(self.request('PUT', ROUTING, 'b', json={'chat_provider_id': row['id']}).status_code, 404)
            self.assertEqual(self.request('PUT', ROUTING, json={'vision_provider_id': row['id']}).status_code, 400)
            with self.assertRaises(IntegrityError), get_engine().begin() as db:
                db.execute(update(UserAiRouting).where(UserAiRouting.user_id == baseline.USER_B).values(chat_provider_id=row['id']))
            self.assertEqual(self.request('PUT', ROUTING, json={'chat_provider_id': row['id'], 'chat_model': 'override'}).status_code, 200)
            self.assertEqual(self.request('DELETE', path).status_code, 204)
            self.assertIsNone(self.request('GET', ROUTING).json()['chat_model'])


    def test_invalid_urls_are_rejected_before_outbound(self):
        for url in ('http://169.254.169.254/latest/meta-data/', 'http://127.0.0.1:8000', 'https://localhost'):
            self.assertEqual(create(self, base_url=url).status_code, 400)
            result = self.request('POST', PROVIDERS + '/test', json={'api_format': 'gemini', 'api_key': FIXTURE,
                                                                    'base_url': url, 'default_model': 'fixture-model'})
            self.assertEqual(result.status_code, 400, result.text)


    def test_research_keys_are_encrypted_and_isolated(self):
        path = '/api/research-settings'
        saved = self.request('PUT', path, json={'fredApiKey': FRED})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertNotIn(FRED, saved.text)
        self.assertTrue(saved.json()['hasFredApiKey'])
        self.assertFalse(self.request('GET', path, 'b').json()['hasFredApiKey'])
        with get_engine().connect() as db:
            encrypted = db.scalar(select(UserResearchSetting.fred_api_key_encrypted).where(UserResearchSetting.user_id == baseline.USER_A))
        self.assertNotIn(FRED, encrypted)
        self.assertEqual(decrypt_secret(encrypted), FRED)


    def test_business_inference_and_legacy_bridge(self):
        calls = []
        def upstream(request):
            payload = json.loads(request.content)
            calls.append((request.url.path, payload))
            if ':generateContent' in request.url.path:
                self.assertEqual(request.headers['x-goog-api-key'], FIXTURE)
                result = json.dumps({'mode': 'portfolio', 'positions': [{'ticker': 'QQQ', 'shares': 2}]})
                return httpx.Response(200, json={'candidates': [{'content': {'parts': [{'text': result}]}}]})
            self.assertEqual(request.headers['authorization'], f'Bearer {FIXTURE}')
            return httpx.Response(200, json={'choices': [{'message': {'content': 'Fixture answer. ' + FIXTURE}}]})

        fake_dns = dns('8.8.8.8')
        gateway = LLMGateway(transport=httpx.MockTransport(upstream), resolver=fake_dns)
        # Scope the DNS patch to the resolver module so TestClient keeps its own network stack.
        with patch('app.services.security.ssrf.socket.getaddrinfo', side_effect=fake_dns), patch.object(runtime, 'GATEWAY', gateway):
            response = self.request('PUT', '/api/ai-settings', json={'baseUrl': 'https://api.example.invalid', 'apiKey': FIXTURE,
                                                                   'complexModel': 'chat-model'})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertNotIn(FIXTURE, response.text)
            chat = self.request('GET', ROUTING).json()['chat_provider_id']
            probe = self.request('POST', PROVIDERS + '/test', json={'provider_id': chat})
            self.assertEqual(probe.status_code, 200, probe.text)
            self.assertTrue(probe.json()['ok'])
            self.assertNotIn(FIXTURE, probe.text)
            vision = create(self, api_format='gemini', default_model='vision-model', capabilities={'vision': True})
            self.assertEqual(vision.status_code, 201, vision.text)
            result = self.request('POST', '/api/position-import/recognize', json={'imageDataUrl': 'data:image/png;base64,aA=='})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()['positions'][0]['ticker'], 'QQQ')
            self.assertIn('/models/vision-model:generateContent', calls[-1][0])
            with patch('app.modules.ai_advice.get_signal_rows', return_value=[]), patch('app.modules.ai_advice.get_effective_watchlist', return_value=[]), patch('app.modules.ai_advice.get_quotes', return_value=[]):
                for path, payload in (('/api/ai-advice/generate', {'brief': 'Fixture question'}),
                                      ('/api/ai-advice/chat', {'prompt': 'Fixture follow-up'})):
                    result = self.request('POST', path, json=payload)
                    self.assertEqual(result.status_code, 200, result.text)
                    self.assertIn('Fixture answer', result.text)
                    self.assertNotIn(FIXTURE, result.text)
            preview = self.request('POST', '/api/ai-journal/preview', json={'task_type': 'conversation', 'question': 'Explain diversification'}).json()
            result = self.request('POST', '/api/ai-journal/sessions', json={'snapshot_id': preview['id'], 'digest': preview['digest'],
                                                                         'idempotency_key': 'fixture-confirm-op'})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertIn('Fixture answer', result.text)
            self.assertNotIn(FIXTURE, result.text)
