from contextlib import closing
from time import time_ns
from unittest import TestCase
from unittest.mock import patch

from fakeredis import FakeRedis
from fastapi.testclient import TestClient

from app.core.redis_client import set_sync_redis
from app.services.security.rate_limit import set_rate_limit_overrides
import test_cloud_auth_and_isolation as baseline


class CloudRateLimitTests(TestCase):
    setUp = baseline.CloudApiTest.setUp
    request = baseline.CloudApiTest.request
    assert_local_untouched = baseline.CloudApiTest.assert_local_untouched

    def test_high_frequency_routes_and_scope(self):
        client = FakeRedis()
        set_sync_redis(client)
        self.addCleanup(set_sync_redis, None)
        self.addCleanup(set_rate_limit_overrides, None)
        set_rate_limit_overrides({bucket: (1, 60) for bucket in (
            'provider_test', 'market_refresh', 'quant_submit', 'vision_ocr', 'auth_me',
        )})
        payload = {'ticker': 'QQQ', 'analysisDate': '2025-12-10', 'mode': 'quick', 'analysts': ['technical']}
        cases = [
            ('POST', '/api/ai-providers/test', {}),
            ('GET', '/api/quotes?ticker=QQQ&refresh=true', None),
            ('POST', '/api/quant-analysis/runs', payload),
            ('POST', '/api/position-import/recognize', {'imageDataUrl': 'invalid'}),
        ]
        with patch('app.main.get_quotes', return_value=[]):
            for method, path, body in cases:
                kwargs = {'json': body} if body is not None else {}
                with self.subTest(path=path):
                    self.assertNotEqual(self.request(method, path, **kwargs).status_code, 429)
                    limited = self.request(method, path, **kwargs)
                    self.assertEqual(limited.status_code, 429)
                    self.assertGreater(int(limited.headers['Retry-After']), 0)
                    self.assertNotEqual(self.request(method, path, 'b', **kwargs).status_code, 429)
            response = self.request('POST', '/api/market-board/quotes', json={'keys': [], 'refresh': True})
            self.assertEqual(response.status_code, 429)
            self.assertEqual(self.request('GET', '/api/quotes?ticker=QQQ').status_code, 200)
        self.assertEqual(self.request('GET', '/api/me').status_code, 200)
        self.assertEqual(self.request('GET', '/api/me', 'b').status_code, 429)
        with patch('app.services.security.rate_limit.time.time_ns', return_value=time_ns() + 61_000_000_000):
            self.assertEqual(self.request('GET', '/api/me').status_code, 200)
        from app.main import app
        with patch.dict('os.environ', APP_MODE='local'):
            local = self.enterContext(closing(TestClient(app)))
            self.assertEqual(local.get('/api/me').status_code, 200)
            self.assertEqual(local.get('/api/me').status_code, 200)
