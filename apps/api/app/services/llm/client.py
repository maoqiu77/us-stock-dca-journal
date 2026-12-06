"""All cloud provider requests share this outbound and error boundary."""
import asyncio
from dataclasses import replace
from hashlib import sha256
import json
from time import monotonic

from anyio.to_thread import run_sync

from app.services.security.log_filter import redact_sensitive_text
from app.services.security.ssrf import SSRFValidationError, create_safe_async_client, validate_outbound_url
from .adapters.anthropic import AnthropicAdapter
from .adapters.base import merge_response
from .adapters.gemini import GeminiAdapter
from .adapters.openai_compatible import OpenAICompatibleAdapter
from .errors import LLMProviderError, map_http_error
from .retry import execute_with_retry, parse_retry_after, provider_slot
from .types import ApiFormat, NormalizedLLMRequest, NormalizedLLMResponse, NormalizedMessage, is_truncated_finish_reason


class LLMGateway:
    def __init__(self, *, transport=None, resolver=None, sleep_fn=None):
        self.transport = transport
        self.resolver = resolver
        self.sleep_fn = sleep_fn or asyncio.sleep

    async def _target(self, config):
        return await run_sync(lambda: validate_outbound_url(config.base_url, allow_local_http=False, resolver=self.resolver))

    def _adapter(self, config):
        if config.api_format == ApiFormat.ANTHROPIC:
            return AnthropicAdapter()
        if config.api_format == ApiFormat.GEMINI:
            return GeminiAdapter()
        return OpenAICompatibleAdapter(config.protocol == 'responses' or config.base_url.rstrip('/').endswith('/responses'))

    def _slot(self, config):
        key = config.provider_id or sha256(config.api_key.encode()).hexdigest()
        return provider_slot(key, max(1, min(20, config.max_concurrency)))

    async def _exchange(self, config, request, target):
        import httpx

        adapter = self._adapter(config)
        try:
            url = adapter.endpoint(target.url, request)
            payload = adapter.payload(request)
            timeout = httpx.Timeout(config.timeout_seconds, connect=10, write=30, pool=10)
            async with create_safe_async_client(target=target, timeout=timeout, transport=self.transport) as client:
                for adjustment in range(4):
                    async with client.stream('POST', url, headers=adapter.headers(config.api_key), json=payload) as response:
                        if not response.is_success:
                            raw = await _bounded_body(response, limit=64_000, truncate=True)
                            detail = raw.decode(errors='replace')
                            if response.status_code in {400, 422} and adjustment < 3 and adapter.adjust(payload, detail):
                                continue
                            raise map_http_error(response.status_code, detail, parse_retry_after(response.headers.get('retry-after')))
                        if request.stream:
                            async for event in _sse(response):
                                if event.get('error') or event.get('type') in {'error', 'response.failed'}:
                                    raise LLMProviderError('AI 服务商中断了流式响应。', 'provider_error')
                                yield _sanitize(adapter.parse_event(event), config.api_key)
                        else:
                            body = json.loads(await _bounded_body(response, limit=4_000_000))
                            if body.get('error'):
                                raise LLMProviderError('AI 服务商返回错误。', 'provider_error')
                            yield _sanitize(adapter.parse(body), config.api_key)
                        return
        except httpx.RequestError as exc:
            raise LLMProviderError('无法连接到目标 API 地址，请检查 Base URL 是否可从公网访问。',
                                   'timeout' if isinstance(exc, httpx.TimeoutException) else 'network_error') from None
        except LLMProviderError:
            raise
        except (ValueError, KeyError, IndexError, AttributeError, TypeError):
            raise LLMProviderError('AI 接口请求或响应格式无效，请检查所选协议和模型。', 'invalid_response') from None

    async def complete(self, config, request, *, max_retries=3):
        async def attempt():
            target = await self._target(config)
            async with self._slot(config):
                result = NormalizedLLMResponse(raw_endpoint=self._adapter(config).label)
                async for delta in self._exchange(config, request, target):
                    result = merge_response(result, delta)
                result = _sanitize(result, config.api_key)
                if not result.content.strip() and not is_truncated_finish_reason(result.finish_reason):
                    raise LLMProviderError('模型未返回正文，请检查模型或输出上限。', 'empty_response')
                if request.response_format == 'json' and not is_truncated_finish_reason(result.finish_reason):
                    result = replace(result, content=_json_object(result.content))
                return result
        return await execute_with_retry(attempt, max_retries, self.sleep_fn)

    async def stream(self, config, request):
        # Retry only before publishing a chunk, so a partial stream is never replayed.
        for attempt in range(4):
            emitted = False
            try:
                target = await self._target(config)
                async with self._slot(config):
                    async for chunk in self._exchange(config, replace(request, stream=True), target):
                        emitted = True
                        yield chunk
                return
            except LLMProviderError as exc:
                if emitted or not exc.retryable or attempt == 3:
                    raise
                from .retry import BACKOFF_DELAYS
                await self.sleep_fn(exc.retry_after if exc.retry_after is not None else BACKOFF_DELAYS[attempt])

    async def test_connection(self, config):
        start = monotonic()
        result = {'api_format': config.api_format, 'model': config.model}
        try:
            await self.complete(replace(config, timeout_seconds=30), NormalizedLLMRequest(
                config.model, [NormalizedMessage('user', 'Reply only OK.')], max_tokens=8), max_retries=0)
        except LLMProviderError as exc:
            result.update(ok=False, message=exc.message, error_code=exc.error_code, status_code=exc.status_code)
        else:
            result.update(ok=True, message='连接成功，模型接口可用。', error_code=None, status_code=200)
        return {**result, 'latency_ms': round((monotonic() - start) * 1000)}


async def _bounded_body(response, limit, truncate=False):
    data = bytearray()
    async for chunk in response.aiter_bytes(chunk_size=16_384):
        data.extend(chunk)
        if len(data) > limit:
            if truncate:
                return bytes(data[:limit])
            raise ValueError('response limit')
    return bytes(data)


async def _sse(response):
    lines = []
    size = 0
    async for line in response.aiter_lines():
        size += len(line) + 1
        if size > 4_000_000:
            raise ValueError('stream limit')
        if line.startswith('data:'):
            lines.append(line[5:].lstrip())
        elif not line and lines:
            data = '\n'.join(lines)
            lines.clear()
            if data == '[DONE]':
                return
            yield json.loads(data)
    if lines and lines != ['[DONE]']:
        yield json.loads('\n'.join(lines))


def _sanitize(result, credential):
    # Exact replacement blocks an upstream from echoing credentials in its answer.
    return replace(result, **{name: redact_sensitive_text(value, (credential,)) for name in (
        'content', 'reasoning_content', 'finish_reason') if isinstance(value := getattr(result, name), str)})


def _json_object(text):
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char == '{':
            try:
                value, _ = decoder.raw_decode(text, index)
                return json.dumps(value, ensure_ascii=False, allow_nan=False)
            except (ValueError, RecursionError):
                continue
    raise LLMProviderError('模型未返回有效的 JSON 对象，请检查模型的 JSON 输出能力。', 'invalid_json')
