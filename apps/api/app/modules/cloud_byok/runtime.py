"""Bridge existing business calls to tenant-selected cloud providers."""
import asyncio
from dataclasses import replace
from hmac import compare_digest

from fastapi import HTTPException

from app.services.llm.client import LLMGateway
from app.services.llm.errors import LLMProviderError
from app.services.llm.types import ApiFormat, NormalizedLLMRequest, from_legacy_messages, is_truncated_finish_reason, ProviderRuntimeConfig
from app.services.security.crypto import decrypt_secret
from app.services.security.ssrf import SSRFValidationError
from . import store
from .presets import provider_presets
from .schemas import AiProviderCreateRequest, AiProviderTestRequest, AiProviderUpdateRequest, AiRoutingUpdateRequest

GATEWAY = LLMGateway()
FALLBACK = {'chat': ('chat',), 'vision': ('vision', 'chat'), 'quant': ('quant', 'chat'),
            'quant_fast': ('quant_fast', 'quant', 'chat')}
PROTOCOLS = {ApiFormat.OPENAI_COMPATIBLE: 'chat/completions', ApiFormat.ANTHROPIC: 'messages', ApiFormat.GEMINI: 'gemini'}


def _select(scenario, rows, routes):
    candidates = {row['id']: row for row in rows if row['is_active'] and row['api_key_encrypted']
                  and (scenario != 'vision' or row['capabilities'].get('vision'))}
    for slot in FALLBACK[scenario]:
        row = candidates.get(routes.get(f'{slot}_provider_id'))
        if row:
            return row, routes.get(f'{slot}_model') or row['default_model']
    if candidates:
        row = next(iter(candidates.values()))
        return row, row['default_model']
    return None, ''


def _config(row, model, key):
    return ProviderRuntimeConfig(row.get('id'), ApiFormat(row['api_format']), row['base_url'], key, model,
                                 row.get('preset_vendor', 'custom'), row.get('max_concurrency', 3), row.get('capabilities', {}))


def resolve_scenario_runtime(scenario):
    row, model = _select(scenario, *store.snapshot())
    if not row:
        message = '请先配置支持图片的 AI 渠道。' if scenario == 'vision' else '请先在 AI 模型配置中设置并启用渠道。'
        raise HTTPException(400, message)
    return _config(row, model, decrypt_secret(row['api_key_encrypted']))


def call_scenario_llm(scenario, *, messages, max_tokens=None, response_format='text', timeout=120, reasoning_effort=None):
    return complete_config(resolve_scenario_runtime(scenario), messages=messages, max_tokens=max_tokens,
                           response_format=response_format, timeout=timeout, reasoning_effort=reasoning_effort)


def complete_config(config, *, messages, max_tokens=None, response_format='text', timeout=120, reasoning_effort=None):
    from app.modules.ai_settings import CompletionOutcomeUnknownError, IncompleteCompletionError, OpenAICompatibleRequestError
    from app.modules.privacy_policy import ensure_ai_inference_allowed

    ensure_ai_inference_allowed()
    try:
        system, normalized = from_legacy_messages(messages)
        request = NormalizedLLMRequest(config.model, normalized, system_prompt=system, max_tokens=max_tokens,
                                       response_format=response_format, reasoning_effort=reasoning_effort)
        result = asyncio.run(GATEWAY.complete(replace(config, timeout_seconds=timeout), request))
    except SSRFValidationError as exc:
        raise OpenAICompatibleRequestError(str(exc)) from None
    except LLMProviderError as exc:
        error = CompletionOutcomeUnknownError if exc.error_code in {'timeout', 'network_error'} else OpenAICompatibleRequestError
        raise error(exc.message) from None
    except (TypeError, ValueError):
        raise OpenAICompatibleRequestError('AI 请求格式无效。') from None
    if is_truncated_finish_reason(result.finish_reason):
        raise IncompleteCompletionError('模型回答被截断，未作为完整答案保存。')
    return {
        'content': result.content,
        'endpoint': result.raw_endpoint,
        'tokens_in': int(result.input_tokens or 0),
        'tokens_out': int(result.output_tokens or 0),
    }


def load_cloud_legacy_ai_settings():
    row, model = _select('chat', *store.snapshot())
    if not row:
        return {'provider': 'custom', 'protocol': 'auto', 'baseUrl': '', 'complexModel': '', 'simpleModel': '', 'apiKey': ''}
    return {'provider': row['preset_vendor'], 'protocol': _protocol(row), 'baseUrl': row['base_url'],
            'complexModel': model, 'simpleModel': model, 'apiKey': decrypt_secret(row['api_key_encrypted'])}


def _protocol(row):
    return 'responses' if row['api_format'] == ApiFormat.OPENAI_COMPATIBLE and row['base_url'].endswith('/responses') else PROTOCOLS[row['api_format']]


def complete_legacy(**kwargs):
    config = resolve_scenario_runtime('chat')
    if (config.base_url != kwargs['base_url'] or config.model != kwargs['model']
            or not compare_digest(config.api_key, kwargs['api_key'])):
        from app.modules.ai_settings import OpenAICompatibleRequestError
        raise OpenAICompatibleRequestError('AI 配置已更改，请重新发起请求。')
    return complete_config(config, messages=kwargs['messages'], max_tokens=kwargs['max_output_tokens'],
                           timeout=kwargs['timeout'], reasoning_effort=kwargs['reasoning_effort'])


