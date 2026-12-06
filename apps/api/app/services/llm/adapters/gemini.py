import re
from urllib.parse import quote

from .base import BaseLLMAdapter, params, text


class GeminiAdapter(BaseLLMAdapter):
    label = 'generateContent'

    def endpoint(self, base, req):
        base = re.sub(r'/models/[^/]+:(?:generateContent|streamGenerateContent)$', '', base)
        if not base.endswith(('/v1beta', '/v1')):
            base += '/v1beta'
        model = req.model.removeprefix('models/')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', model):
            raise ValueError('Gemini 模型名称格式无效。')
        action = 'streamGenerateContent?alt=sse' if req.stream else self.label
        return f'{base}/models/{quote(model, safe="")}:{action}'

    def headers(self, value):
        return {'x-goog-api-key': value}

    def payload(self, req):
        contents = []
        for message in req.messages:
            parts = [{'text': message.text}] if message.text else []
            parts.extend({'inlineData': {'mimeType': image.mime_type, 'data': image.base64_data}} for image in message.images)
            contents.append({'role': 'model' if message.role == 'assistant' else 'user', 'parts': parts})
        result = {'contents': contents}
        if req.system_prompt:
            result['systemInstruction'] = {'parts': [{'text': req.system_prompt}]}
        generation = params(req, temperature='temperature', maxOutputTokens='max_tokens')
        if req.response_format == 'json':
            generation['responseMimeType'] = 'application/json'
        if generation:
            result['generationConfig'] = generation
        return result

    def parse(self, body):
        choice = (body.get('candidates') or [{}])[0]
        parts = choice.get('content', {}).get('parts', [])
        usage = body.get('usageMetadata') or {}
        return self.result(text([part for part in parts if not part.get('thought')]),
                           text([part for part in parts if part.get('thought')]) or None,
                           usage.get('promptTokenCount'), usage.get('candidatesTokenCount'), choice.get('finishReason'))
