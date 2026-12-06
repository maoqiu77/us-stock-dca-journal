"""Tenant-scoped repository. Only explicit public schemas leave this module via HTTP."""
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException

from app.core.auth import get_active_user_id
from app.services.security.crypto import decrypt_secret, encrypt_secret, mask_secret
from app.services.security.ssrf import SSRFValidationError, validate_outbound_url
from .presets import provider_presets
from .schemas import AiProviderPublic, AiRoutingPublic

SLOTS = ('chat', 'vision', 'quant', 'quant_fast')


@contextmanager
def _session(write=False):
    from sqlalchemy import select, update
    from sqlalchemy.orm import Session
    from app.core.db.engine import get_engine
    from app.core.db.models import User

    uid = get_active_user_id()
    with Session(get_engine()) as session, session.begin():
        if write:
            if session.bind.dialect.name == 'sqlite':
                session.execute(update(User).where(User.id == uid).values(last_login_at=User.last_login_at))
            else:
                session.scalar(select(User.id).where(User.id == uid).with_for_update())
        yield session, uid


def _now():
    return datetime.now(timezone.utc)


def _provider(session, uid, provider_id):
    from sqlalchemy import select
    from app.core.db.models import UserAiProvider as Provider

    row = session.scalar(select(Provider).where(Provider.user_id == uid, Provider.id == str(provider_id)))
    if row is None:
        raise HTTPException(404, 'AI 渠道不存在。')
    return row


def _routing(session, uid):
    from app.core.db.models import UserAiRouting
    return session.get(UserAiRouting, uid)


def _providers(session, uid):
    from sqlalchemy import select
    from app.core.db.models import UserAiProvider as Provider
    return session.scalars(select(Provider).where(Provider.user_id == uid).order_by(Provider.created_at, Provider.id)).all()


def _detach(row):
    return {column.name: getattr(row, column.name) for column in row.__table__.columns}


def list_providers():
    with _session() as (session, uid):
        return [AiProviderPublic.model_validate(row) for row in _providers(session, uid)]


def provider_data(provider_id):
    with _session() as (session, uid):
        return _detach(_provider(session, uid, provider_id))


def snapshot():
    with _session() as (session, uid):
        routing = _routing(session, uid)
        return [_detach(row) for row in _providers(session, uid)], _detach(routing) if routing else {}


def validate_address(value):
    try:
        return validate_outbound_url(value, allow_local_http=False).url
    except SSRFValidationError as exc:
        raise HTTPException(400, str(exc)) from None


def credential(value):
    value = (value or '').strip()
    if value and (not value.isascii() or any(ord(char) < 33 or ord(char) > 126 for char in value)):
        raise HTTPException(400, 'API Key 格式无效。')
    return value


def _changes(payload, check_address=True):
    changes = payload.model_dump(exclude_none=True, exclude={'api_key', 'provider_id'}, mode='json')
    if 'preset_vendor' in changes and changes['preset_vendor'] not in {row['preset_vendor'] for row in provider_presets()}:
        raise HTTPException(400, '请选择有效的 AI 服务商。')
    if check_address and 'base_url' in changes:
        changes['base_url'] = validate_address(changes['base_url'])
    value = credential(payload.api_key.get_secret_value() if payload.api_key else '')
    if value and any(value in str(data) for data in changes.values() if isinstance(data, (str, list))):
        raise HTTPException(400, '请只在 API Key 输入框填写密钥。')
    return changes, value


def create_provider(payload):
    from app.core.db.models import UserAiProvider, UserAiRouting

    changes, value = _changes(payload)
    if not value:
        raise HTTPException(400, '请提供 API Key。')
    encrypted, version = encrypt_secret(value)
    with _session(write=True) as (session, uid):
        row = UserAiProvider(user_id=uid, id=str(uuid4()), api_key_encrypted=encrypted,
                             api_key_mask=mask_secret(value), key_version=version, **changes)
        session.add(row)
        session.flush()
        if row.is_active:
            routing = _routing(session, uid)
            if routing is None:
                routing = UserAiRouting(user_id=uid)
                session.add(routing)
            if routing.chat_provider_id is None:
                routing.chat_provider_id = row.id
            if routing.vision_provider_id is None and row.capabilities.get('vision'):
                routing.vision_provider_id = row.id
            routing.updated_at = _now()
        return AiProviderPublic.model_validate(row)