def get_cloud_legacy_ai_settings_public():
    rows, routes = store.snapshot()
    row, model = _select('chat', rows, routes)
    profiles = {}
    for item in rows:
        profiles.setdefault(item['preset_vendor'], _profile(item, item['default_model']))
    if row:
        profiles[row['preset_vendor']] = _profile(row, model)
    active = _profile(row, model)
    return {**active, 'schemaVersion': 3, 'provider': row['preset_vendor'] if row else 'custom', 'model': model,
            'profiles': profiles, 'providers': []}


def _profile(row, model):
    return {'baseUrl': row['base_url'] if row else '', 'protocol': _protocol(row) if row else 'auto',
            'complexModel': model, 'simpleModel': model, 'hasApiKey': bool(row and row['api_key_encrypted']),
            'apiKeyMasked': row['api_key_mask'] if row else '', 'updatedAt': row['updated_at'].isoformat() if row else ''}


def _legacy_payload(payload):
    rows, routes = store.snapshot()
    active, _ = _select('chat', rows, routes)
    vendor = payload.get('provider') or (active['preset_vendor'] if active else 'custom')
    preset = next((item for item in provider_presets() if item['preset_vendor'] == vendor), None)
    if preset is None:
        raise HTTPException(400, '请选择有效的 AI 服务商。')
    saved = active if active and active['preset_vendor'] == vendor else next((row for row in rows if row['preset_vendor'] == vendor), None)
    protocol = payload.get('protocol') or (_protocol(saved) if saved else PROTOCOLS[preset['api_format']])
    formats = {'auto': ApiFormat.OPENAI_COMPATIBLE, 'responses': ApiFormat.OPENAI_COMPATIBLE,
               **{label: mode for mode, label in PROTOCOLS.items()}}
    if protocol not in formats:
        raise HTTPException(400, '请选择有效的 AI 接口协议。')
    base = (payload.get('baseUrl') or (saved or preset)['base_url']).strip().rstrip('/')
    if protocol == 'responses' and base and not base.endswith('/responses'):
        from urllib.parse import urlsplit
        try:
            base += ('/v1' if not urlsplit(base).path else '') + '/responses'
        except ValueError:
            raise HTTPException(400, '请输入有效的 HTTPS Base URL。') from None
    model = payload.get('complexModel') or payload.get('model') or (saved or preset)['default_model']
    return saved, dict(display_name=(saved or preset)['display_name'], preset_vendor=vendor,
                       api_format=formats[protocol], base_url=base, default_model=model,
                       api_key=payload.get('apiKey') or '', capabilities=(saved or preset)['capabilities'])


def _validated(schema, data):
    from pydantic import ValidationError
    try:
        return schema.model_validate(data)
    except ValidationError:
        raise HTTPException(400, '请检查 Base URL、模型名称和 API Key。') from None


def update_cloud_legacy_ai_settings(payload):
    saved, data = _legacy_payload(payload)
    if saved:
        row = store.update_provider(saved['id'], _validated(AiProviderUpdateRequest, data), clear_key=payload.get('clearApiKey', False))
    elif payload.get('clearApiKey'):
        return get_cloud_legacy_ai_settings_public()
    else:
        row = store.create_provider(_validated(AiProviderCreateRequest, data))
    if row.is_active and row.api_key_mask:
        store.update_routing(AiRoutingUpdateRequest(chat_provider_id=row.id, chat_model=None))
    return get_cloud_legacy_ai_settings_public()


def draft_config(payload):
    row = store.provider_data(payload.provider_id) if payload.provider_id else {}
    changes, new_key = store._changes(payload, check_address=False)
    data = {**row, **changes}
    if not data.get('base_url') or not data.get('api_format') or not data.get('default_model'):
        raise HTTPException(400, '请提供接口地址、协议、模型和 API Key。')
    from app.services.security.ssrf import normalize_outbound_url
    try:
        validated_url, _, _ = normalize_outbound_url(data['base_url'], allow_local_http=False)
    except SSRFValidationError as exc:
        raise HTTPException(400, str(exc)) from None
    if not new_key:
        if not row.get('api_key_encrypted') or validated_url != row['base_url'] or data['api_format'] != row['api_format']:
            raise HTTPException(400, '请为当前接口地址和协议填写 API Key。')
        new_key = decrypt_secret(row['api_key_encrypted'])
    if new_key in data['default_model'] or new_key in validated_url:
        raise HTTPException(400, '请只在 API Key 输入框填写密钥。')
    data['base_url'] = validated_url
    return _config(data, data['default_model'], new_key)


async def probe(config):
    try:
        return await GATEWAY.test_connection(config)
    except SSRFValidationError as exc:
        raise HTTPException(400, str(exc)) from None


def test_cloud_legacy_ai_settings(payload):
    saved, data = _legacy_payload(payload)
    if payload.get('clearApiKey'):
        saved = None
        data['api_key'] = ''
    config = draft_config(_validated(AiProviderTestRequest, {**data, 'provider_id': saved['id'] if saved else None}))
    result = asyncio.run(probe(config))
    if not result['ok']:
        raise HTTPException(502, result['message'])
    return {**result, 'models': [], 'baseUrl': config.base_url, 'complexModel': config.model, 'simpleModel': config.model,
            'modelMatched': None, 'modelCount': 0, 'generationOk': True, 'modelResults': {},
            'responsesOk': config.base_url.endswith('/responses'), 'generationEndpoint': _protocol(data)}
