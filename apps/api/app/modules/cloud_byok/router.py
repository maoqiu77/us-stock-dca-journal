from uuid import UUID

from anyio.to_thread import run_sync
from fastapi import APIRouter, Depends, Response

from app.core.auth import require_cloud_mode
from app.services.security.rate_limit import provider_test
from . import runtime, store
from .presets import provider_presets
from .schemas import (AiProviderCreateRequest, AiProviderPublic, AiProviderTestRequest, AiProviderTestResponse,
                      AiProviderUpdateRequest, AiRoutingPublic, AiRoutingUpdateRequest)

router = APIRouter(prefix='/api', tags=['cloud BYOK'], dependencies=[Depends(require_cloud_mode)])


@router.get('/ai-providers')
def list_ai_providers(response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return {'items': store.list_providers(), 'presets': provider_presets()}


@router.post('/ai-providers', response_model=AiProviderPublic, status_code=201)
def create_ai_provider(payload: AiProviderCreateRequest):
    return store.create_provider(payload)


@router.post('/ai-providers/test', response_model=AiProviderTestResponse, dependencies=[Depends(provider_test)])
async def test_ai_provider(payload: AiProviderTestRequest):
    return await runtime.probe(await run_sync(runtime.draft_config, payload))


@router.get('/ai-providers/{provider_id}', response_model=AiProviderPublic)
def read_ai_provider(provider_id: UUID, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return AiProviderPublic.model_validate(store.provider_data(provider_id))


@router.put('/ai-providers/{provider_id}', response_model=AiProviderPublic)
def update_ai_provider(provider_id: UUID, payload: AiProviderUpdateRequest):
    return store.update_provider(provider_id, payload)


@router.delete('/ai-providers/{provider_id}', status_code=204)
def delete_ai_provider(provider_id: UUID):
    store.delete_provider(provider_id)
    return Response(status_code=204)


@router.get('/ai-routing', response_model=AiRoutingPublic)
def read_ai_routing():
    return store.get_routing()


@router.put('/ai-routing', response_model=AiRoutingPublic)
def put_ai_routing(payload: AiRoutingUpdateRequest):
    return store.update_routing(payload)
