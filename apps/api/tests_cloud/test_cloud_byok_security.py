import logging
import socket
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

from cryptography.fernet import Fernet
import httpcore

from app.services.security.crypto import decrypt_secret, encrypt_secret, mask_secret, SecretDecryptionError
from app.services.security.log_filter import install_log_redaction_filter
from app.services.security.ssrf import SSRFValidationError, validate_outbound_url, _pinned_transport


def dns(*addresses):
    return lambda *args, **kwargs: [
        (socket.AF_INET6 if ':' in ip else socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 443))
        for ip in addresses
    ]


class ByokSecurityTests(TestCase):
    def test_encryption_and_rotation(self):
        value = 'arbitrary-provider-fixture'
        old = Fernet.generate_key().decode()
        with patch.dict('os.environ', ENCRYPTION_MASTER_KEY=old):
            ciphertext, version = encrypt_secret(value)
            self.assertNotIn(value, ciphertext)
            self.assertEqual(version, 1)
        with patch.dict('os.environ', ENCRYPTION_MASTER_KEY=Fernet.generate_key().decode(), ENCRYPTION_PREVIOUS_MASTER_KEYS=old):
            self.assertEqual(decrypt_secret(ciphertext), value)
            with self.assertRaises(SecretDecryptionError):
                decrypt_secret('bad ciphertext')
        self.assertEqual(mask_secret(value), 'arb...ture')
        self.assertEqual(mask_secret('small'), '****')

    def test_cloud_start_rejects_missing_or_invalid_master_key(self):
        from app.main import on_startup
        for invalid in ('', 'invalid-key'):
            with patch.dict('os.environ', APP_MODE='cloud', ENCRYPTION_MASTER_KEY=invalid):
                with patch('app.main.init_db') as init, self.assertRaisesRegex(RuntimeError, 'ENCRYPTION_MASTER_KEY'):
                    on_startup()
                init.assert_not_called()

    def test_public_policy_validates_all_answer_addresses(self):
        for ip in ('10.1.2.3', '172.16.1.2', '192.168.1.2', '127.0.0.1', '169.254.169.254', '100.64.0.1',
                   '224.0.0.1', '::1', 'fe80::1', '::ffff:127.0.0.1', 'fc00::1', '::'):
            with self.subTest(ip=ip), self.assertRaises(SSRFValidationError):
                validate_outbound_url('https://api.example.invalid', allow_local_http=False, resolver=dns('8.8.8.8', ip))
        for url in ('http://169.254.169.254/latest/meta-data/', 'http://127.0.0.1:8000', 'https://localhost',
                    'https://api.example.invalid?key=bad', 'https://user@api.example.invalid', 'https://api.example.invalid:0'):
            with self.subTest(url=url), self.assertRaises(SSRFValidationError):
                validate_outbound_url(url, allow_local_http=False, resolver=dns('8.8.8.8'))
        result = validate_outbound_url('https://api.example.invalid/v1/', resolver=dns('8.8.8.8', '2001:4860:4860::8888'))
        self.assertEqual(result.resolved_ips, ('8.8.8.8', '2001:4860:4860::8888'))
        with patch.dict('os.environ', APP_MODE='local'):
            self.assertEqual(validate_outbound_url('http://localhost:11434', resolver=dns('127.0.0.1')).port, 11434)

    def test_global_filter_covers_new_logger_arguments_and_tracebacks(self):
        previous = logging.getLogRecordFactory()
        self.addCleanup(logging.setLogRecordFactory, previous)
        install_log_redaction_filter()
        logger = logging.getLogger('byok.after.install')
        fixtures = ['sk-synthetic', 'AIzasynthetic', 'synthetic-bearer', 'synthetic-header-one', 'synthetic-header-two']
        with self.assertLogs(logger, level='WARNING') as logs:
            logger.warning('%s %s Bearer %s %r', *fixtures[:3], {'x-api-key': fixtures[3]})
            try:
                raise RuntimeError(f'x-goog-api-key: {fixtures[4]}')
            except RuntimeError:
                logger.exception('fixture traceback')
        for value in fixtures:
            self.assertNotIn(value, '\n'.join(logs.output))
        self.assertIn('RuntimeError', logs.output[-1])


class PinnedEgressTests(IsolatedAsyncioTestCase):
    async def test_only_validated_ips_reach_tcp_backend(self):
        target = validate_outbound_url('https://api.example.invalid:8443', resolver=dns('8.8.8.8', '1.1.1.1'))
        transport = _pinned_transport(target, asynchronous=True)
        self.addAsyncCleanup(transport.aclose)
        backend = transport._pool._network_backend
        sentinel = object()
        with patch.object(httpcore.AnyIOBackend, 'connect_tcp', AsyncMock(side_effect=[httpcore.ConnectError(), sentinel])) as tcp:
            self.assertIs(await backend.connect_tcp(target.host, target.port), sentinel)
            with self.assertRaises(SSRFValidationError):
                await backend.connect_tcp(target.host, 443)
        self.assertEqual([item.args[:2] for item in tcp.await_args_list], [('8.8.8.8', 8443), ('1.1.1.1', 8443)])
