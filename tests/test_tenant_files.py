import asyncio
import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from word_document_server.tools.content_tools import (
    add_picture,
    insert_header_near_text_tool,
    insert_line_or_paragraph_near_text_tool,
    insert_numbered_list_near_text_tool,
    replace_block_between_manual_anchors_tool,
    replace_paragraph_block_below_header_tool,
)
from word_document_server.tools.extended_document_tools import convert_to_pdf
from word_document_server.tools import content_tools
from word_document_server.tools.document_tools import copy_document, list_available_documents
from word_document_server.core.footnotes import add_footnote_robust, delete_footnote_robust
from word_document_server.tools.footnote_tools import (
    add_footnote_after_text,
    add_footnote_after_text_robust,
    add_footnote_before_text,
    add_footnote_before_text_robust,
    add_footnote_enhanced,
    delete_footnote_from_document,
    delete_footnote_from_document_robust,
)
from word_document_server.utils.file_utils import ensure_docx_extension

TENANT_A = "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"
TENANT_B = "b2c3d4e5-f6a7-5b8c-9d0e-1f2a3b4c5d6e"


def _tenant_module():
    return importlib.import_module("word_document_server.utils.tenant_files")


def _activate_tenant(tenant_files, root: Path):
    return (
        tenant_files.current_tenant_root.set(root),
        tenant_files.tenant_enforcement_active.set(True),
    )


def _reset_tenant(tenant_files, tokens) -> None:
    root_token, active_token = tokens
    tenant_files.current_tenant_root.reset(root_token)
    tenant_files.tenant_enforcement_active.reset(active_token)


