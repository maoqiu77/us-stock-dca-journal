from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal


class ApiFormat(StrEnum):
    OPENAI_COMPATIBLE = "openai_compatible"
    ANTHROPIC = "anthropic"
    GEMINI = "gemini"


@dataclass(frozen=True)
class ImageInput:
    base64_data: str = field(repr=False)
    mime_type: str
    detail: str = "auto"


@dataclass(frozen=True)
class NormalizedMessage:
    role: Literal["user", "assistant"]
    text: str = ""
    images: tuple[ImageInput, ...] = ()


@dataclass(frozen=True)
class NormalizedLLMRequest:
    model: str
    messages: list[NormalizedMessage]
    system_prompt: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    response_format: Literal["text", "json"] = "text"
    stream: bool = False
    reasoning_effort: str | None = None


@dataclass(frozen=True)
class NormalizedLLMResponse:
    content: str = ""
    reasoning_content: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    finish_reason: str | None = None
    raw_endpoint: str | None = None


@dataclass(frozen=True)
class ProviderRuntimeConfig:
    provider_id: str | None
    api_format: ApiFormat
    base_url: str
    api_key: str = field(repr=False)
    model: str
    preset_vendor: str = "custom"
    max_concurrency: int = 3
    capabilities: dict[str, bool] = field(default_factory=dict)
    timeout_seconds: float = 120
    protocol: str | None = None


def from_legacy_messages(messages):
    system = []
    result = []
    for row in messages:
        content = row["content"]
        if row["role"] == "system":
            system.append(content)
            continue
        texts, images = [], []
        if isinstance(content, str):
            texts.append(content)
        else:
            for part in content:
                if part["type"] == "text":
                    texts.append(part["text"])
                elif part["type"] == "image_url":
                    image = part["image_url"]
                    header, _, data = image["url"].partition(",")
                    if not header.startswith("data:image/") or not header.endswith(";base64") or not data:
                        raise ValueError("图片必须使用内嵌 Base64 格式。")
                    images.append(ImageInput(data, header[5:-7], image.get("detail", "auto")))
        role = "assistant" if row["role"] == "assistant" else "user"
        result.append(NormalizedMessage(role, "\n".join(texts), tuple(images)))
    return "\n\n".join(system) or None, result


def is_truncated_finish_reason(reason):
    return reason in {"length", "max_tokens", "MAX_TOKENS", "incomplete"}
