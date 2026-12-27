"""Tenant-scoped filesystem resolution for remote Word MCP requests."""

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
    path = Path(raw_path).expanduser()
    resolved = (path if path.is_absolute() else base / path).resolve()
    try:
        resolved.relative_to(base)
    except ValueError:
        raise ValueError(f"Path {raw_path!r} is outside the tenant directory") from None
    return str(resolved)


class TenantMiddleware:
    """Validate the trusted tenant header and bind the request to its root."""

    def __init__(self, app: ASGIApp, base_dir: Path) -> None:
        self.app = app
        self.base_dir = base_dir.resolve()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        raw = dict(scope["headers"]).get(b"x-bcc-tenant-id", b"")
        text = ""
        try:
            text = raw.decode("ascii")
            tenant_id = str(UUID(text))
        except (UnicodeDecodeError, ValueError):
            tenant_id = ""
        if not tenant_id or text.lower() != tenant_id:
            await _bad_tenant_request(send)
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
        try:
            await self.app(scope, receive, send)
        finally:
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