def test_tenant_paths_are_rooted_and_accept_absolute_paths_inside(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WORD_MCP_MULTI_TENANT", "1")
    tenant_files = _tenant_module()
    root = tmp_path / TENANT_A
    tokens = _activate_tenant(tenant_files, root)
    try:
        assert tenant_files.resolve_tenant_path("same.docx") == str(root / "same.docx")
        assert tenant_files.resolve_tenant_path("~draft.docx") == str(root / "~draft.docx")
        assert tenant_files.resolve_tenant_path(str(root / "inside.docx")) == str(root / "inside.docx")
        assert ensure_docx_extension("same") == str(root / "same.docx")
    finally:
        _reset_tenant(tenant_files, tokens)


def test_tenant_paths_fail_closed_without_context(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WORD_MCP_MULTI_TENANT", "1")
    tenant_files = _tenant_module()
    token = tenant_files.tenant_enforcement_active.set(True)
    try:
        with pytest.raises(ValueError, match="tenant"):
            tenant_files.resolve_tenant_path("same.docx")
    finally:
        tenant_files.tenant_enforcement_active.reset(token)


def test_stdio_and_legacy_transports_ignore_the_http_multi_tenant_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WORD_MCP_MULTI_TENANT", "1")
    tenant_files = _tenant_module()
    assert tenant_files.resolve_tenant_path("../legacy.docx") == "../legacy.docx"


@pytest.mark.parametrize("raw", ["../escape.docx", "bad\x00name.docx"])
def test_tenant_paths_reject_traversal_and_nul(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, raw: str
) -> None:
    monkeypatch.setenv("WORD_MCP_MULTI_TENANT", "1")
    tenant_files = _tenant_module()
    tokens = _activate_tenant(tenant_files, tmp_path / TENANT_A)
    try:
        with pytest.raises(ValueError):
            tenant_files.resolve_tenant_path(raw)
        with pytest.raises(ValueError, match="outside"):
            tenant_files.resolve_tenant_path(str(tmp_path / TENANT_B / "other.docx"))
    finally:
        _reset_tenant(tenant_files, tokens)


def test_tenant_paths_reject_symlink_escape(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WORD_MCP_MULTI_TENANT", "1")
    tenant_files = _tenant_module()
    root = tmp_path / TENANT_A
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (root / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available")
    tokens = _activate_tenant(tenant_files, root)
    try:
        with pytest.raises(ValueError, match="outside"):
            tenant_files.resolve_tenant_path("link/escape.docx")
    finally:
        _reset_tenant(tenant_files, tokens)


def test_legacy_mode_preserves_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WORD_MCP_MULTI_TENANT", raising=False)
    tenant_files = _tenant_module()
    assert tenant_files.resolve_tenant_path("../legacy.docx") == "../legacy.docx"


def test_image_and_pdf_outputs_use_the_tenant_gate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WORD_MCP_MULTI_TENANT", "1")
    tenant_files = _tenant_module()
    root = tmp_path / TENANT_A
    root.mkdir()
    (root / "input.docx").touch()
    tokens = _activate_tenant(tenant_files, root)
    try:
        with pytest.raises(ValueError, match="outside"):
            asyncio.run(add_picture(str(root / "input.docx"), str(tmp_path / TENANT_B / "image.png")))

        monkeypatch.setattr(
            "word_document_server.tools.extended_document_tools.subprocess.run",
            lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout="", stderr="unavailable"),
        )
        with pytest.raises(ValueError, match="outside"):
            asyncio.run(convert_to_pdf(str(root / "input.docx"), str(tmp_path / TENANT_B / "output.pdf")))
    finally:
        _reset_tenant(tenant_files, tokens)


FOOTNOTE_CASES = [
    (add_footnote_after_text, {"search_text": "missing", "footnote_text": "note"}),
    (add_footnote_before_text, {"search_text": "missing", "footnote_text": "note"}),
    (add_footnote_enhanced, {"paragraph_index": 0, "footnote_text": "note"}),
    (delete_footnote_from_document, {"footnote_id": 1}),
    (add_footnote_after_text_robust, {"search_text": "missing", "footnote_text": "note"}),
    (add_footnote_before_text_robust, {"search_text": "missing", "footnote_text": "note"}),
    (delete_footnote_from_document_robust, {"footnote_id": 1}),
]


@pytest.mark.parametrize(("tool", "kwargs"), FOOTNOTE_CASES)
def test_footnote_outputs_cannot_escape_the_tenant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tool, kwargs
) -> None:
    monkeypatch.setenv("WORD_MCP_MULTI_TENANT", "1")
    tenant_files = _tenant_module()
    root = tmp_path / TENANT_A
    root.mkdir()
    (root / "input.docx").touch()
    outside = tmp_path / TENANT_B / "output.docx"
    tokens = _activate_tenant(tenant_files, root)
    try:
        try:
            result = asyncio.run(tool(filename=str(root / "input.docx"), output_filename=str(outside), **kwargs))
        except ValueError as error:
            assert "outside" in str(error)
        else:
            assert "outside" in result
        assert not outside.exists()
    finally:
        _reset_tenant(tenant_files, tokens)


CONTENT_WRAPPER_CASES = [
    (insert_header_near_text_tool, {}),
    (insert_numbered_list_near_text_tool, {}),
    (insert_line_or_paragraph_near_text_tool, {}),
    (replace_paragraph_block_below_header_tool, {"header_text": "Header", "new_paragraphs": ["text"]}),
    (replace_block_between_manual_anchors_tool, {"start_anchor_text": "Start", "new_paragraphs": ["text"]}),
]


@pytest.mark.parametrize(("tool", "kwargs"), CONTENT_WRAPPER_CASES)
def test_content_wrappers_cannot_escape_the_tenant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tool, kwargs
) -> None:
    monkeypatch.setenv("WORD_MCP_MULTI_TENANT", "1")
    tenant_files = _tenant_module()
    root = tmp_path / TENANT_A
    outside = tmp_path / TENANT_B / "input.docx"
    tokens = _activate_tenant(tenant_files, root)
    try:
        with pytest.raises(ValueError, match="outside"):
            asyncio.run(tool(filename=str(outside), **kwargs))
    finally:
        _reset_tenant(tenant_files, tokens)


@pytest.mark.parametrize(
    ("tool", "kwargs"),
    [
        (add_footnote_robust, {"search_text": "missing", "footnote_text": "note"}),
        (delete_footnote_robust, {"footnote_id": 1}),
    ],
)
def test_core_footnote_inputs_cannot_escape_the_tenant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tool, kwargs
) -> None:
    monkeypatch.setenv("WORD_MCP_MULTI_TENANT", "1")
    tenant_files = _tenant_module()
    root = tmp_path / TENANT_A
    outside = tmp_path / TENANT_B / "input.docx"
    tokens = _activate_tenant(tenant_files, root)
    try:
        with pytest.raises(ValueError, match="outside"):
            tool(filename=str(outside), **kwargs)
    finally:
        _reset_tenant(tenant_files, tokens)