def _clear_slots(routing, provider_id, slots=SLOTS):
    if routing is not None:
        for slot in slots:
            if getattr(routing, f'{slot}_provider_id') == provider_id:
                setattr(routing, f'{slot}_provider_id', None)
                setattr(routing, f'{slot}_model', None)
                routing.updated_at = _now()


def update_provider(provider_id, payload, *, clear_key=False):
    # Verify ownership before addressing an external host or examining draft fields.
    provider_data(provider_id)
    changes, value = _changes(payload)
    with _session(write=True) as (session, uid):
        row = _provider(session, uid, provider_id)
        if not value and not clear_key and (changes.get('base_url', row.base_url) != row.base_url
                                             or changes.get('api_format', row.api_format) != row.api_format):
            raise HTTPException(400, '修改接口地址或协议时，请重新填写 API Key。')
        if not value and row.api_key_encrypted and not clear_key:
            saved = decrypt_secret(row.api_key_encrypted)
            if any(saved in str(data) for data in changes.values() if isinstance(data, (str, list))):
                raise HTTPException(400, '请只在 API Key 输入框填写密钥。')
        for field, data in changes.items():
            setattr(row, field, data)
        if clear_key:
            row.api_key_encrypted = row.api_key_mask = ''
        elif value:
            row.api_key_encrypted, row.key_version = encrypt_secret(value)
            row.api_key_mask = mask_secret(value)
        routing = _routing(session, uid)
        if not row.is_active or clear_key:
            _clear_slots(routing, row.id)
        elif not row.capabilities.get('vision'):
            _clear_slots(routing, row.id, ('vision',))
        row.updated_at = _now()
        session.flush()
        return AiProviderPublic.model_validate(row)


def delete_provider(provider_id):
    with _session(write=True) as (session, uid):
        row = _provider(session, uid, provider_id)
        _clear_slots(_routing(session, uid), row.id)
        session.flush()
        session.delete(row)


def get_routing():
    with _session() as (session, uid):
        row = _routing(session, uid)
        return AiRoutingPublic.model_validate(row) if row else AiRoutingPublic()


def update_routing(payload):
    from app.core.db.models import UserAiRouting

    changes = payload.model_dump(mode='json', exclude_unset=True)
    with _session(write=True) as (session, uid):
        row = _routing(session, uid)
        if row is None:
            row = UserAiRouting(user_id=uid)
            session.add(row)
        for slot in SLOTS:
            id_field, model_field = f'{slot}_provider_id', f'{slot}_model'
            provider_id = changes.get(id_field, getattr(row, id_field))
            model = changes.get(model_field, getattr(row, model_field))
            if provider_id:
                provider = _provider(session, uid, provider_id)
                if not provider.is_active or not provider.api_key_encrypted:
                    raise HTTPException(400, '请选择已启用且已设置密钥的渠道。')
                if slot == 'vision' and not provider.capabilities.get('vision'):
                    raise HTTPException(400, '截图识别需要支持图片的渠道。')
                if model and decrypt_secret(provider.api_key_encrypted) in model:
                    raise HTTPException(400, '模型名称中不能填写密钥。')
            setattr(row, id_field, provider_id)
            setattr(row, model_field, model if provider_id else None)
        row.updated_at = _now()
        return AiRoutingPublic.model_validate(row)


def _research_public(row):
    return {'schemaVersion': 1, 'hasFredApiKey': bool(row and row.fred_api_key_encrypted),
            'fredApiKeyMasked': row.fred_api_key_mask if row else '', 'updatedAt': row.updated_at.isoformat() if row else ''}


def load_cloud_research_settings(*, private=False):
    from app.core.db.models import UserResearchSetting

    with _session() as (session, uid):
        row = session.get(UserResearchSetting, uid)
        result = _research_public(row)
        if private:
            result['fredApiKey'] = decrypt_secret(row.fred_api_key_encrypted) if row and row.fred_api_key_encrypted else ''
        return result


def update_cloud_research_settings(payload):
    from app.core.db.models import UserResearchSetting

    with _session(write=True) as (session, uid):
        row = session.get(UserResearchSetting, uid)
        if row is None:
            row = UserResearchSetting(user_id=uid, fred_api_key_encrypted='', fred_api_key_mask='')
            session.add(row)
        if payload.get('clearFredApiKey'):
            row.fred_api_key_encrypted = row.fred_api_key_mask = ''
        elif value := credential(payload.get('fredApiKey')):
            row.fred_api_key_encrypted, row.key_version = encrypt_secret(value)
            row.fred_api_key_mask = mask_secret(value)
        row.updated_at = _now()
        return _research_public(row)
