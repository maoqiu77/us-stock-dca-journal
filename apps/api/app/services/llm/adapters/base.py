from dataclasses import replace
from urllib.parse import urlsplit

from ..types import NormalizedLLMResponse

JSON_INSTRUCTION = "Return only a valid JSON object without Markdown."


def suffix(base, version, endpoint, *, custom_path=False):
    if base.endswith('/' + endpoint):
        return base
    path = urlsplit(base).path
    return base + ('' if path.endswith('/' + version) or (custom_path and path) else '/' + version) + '/' + endpoint


def text(parts, field='text'):
    if isinstance(parts, str):
        return parts
    return ''.join(part.get(field) or '' for part in (parts or []) if isinstance(part, dict))


def params(request, **fields):
    return {name: getattr(request, attribute) for name, attribute in fields.items() if getattr(request, attribute) is not None}


def json_system(system):
    return '\n\n'.join(filter(None, [system, JSON_INSTRUCTION]))


def merge_response(previous, delta):
    return replace(previous, content=previous.content + delta.content,
                   reasoning_content=(previous.reasoning_content or '') + (delta.reasoning_content or '') or None,
                   input_tokens=delta.input_tokens if delta.input_tokens is not None else previous.input_tokens,
                   output_tokens=delta.output_tokens if delta.output_tokens is not None else previous.output_tokens,
                   finish_reason=delta.finish_reason or previous.finish_reason)


class BaseLLMAdapter:
    def adjust(self, payload, error):
        return False

    def parse_event(self, body):
        return self.parse(body)

    def result(self, content='', reasoning=None, count_in=None, count_out=None, finish=None):
        return NormalizedLLMResponse(content, reasoning, count_in, count_out, finish, self.label)