@pytest.mark.parametrize("tenant_mode", [False, True])
def test_content_wrappers_preserve_uppercase_extension(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tenant_mode: bool
) -> None:
    captured = {}

    def fake_replace(filename, *args):
        captured["filename"] = filename
        return "ok"

    monkeypatch.setattr(content_tools, "replace_paragraph_block_below_header", fake_replace)
    tenant_files = _tenant_module()
    root = tmp_path / TENANT_A
    if tenant_mode:
        monkeypatch.setenv("WORD_MCP_MULTI_TENANT", "1")
        tokens = _activate_tenant(tenant_files, root)
        filename = str(root / "Report.DOCX")
    else:
        monkeypatch.delenv("WORD_MCP_MULTI_TENANT", raising=False)
        tokens = None
        filename = "Report.DOCX"
    try:
        result = asyncio.run(
            replace_paragraph_block_below_header_tool(filename, "Header", ["text"])
        )
        assert result == "ok"
        assert captured["filename"] == filename
    finally:
        if tokens is not None:
            _reset_tenant(tenant_files, tokens)


def test_copy_default_destination_uses_the_requested_symlink_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WORD_MCP_MULTI_TENANT", "1")
    tenant_files = _tenant_module()
    root = tmp_path / TENANT_A
    archive = root / "archive"
    archive.mkdir(parents=True)
    (archive / "report.docx").write_bytes(b"source")
    (archive / "report_copy.docx").write_bytes(b"keep")
    (root / "current.docx").symlink_to(archive / "report.docx")
    tokens = _activate_tenant(tenant_files, root)
    try:
        result = asyncio.run(copy_document("current.docx"))
        assert "success" not in result.lower() or "current_copy.docx" in result
        assert (root / "current_copy.docx").read_bytes() == b"source"
        assert (archive / "report_copy.docx").read_bytes() == b"keep"
    finally:
        _reset_tenant(tenant_files, tokens)


def test_pdf_default_destination_uses_the_requested_symlink_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WORD_MCP_MULTI_TENANT", "1")
    tenant_files = _tenant_module()
    root = tmp_path / TENANT_A
    archive = root / "archive"
    archive.mkdir(parents=True)
    (archive / "report.docx").write_bytes(b"source")
    (root / "current.docx").symlink_to(archive / "report.docx")
    captured = {}

    def fake_convert(source, destination):
        captured["destination"] = destination
        Path(destination).write_bytes(b"pdf")

    monkeypatch.setitem(sys.modules, "docx2pdf", SimpleNamespace(convert=fake_convert))
    monkeypatch.setattr("word_document_server.tools.extended_document_tools.platform.system", lambda: "Windows")
    tokens = _activate_tenant(tenant_files, root)
    try:
        asyncio.run(convert_to_pdf("current.docx"))
        assert captured["destination"] == str(root / "current.pdf")
    finally:
        _reset_tenant(tenant_files, tokens)


def test_listing_rejects_symlinks_outside_the_tenant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WORD_MCP_MULTI_TENANT", "1")
    tenant_files = _tenant_module()
    root = tmp_path / TENANT_A
    root.mkdir()
    outside = tmp_path / "outside.docx"
    outside.write_bytes(b"secret")
    (root / "link.docx").symlink_to(outside)
    tokens = _activate_tenant(tenant_files, root)
    try:
        result = asyncio.run(list_available_documents("."))
        assert "outside" in result
        assert "2.0 KB" not in result
    finally:
        _reset_tenant(tenant_files, tokens)
