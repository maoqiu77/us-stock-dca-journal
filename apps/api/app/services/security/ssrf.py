"""Resolve once and connect only to the addresses checked by the outbound policy."""
from dataclasses import dataclass
import ipaddress
import re
import socket
from time import monotonic
from urllib.parse import urlsplit, urlunsplit

from app.core import settings


class SSRFValidationError(ValueError):
    pass


@dataclass(frozen=True)
class ValidatedOutboundTarget:
    url: str
    host: str
    port: int
    resolved_ips: tuple[str, ...]


_PUBLIC_ERROR = "AI 接口地址必须指向公网，禁止访问内网、回环或云元数据地址。"
_URL_ERROR = "请输入有效的 HTTPS Base URL，地址中不能包含用户名、密钥、查询参数或片段。"


def normalize_outbound_url(raw_url: str, *, allow_local_http=None) -> tuple[str, str, int]:
    value = raw_url.strip()
    allow_local = not settings.is_cloud_mode() and allow_local_http is not False
    try:
        if not value or re.search(r"[\x00-\x20\x7f\\?#]", value):
            raise ValueError
        parsed = urlsplit(value)
        if not parsed.hostname or "@" in parsed.netloc or "%" in parsed.netloc:
            raise ValueError
        host = parsed.hostname.encode("idna").decode("ascii").lower().rstrip(".")
        if not host or not re.fullmatch(r"[a-z0-9.:-]+", host) or parsed.port == 0:
            raise ValueError
        local = allow_local and host in {"localhost", "127.0.0.1"}
        if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
            raise ValueError
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        raise SSRFValidationError(_URL_ERROR) from None
    if not local and (host in {"metadata", "localhost"} or host.endswith((".localhost", ".local", ".internal"))):
        raise SSRFValidationError(_PUBLIC_ERROR)

    netloc = f"[{host}]" if ":" in host else host
    if parsed.port is not None:
        netloc += f":{port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path.rstrip("/"), "", "")), host, port


def validate_outbound_url(raw_url: str, *, allow_local_http=None, resolver=None) -> ValidatedOutboundTarget:
    url, host, port = normalize_outbound_url(raw_url, allow_local_http=allow_local_http)
    local = not settings.is_cloud_mode() and allow_local_http is not False and host in {"localhost", "127.0.0.1"}

    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    try:
        addresses = [literal] if literal else [
            ipaddress.ip_address(row[4][0])
            for row in (resolver or socket.getaddrinfo)(host, port, type=socket.SOCK_STREAM)
        ]
    except (OSError, ValueError):
        raise SSRFValidationError("无法解析目标域名，请检查 Base URL 是否可从公网访问。") from None
    if not addresses:
        raise SSRFValidationError("无法解析目标域名，请检查 Base URL 是否可从公网访问。")
    for address in addresses:
        ip = getattr(address, "ipv4_mapped", None) or address
        if local and ip.is_loopback:
            continue
        if (not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local
                or ip.is_unspecified or getattr(ip, "is_site_local", False)):
            raise SSRFValidationError(_PUBLIC_ERROR)
    return ValidatedOutboundTarget(url, host, port, tuple(dict.fromkeys(map(str, addresses))))


def _check_origin(target, host, port):
    if host.lower().rstrip(".") != target.host or port != target.port:
        raise SSRFValidationError("已拦截与校验地址不一致的出站请求。")


def _pinned_transport(target, *, asynchronous):
    import httpcore
    import httpx

    class PinnedAsyncBackend(httpcore.AnyIOBackend):
        async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            _check_origin(target, host, port)
            started = monotonic()
            for index, ip in enumerate(target.resolved_ips):
                try:
                    remaining = None if timeout is None else max(0, timeout - (monotonic() - started))
                    return await super().connect_tcp(ip, port, remaining, local_address, socket_options)
                except (httpcore.ConnectError, httpcore.ConnectTimeout):
                    if index == len(target.resolved_ips) - 1:
                        raise

    class PinnedSyncBackend(httpcore.SyncBackend):
        def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            _check_origin(target, host, port)
            started = monotonic()
            for index, ip in enumerate(target.resolved_ips):
                try:
                    remaining = None if timeout is None else max(0, timeout - (monotonic() - started))
                    return super().connect_tcp(ip, port, remaining, local_address, socket_options)
                except (httpcore.ConnectError, httpcore.ConnectTimeout):
                    if index == len(target.resolved_ips) - 1:
                        raise

    # Only the TCP destination is substituted. HTTPX/httpcore retain the URL origin for Host and TLS verification.
    if asynchronous:
        transport = httpx.AsyncHTTPTransport(trust_env=False)
        backend = PinnedAsyncBackend()
    else:
        transport = httpx.HTTPTransport(trust_env=False)
        backend = PinnedSyncBackend()
    pool = transport._pool
    if not hasattr(pool, "_network_backend"):
        raise RuntimeError("Pinned outbound transport is incompatible with the installed HTTP stack")
    pool._network_backend = backend
    return transport


def create_safe_async_client(*, target, timeout=None, transport=None):
    import httpx

    return httpx.AsyncClient(transport=transport if transport is not None else _pinned_transport(target, asynchronous=True),
                             follow_redirects=False, trust_env=False,
                             timeout=timeout if timeout is not None else httpx.Timeout(120, connect=10, write=30, pool=10))


def create_safe_sync_client(*, target, timeout=15, transport=None):
    import httpx

    return httpx.Client(transport=transport if transport is not None else _pinned_transport(target, asynchronous=False),
                        follow_redirects=False, trust_env=False, timeout=timeout)
