"""Tenant-scoped filesystem resolution for remote Word MCP requests."""

import hmac
from contextvars import ContextVar
from pathlib import Path
from uuid import UUID

from starlette.types import ASGIApp, Receive, Scope, Send

current_tenant_root: ContextVar[Path | None] = ContextVar("current_tenant_root", default=None)
tenant_enforcement_active: ContextVar[bool] = ContextVar("tenant_enforcement_active", default=False)


def resolve_tenant_path(raw_path: str) -> str:
    """Resolve a client path inside the current tenant, or preserve legacy mode."""
    if not tenant_enforcement_active.get():
        return raw_path
    root = current_tenant_root.get()
    if root is None:
        raise ValueError("A tenant context is required for file access")
    if "\x00" in raw_path:
        raise ValueError("Path contains a NUL byte")

    base = root.resolve()
    path = Path(raw_path)
    resolved = (path if path.is_absolute() else base / path).resolve()
    try:
        resolved.relative_to(base)
    except ValueError:
        raise ValueError(f"Path {raw_path!r} is outside the tenant directory") from None
    return str(resolved)


class TenantMiddleware:
    """Validate the trusted tenant header and bind the request to its root."""

    def __init__(self, app: ASGIApp, base_dir: Path, auth_token: str | None = None) -> None:
        self.app = app
        self.base_dir = base_dir.resolve()
        self.auth_token = auth_token.encode() if auth_token else None
        self.session_tenants: dict[str, str] = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope["headers"])
        if self.auth_token is not None:
            authorization = headers.get(b"authorization", b"")
            scheme, _, credentials = authorization.partition(b" ")
            if scheme.lower() != b"bearer" or not hmac.compare_digest(credentials, self.auth_token):
                await _unauthorized(send)
                return

        raw = headers.get(b"x-bcc-tenant-id", b"")
        text = ""
        try:
            text = raw.decode("ascii")
            tenant_id = str(UUID(text))
        except (UnicodeDecodeError, ValueError):
            tenant_id = ""
        if not tenant_id or text.lower() != tenant_id:
            await _bad_tenant_request(send)
            return

        session_id = headers.get(b"mcp-session-id", b"").decode("ascii", errors="ignore")
        bound_tenant = self.session_tenants.get(session_id)
        if bound_tenant is not None and bound_tenant != tenant_id:
            await _session_tenant_mismatch(send)
            return

        root = self.base_dir / tenant_id
        if root.is_symlink() or (root.exists() and not root.is_dir()):
            await _bad_tenant_request(send)
            return
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if root.resolve() != root:
            await _bad_tenant_request(send)
            return
        root.chmod(0o700)
        root_token = current_tenant_root.set(root)
        active_token = tenant_enforcement_active.set(True)

        async def send_with_session(message):
            if message["type"] == "http.response.start":
                response_headers = dict(message.get("headers", []))
                new_session = response_headers.get(b"mcp-session-id", b"").decode("ascii", errors="ignore")
                if new_session:
                    self.session_tenants.setdefault(new_session, tenant_id)
            await send(message)

        try:
            await self.app(scope, receive, send_with_session)
        finally:
            if scope.get("method") == "DELETE" and session_id:
                self.session_tenants.pop(session_id, None)
            tenant_enforcement_active.reset(active_token)
            current_tenant_root.reset(root_token)


async def _bad_tenant_request(send: Send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 400,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": b'{"error":"invalid_tenant"}'})


async def _unauthorized(send: Send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 401,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": b'{"error":"unauthorized"}'})


async def _session_tenant_mismatch(send: Send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 403,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": b'{"error":"session_tenant_mismatch"}'})
