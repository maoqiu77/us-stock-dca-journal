import asyncio
from dataclasses import replace
import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

import httpx

from app.services.llm.client import LLMGateway
from app.services.llm.errors import LLMProviderError
from app.services.llm.types import ApiFormat, ImageInput, NormalizedLLMRequest, NormalizedMessage, ProviderRuntimeConfig
from test_cloud_byok_security import dns

FIXTURE = 'synthetic-relay-credential'
OPENAI = {'choices': [{'message': {'content': 'OK', 'reasoning_content': 'think'}, 'finish_reason': 'stop'}],
          'usage': {'prompt_tokens': 2, 'completion_tokens': 3}}
ANTHROPIC = {'content': [{'type': 'text', 'text': 'OK'}, {'type': 'thinking', 'thinking': 'think'}],
             'stop_reason': 'end_turn', 'usage': {'input_tokens': 2, 'output_tokens': 3}}
GEMINI = {'candidates': [{'content': {'parts': [{'text': 'OK'}, {'text': 'think', 'thought': True}]}, 'finishReason': 'STOP'}],
          'usageMetadata': {'promptTokenCount': 2, 'candidatesTokenCount': 3}}


class AdapterTests(IsolatedAsyncioTestCase):
    def gateway(self, handler, sleep=None):
        return LLMGateway(transport=httpx.MockTransport(handler), resolver=dns('8.8.8.8'), sleep_fn=sleep)

    def config(self, mode=ApiFormat.OPENAI_COMPATIBLE, path=''):
        return ProviderRuntimeConfig('channel', mode, f'https://api.example.invalid{path}', FIXTURE, 'fixture-model', max_concurrency=2)

    def request(self):
        return NormalizedLLMRequest('fixture-model', [NormalizedMessage('assistant', 'previous'),
            NormalizedMessage('user', 'read this', (ImageInput('aA==', 'image/png'),))], system_prompt='system rules')

    async def test_three_protocols_normalize_text_usage_and_images(self):
        for mode, path, auth_header, body in (
            (ApiFormat.OPENAI_COMPATIBLE, '/v1/chat/completions', 'authorization', OPENAI),
            (ApiFormat.ANTHROPIC, '/v1/messages', 'x-api-key', ANTHROPIC),
            (ApiFormat.GEMINI, '/v1beta/models/fixture-model:generateContent', 'x-goog-api-key', GEMINI),
        ):
            with self.subTest(mode=mode):
                def handler(outbound):
                    self.assertEqual(outbound.url.path, path)
                    self.assertFalse(outbound.url.query)
                    self.assertEqual(outbound.headers[auth_header], f'Bearer {FIXTURE}' if auth_header == 'authorization' else FIXTURE)
                    payload = json.loads(outbound.content)
                    if mode == ApiFormat.OPENAI_COMPATIBLE:
                        self.assertEqual(payload['messages'][0]['role'], 'system')
                        self.assertEqual(payload['messages'][2]['content'][1]['image_url']['url'], 'data:image/png;base64,aA==')
                    elif mode == ApiFormat.ANTHROPIC:
                        self.assertEqual(outbound.headers['anthropic-version'], '2023-06-01')
                        self.assertNotIn('authorization', outbound.headers)
                        self.assertEqual(payload['system'], 'system rules')
                        self.assertEqual(payload['messages'][1]['content'][1]['source']['media_type'], 'image/png')
                    else:
                        self.assertNotIn('authorization', outbound.headers)
                        self.assertEqual(payload['systemInstruction']['parts'][0]['text'], 'system rules')
                        self.assertEqual(payload['contents'][0]['role'], 'model')
                        self.assertEqual(payload['contents'][1]['parts'][1]['inlineData']['data'], 'aA==')
                    return httpx.Response(200, json=body)
                response = await self.gateway(handler).complete(self.config(mode, '/v1/' if mode != ApiFormat.GEMINI else ''), self.request())
                self.assertEqual((response.content, response.reasoning_content, response.input_tokens, response.output_tokens), ('OK', 'think', 2, 3))

    async def test_openai_json_and_parameter_fallback(self):
        calls = []
        def handler(request):
            payload = json.loads(request.content)
            calls.append(payload)
            if len(calls) == 1:
                return httpx.Response(400, text='unsupported response_format')
            if len(calls) == 2:
                return httpx.Response(400, text='unsupported max_tokens')
            return httpx.Response(200, json={'choices': [{'message': {'content': 'Here: ```json\n{"ok":true}\n```'}}]})
        result = await self.gateway(handler).complete(self.config(), replace(self.request(), response_format='json', max_tokens=12))
        self.assertEqual(json.loads(result.content), {'ok': True})
        self.assertIn('response_format', calls[0])
        self.assertNotIn('response_format', calls[1])
        self.assertEqual(calls[2]['max_completion_tokens'], 12)

    async def test_native_json_mode(self):
        for mode, result in ((ApiFormat.ANTHROPIC, {'content': [{'type': 'text', 'text': '{"ok": true}'}]}),
                             (ApiFormat.GEMINI, {'candidates': [{'content': {'parts': [{'text': '{"ok":true}'}]}}]})):
            def handler(request):
                payload = json.loads(request.content)
                if mode == ApiFormat.ANTHROPIC:
                    self.assertIn('JSON object', payload['system'])
                else:
                    self.assertEqual(payload['generationConfig']['responseMimeType'], 'application/json')
                return httpx.Response(200, json=result)
            result = await self.gateway(handler).complete(self.config(mode), replace(self.request(), response_format='json'))
            self.assertEqual(json.loads(result.content), {'ok': True})

    async def test_sse_for_all_protocols(self):
        events_by_mode = {
            ApiFormat.OPENAI_COMPATIBLE: [{'choices': [{'delta': {'content': 'OK'}, 'finish_reason': 'stop'}]}],
            ApiFormat.ANTHROPIC: [{'type': 'message_start', 'message': {'usage': {'input_tokens': 2}}},
                {'type': 'content_block_delta', 'delta': {'type': 'text_delta', 'text': 'OK'}},
                {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn'}, 'usage': {'output_tokens': 3}}],
            ApiFormat.GEMINI: [GEMINI],
        }
        for mode, events in events_by_mode.items():
            def handler(request):
                if mode == ApiFormat.GEMINI:
                    self.assertEqual(request.url.params.get('alt'), 'sse')
                    self.assertIsNone(request.url.params.get('key'))
                return httpx.Response(200, text=''.join(f'data: {json.dumps(e)}\n\n' for e in events))
            chunks = [chunk async for chunk in self.gateway(handler).stream(self.config(mode), self.request())]
            self.assertEqual(''.join(chunk.content for chunk in chunks), 'OK')
            self.assertTrue(chunks[-1].finish_reason)

    async def test_retry_backoff_and_retry_after(self):
        sleep = AsyncMock()
        replies = iter((429, 503, 502, 200))
        def handler(_):
            status = next(replies)
            return httpx.Response(status, json=OPENAI if status == 200 else {})
        await self.gateway(handler, sleep).complete(self.config(), self.request())
        self.assertEqual([item.args[0] for item in sleep.await_args_list], [2, 5, 12])
        sleep.reset_mock()
        replies = iter((429, 200))
        await self.gateway(lambda _: httpx.Response(next(replies), headers={'Retry-After': '7'}, json=OPENAI), sleep).complete(self.config(), self.request())
        sleep.assert_awaited_once_with(7)

    async def test_chinese_diagnostics_and_redirect_is_never_followed(self):
        for status, code, message in ((401, 'auth_error', '无效'), (403, 'auth_error', '无效'), (402, 'insufficient_balance', '余额'),
                                      (404, 'not_found', '模型'), (429, 'rate_limited', '速率'), (302, 'redirect_blocked', '重定向')):
            calls = []
            def handler(request):
                calls.append(request)
                return httpx.Response(status, text=FIXTURE, headers={'Location': 'http://169.254.169.254/'})
            result = await self.gateway(handler).test_connection(self.config())
            self.assertEqual(result['error_code'], code)
            self.assertIn(message, result['message'])
            self.assertNotIn(FIXTURE, result['message'])
            self.assertEqual(len(calls), 1)
            self.assertEqual(json.loads(calls[0].content)['max_tokens'], 8)
        def timeout(request):
            raise httpx.ReadTimeout(FIXTURE, request=request)
        result = await self.gateway(timeout).test_connection(self.config())
        self.assertIn('无法连接', result['message'])
        self.assertEqual(result['error_code'], 'timeout')

    async def test_concurrency_is_bounded(self):
        active = peak = 0
        async def handler(_):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1
            return httpx.Response(200, json=OPENAI)
        gateway = self.gateway(handler)
        await asyncio.gather(*(gateway.complete(self.config(), self.request()) for _ in range(6)))
        self.assertEqual(peak, 2)

    async def test_no_retry_for_auth_balance_or_missing_model(self):
        sleep = AsyncMock()
        for status in (401, 402, 404):
            with self.assertRaises(LLMProviderError):
                await self.gateway(lambda _: httpx.Response(status), sleep).complete(self.config(), self.request())
        sleep.assert_not_awaited()
