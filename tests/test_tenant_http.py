import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx2
import pytest
from docx import Document
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError

TENANT_A = "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"
TENANT_B = "b2c3d4e5-f6a7-5b8c-9d0e-1f2a3b4c5d6e"


def _tenant_module():
    return __import__("word_document_server.utils.tenant_files", fromlist=["TenantMiddleware"])


async def _request(app: Any, headers: list[tuple[bytes, bytes]]) -> int:
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b""}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await app({"type": "http", "headers": headers}, receive, send)
    return sent[0]["status"]


@pytest.mark.anyio
async def test_tenant_middleware_requires_a_valid_uuid_and_creates_root(tmp_path: Path) -> None:
    async def ok_app(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})

    app = _tenant_module().TenantMiddleware(ok_app, tmp_path)
    assert await _request(app, []) == 400
    assert await _request(app, [(b"x-bcc-tenant-id", b"not-a-uuid")]) == 400
    assert await _request(app, [(b"x-bcc-tenant-id", TENANT_A.encode())]) == 200
    assert (tmp_path / TENANT_A).is_dir()


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_for_port(port: int) -> None:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.1)
    raise TimeoutError("Server did not start on the expected port")


async def _call(url: str, tenant_id: str, tool: str, arguments: dict[str, object]):
    async with Client(
        StreamableHttpTransport(
            url,
            headers={"X-BCC-Tenant-ID": tenant_id, "Authorization": "Bearer word-token"},
        )
    ) as client:
        return await client.call_tool(tool, arguments)


@pytest.mark.anyio
async def test_multi_tenant_http_isolates_documents(tmp_path: Path) -> None:
    legacy = tmp_path / "legacy.docx"
    document = Document()
    document.add_paragraph("Migrated legacy content")
    document.save(legacy)
    tenant_a_dir = tmp_path / TENANT_A
    tenant_a_dir.mkdir()
    shutil.copy2(legacy, tenant_a_dir / "legacy.docx")

    port = _free_port()
    env = os.environ.copy()
    env.update(
        MCP_TRANSPORT="streamable-http",
        MCP_HOST="127.0.0.1",
        PORT=str(port),
        WORD_MCP_MULTI_TENANT="1",
        WORD_MCP_AUTH_TOKEN="word-token",
        WORD_FILES_PATH=str(tmp_path),
        WORD_MCP_ENABLED_TOOLS="create_document,list_available_documents,get_document_text",
    )
    script = Path(__file__).parents[1] / "word_mcp_server.py"
    process = subprocess.Popen([sys.executable, str(script)], cwd=tmp_path, env=env)
    url = f"http://127.0.0.1:{port}/mcp"
    try:
        _wait_for_port(port)
        created = await _call(url, TENANT_A, "create_document", {"filename": "same.docx"})
        assert "created successfully" in str(created.content)

        migrated_a = await _call(url, TENANT_A, "get_document_text", {"filename": "legacy.docx"})
        assert "Migrated legacy content" in str(migrated_a.content)
        migrated_b = await _call(url, TENANT_B, "get_document_text", {"filename": "legacy.docx"})
        assert "does not exist" in str(migrated_b.content)

        listed_a = await _call(url, TENANT_A, "list_available_documents", {"directory": "."})
        assert "same.docx" in str(listed_a.content)
        listed_b = await _call(url, TENANT_B, "list_available_documents", {"directory": "."})
        assert "same.docx" not in str(listed_b.content)

        read_b = await _call(url, TENANT_B, "get_document_text", {"filename": "same.docx"})
        assert "does not exist" in str(read_b.content)
        with pytest.raises(ToolError, match="outside"):
            await _call(
                url,
                TENANT_B,
                "get_document_text",
                {"filename": f"../{TENANT_A}/same.docx"},
            )

        async with httpx2.AsyncClient() as http:
            response = await http.post(
                url,
                headers={"Authorization": "Bearer word-token"},
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            )
        assert response.status_code == 400
    finally:
        process.kill()
        process.wait()

    assert legacy.is_file()
    assert (tmp_path / TENANT_A / "same.docx").is_file()
    assert not (tmp_path / TENANT_B / "same.docx").exists()


def test_nginx_forwards_tenant_header() -> None:
    template = (Path(__file__).parents[1] / "deploy" / "nginx.conf.template").read_text()
    assert "proxy_set_header X-BCC-Tenant-ID $http_x_bcc_tenant_id;" in template


@pytest.mark.anyio
async def test_tenant_middleware_rejects_a_symlinked_tenant_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (root / TENANT_A).symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available")

    async def ok_app(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})

    app = _tenant_module().TenantMiddleware(ok_app, root)
    assert await _request(app, [(b"x-bcc-tenant-id", TENANT_A.encode())]) == 400


@pytest.mark.anyio
async def test_tenant_middleware_restricts_existing_root_permissions(tmp_path: Path) -> None:
    root = tmp_path / TENANT_A
    root.mkdir(mode=0o777)
    root.chmod(0o777)

    async def ok_app(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})

    app = _tenant_module().TenantMiddleware(ok_app, tmp_path)
    assert await _request(app, [(b"x-bcc-tenant-id", TENANT_A.encode())]) == 200
    assert root.stat().st_mode & 0o777 == 0o700


@pytest.mark.anyio
async def test_tenant_middleware_binds_mcp_sessions_to_the_initial_tenant(tmp_path: Path) -> None:
    async def session_app(scope: Any, receive: Any, send: Any) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"mcp-session-id", b"session-1")],
            }
        )

    app = _tenant_module().TenantMiddleware(session_app, tmp_path)
    assert await _request(app, [(b"x-bcc-tenant-id", TENANT_A.encode())]) == 200
    session = (b"mcp-session-id", b"session-1")
    assert await _request(app, [(b"x-bcc-tenant-id", TENANT_A.encode()), session]) == 200
    assert await _request(app, [(b"x-bcc-tenant-id", TENANT_B.encode()), session]) == 403


@pytest.mark.anyio
async def test_tenant_middleware_can_require_bearer_authentication(tmp_path: Path) -> None:
    async def ok_app(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})

    app = _tenant_module().TenantMiddleware(ok_app, tmp_path, auth_token="secret")
    tenant = (b"x-bcc-tenant-id", TENANT_A.encode())
    assert await _request(app, [tenant]) == 401
    assert await _request(app, [tenant, (b"authorization", b"Bearer wrong")]) == 401
    assert await _request(app, [tenant, (b"authorization", b"Bearer secret")]) == 200
