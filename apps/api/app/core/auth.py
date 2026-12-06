"""Firebase identity boundary for cloud requests and a fixed local identity."""
from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import json
from threading import Lock
from typing import Any

from anyio.to_thread import run_sync
from fastapi import Header, HTTPException

from app.core import settings


@dataclass(frozen=True)
class CurrentUser:
    id: str
    email: str
    display_name: str = ""


LOCAL_USER = CurrentUser(settings.LOCAL_DEFAULT_USER_ID, settings.LOCAL_DEFAULT_USER_EMAIL, "本地用户")
_current_user: ContextVar[CurrentUser | None] = ContextVar("current_user", default=None)
_token_verifier: Callable[[str], dict[str, Any]] | None = None
_firebase_init_lock = Lock()


@contextmanager
def use_user(user: CurrentUser) -> Iterator[None]:
    marker = _current_user.set(user)
    try:
        yield
    finally:
        _current_user.reset(marker)


def get_active_user() -> CurrentUser:
    if not settings.is_cloud_mode():
        return LOCAL_USER
    user = _current_user.get()
    if user is None:
        raise RuntimeError("Authenticated user context is required in cloud mode")
    return user


def get_active_user_id() -> str:
    return get_active_user().id


def set_token_verifier(verifier: Callable[[str], dict[str, Any]] | None) -> None:
    """Inject a test verifier in-process. No request flag can select it."""
    global _token_verifier
    _token_verifier = verifier


def _unauthorized() -> HTTPException:
    return HTTPException(401, "请重新登录后继续访问。", headers={"WWW-Authenticate": "Bearer"})


def _verify_firebase_id_token(token: str) -> dict[str, Any]:
    import firebase_admin
    from firebase_admin import auth, credentials, exceptions

    project_id = settings.get_firebase_project_id()
    if not project_id:
        raise HTTPException(503, "云端认证尚未配置。")
    app_name = f"stocklab-{project_id}"
    try:
        with _firebase_init_lock:
            try:
                app = firebase_admin.get_app(app_name)
            except ValueError:
                raw = settings.get_firebase_credentials_json()
                path = settings.get_firebase_credentials_path()
                if raw:
                    credential = credentials.Certificate(json.loads(raw))
                elif path:
                    credential = credentials.Certificate(path)
                else:
                    credential = credentials.ApplicationDefault()
                app = firebase_admin.initialize_app(credential, {"projectId": project_id}, name=app_name)
    except (ValueError, TypeError, OSError, exceptions.FirebaseError):
        raise HTTPException(503, "云端认证配置无法加载。") from None

    try:
        return auth.verify_id_token(token, app=app, check_revoked=True)
    except auth.CertificateFetchError:
        raise HTTPException(503, "云端认证服务暂不可用。") from None
    except (auth.InvalidIdTokenError, auth.ExpiredIdTokenError, auth.RevokedIdTokenError,
            auth.UserDisabledError, auth.UserNotFoundError, ValueError):
        raise _unauthorized() from None
    except exceptions.FirebaseError:
        raise HTTPException(503, "云端认证服务暂不可用。") from None


def _verify_user(token: str) -> CurrentUser:
    from app.core.db.users import upsert_user

    project_id = settings.get_firebase_project_id()
    if not project_id:
        raise HTTPException(503, "云端认证尚未配置。")
    try:
        claims = (_token_verifier or _verify_firebase_id_token)(token)
    except ValueError:
        raise _unauthorized() from None
    uid = claims.get("uid") or claims.get("sub")
    if (not isinstance(uid, str) or not 0 < len(uid) <= 128 or uid == LOCAL_USER.id
            or claims.get("aud") != project_id):
        raise _unauthorized()
    user = CurrentUser(uid, str(claims.get("email") or "")[:320], str(claims.get("name") or "")[:200])
    upsert_user(user.id, user.email, user.display_name)
    return user


async def get_current_user(authorization: str | None = Header(default=None)) -> AsyncIterator[CurrentUser]:
    user = LOCAL_USER
    if settings.is_cloud_mode():
        parts = (authorization or "").split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            raise _unauthorized()
        user = await run_sync(_verify_user, parts[1])
    with use_user(user):
        yield user


def require_local_mode() -> None:
    if settings.is_cloud_mode():
        raise HTTPException(403, "云端模式下已禁用该本地专属操作。")


def require_cloud_mode() -> None:
    if not settings.is_cloud_mode():
        raise HTTPException(404, "此接口仅适用于云端模式。")


def require_cloud_async_queue_ready() -> None:
    if settings.is_cloud_mode():
        raise HTTPException(503, "云端异步队列将在阶段三启用。")
