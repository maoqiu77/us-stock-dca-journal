from .base import BaseLLMAdapter, JSON_INSTRUCTION, params, suffix, text


class OpenAICompatibleAdapter(BaseLLMAdapter):
    label = 'chat/completions'

    def __init__(self, responses=False):
        if responses:
            self.label = 'responses'

    def endpoint(self, base, request):
        return suffix(base, 'v1', self.label, custom_path=True)

    def headers(self, value):
        return {'Authorization': f'Bearer {value}'}

    def payload(self, req):
        messages = []
        if req.system_prompt:
            messages.append({'role': 'system', 'content': req.system_prompt})
        for message in req.messages:
            content = message.text
            if message.images:
                content = [{'type': 'text', 'text': message.text}] if message.text else []
                for image in message.images:
                    content.append({'type': 'image_url', 'image_url': {
                        'url': f'data:{image.mime_type};base64,{image.base64_data}', 'detail': image.detail}})
            messages.append({'role': message.role, 'content': content})
        if self.label == 'responses':
            from app.modules.ai_settings import build_responses_payload
            result = build_responses_payload(req.model, messages, max_output_tokens=req.max_tokens)
            result['stream'] = req.stream
            if req.response_format == 'json':
                result['text'] = {'format': {'type': 'json_object'}}
            return result
        modern = req.model.lower().startswith(('gpt-5', 'o1', 'o3', 'o4'))
        token_field = 'max_completion_tokens' if modern else 'max_tokens'
        result = {'model': req.model, 'messages': messages, 'stream': req.stream,
                  **params(req, **{token_field: 'max_tokens'})}
        if not modern:
            result.update(params(req, temperature='temperature'))
        if req.reasoning_effort:
            result['reasoning_effort'] = req.reasoning_effort
        if req.response_format == 'json':
            result['response_format'] = {'type': 'json_object'}
        return result

    def adjust(self, payload, error):
        error = error.lower()
        if not any(word in error for word in ('unsupported', 'not support', 'unknown', 'unrecognized', 'invalid parameter')):
            return False
        if ('response_format' in error or 'json_object' in error):
            if 'response_format' in payload:
                del payload['response_format']
                payload['messages'].insert(0, {'role': 'system', 'content': JSON_INSTRUCTION})
                return True
            if 'text' in payload:
                del payload['text']
                payload['instructions'] = '\n\n'.join(filter(None, [payload.get('instructions'), JSON_INSTRUCTION]))
                return True
        for field in ('max_completion_tokens', 'max_tokens', 'temperature'):
            if field in payload and field in error:
                value = payload.pop(field)
                if field != 'temperature':
                    other = 'max_tokens' if field == 'max_completion_tokens' else 'max_completion_tokens'
                    payload[other] = value
                return True
        return False

    def parse(self, body):
        usage = body.get('usage') or {}
        if self.label == 'responses':
            content = body.get('output_text') or ''.join(text(item.get('content')) for item in body.get('output', []) if item.get('type') == 'message')
            return self.result(content, count_in=usage.get('input_tokens'), count_out=usage.get('output_tokens'), finish=body.get('status'))
        choice = (body.get('choices') or [{}])[0]
        message = choice.get('message') or choice.get('delta') or {}
        return self.result(text(message.get('content')), message.get('reasoning_content') or message.get('reasoning'),
                           usage.get('prompt_tokens'), usage.get('completion_tokens'), choice.get('finish_reason'))

    def parse_event(self, body):
        if self.label != 'responses':
            return self.parse(body)
        kind = body.get('type')
        if kind == 'response.output_text.delta':
            return self.result(body.get('delta', ''))
        if kind in {'response.completed', 'response.incomplete'}:
            result = self.parse(body.get('response', {}))
            return self.result(count_in=result.input_tokens, count_out=result.output_tokens, finish=result.finish_reason)
        return self.result()
