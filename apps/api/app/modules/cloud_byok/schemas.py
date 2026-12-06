from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints

from app.services.llm.types import ApiFormat

ModelName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Address = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProviderCapabilities(StrictInput):
    vision: bool = False
    json_mode: bool = True
    reasoning: bool = False


class AiProviderUpdateRequest(StrictInput):
    display_name: Name | None = None
    preset_vendor: str | None = Field(None, max_length=50)
    api_format: ApiFormat | None = None
    base_url: Address | None = None
    api_key: SecretStr | None = Field(None, max_length=4096)
    default_model: ModelName | None = None
    available_models: list[ModelName] | None = Field(None, max_length=50)
    capabilities: ProviderCapabilities | None = None
    max_concurrency: int | None = Field(None, ge=1, le=20)
    is_active: bool | None = None


class AiProviderCreateRequest(AiProviderUpdateRequest):
    display_name: Name
    preset_vendor: str = "custom"
    api_format: ApiFormat
    base_url: Address
    api_key: SecretStr = Field(max_length=4096)
    default_model: ModelName
    available_models: list[ModelName] = Field(default_factory=list, max_length=50)
    capabilities: ProviderCapabilities = Field(default_factory=ProviderCapabilities)
    max_concurrency: int = Field(3, ge=1, le=20)
    is_active: bool = True


class AiProviderPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    display_name: str
    preset_vendor: str
    api_format: ApiFormat
    base_url: str
    api_key_mask: str
    default_model: str
    available_models: list[str]
    capabilities: ProviderCapabilities
    max_concurrency: int
    is_active: bool
    created_at: datetime
    updated_at: datetime


class AiProviderTestRequest(AiProviderUpdateRequest):
    provider_id: UUID | None = None


class AiProviderTestResponse(BaseModel):
    ok: bool
    latency_ms: int
    api_format: ApiFormat
    model: str
    message: str
    error_code: str | None
    status_code: int | None


class AiRoutingUpdateRequest(StrictInput):
    chat_provider_id: UUID | None = None
    chat_model: ModelName | None = None
    vision_provider_id: UUID | None = None
    vision_model: ModelName | None = None
    quant_provider_id: UUID | None = None
    quant_model: ModelName | None = None
    quant_fast_provider_id: UUID | None = None
    quant_fast_model: ModelName | None = None


class AiRoutingPublic(AiRoutingUpdateRequest):
    model_config = ConfigDict(from_attributes=True)
