from .base import BaseLLMAdapter, json_system, params, suffix, text


class AnthropicAdapter(BaseLLMAdapter):
    label = 'messages'

    def endpoint(self, base, request):
        return suffix(base, 'v1', 'messages')

    def headers(self, value):
        return {'x-api-key': value, 'anthropic-version': '2023-06-01'}

    def payload(self, req):
        messages = []
        for message in req.messages:
            parts = [{'type': 'text', 'text': message.text}] if message.text else []
            parts.extend({'type': 'image', 'source': {'type': 'base64', 'media_type': image.mime_type, 'data': image.base64_data}}
                         for image in message.images)
            messages.append({'role': message.role, 'content': parts})
        result = {'model': req.model, 'messages': messages, 'stream': req.stream,
                  'max_tokens': req.max_tokens or 4096, **params(req, temperature='temperature')}
        system = json_system(req.system_prompt) if req.response_format == 'json' else req.system_prompt
        if system:
            result['system'] = system
        return result

    def parse(self, body):
        blocks = body.get('content', [])
        usage = body.get('usage') or {}
        return self.result(text([part for part in blocks if part.get('type') == 'text']),
                           text([part for part in blocks if part.get('type') == 'thinking'], 'thinking') or None,
                           usage.get('input_tokens'), usage.get('output_tokens'), body.get('stop_reason'))

    def parse_event(self, body):
        event = body.get('type')
        if event == 'message_start':
            return self.parse(body.get('message', {}))
        if event == 'content_block_delta':
            delta = body.get('delta', {})
            return self.result(delta.get('text', ''), delta.get('thinking'))
        if event == 'message_delta':
            return self.parse({**body, 'stop_reason': body.get('delta', {}).get('stop_reason')})
        return self.result()
