"""In-memory protocol tests for the Aegis MCP server (no Aegis API needed)."""

from __future__ import annotations

from typing import Any

import pytest
from mcp.client import Client

import server

EXPECTED_TOOLS = {
    "list_tickets",
    "get_ticket",
    "add_note",
    "update_status",
    "create_ticket",
    "list_tags",
    "set_tag_color",
    "update_tags",
    "list_checklist",
    "add_checklist_items",
    "update_checklist_item",
    "delete_checklist_item",
    "list_attachments",
    "download_attachment",
    "upload_attachment",
}


def _text(result: Any) -> str:
    return "".join(block.text for block in result.content)


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_lists_every_tool(mode: str) -> None:
    async with Client(server.server, mode=mode) as client:
        result = await client.list_tools()

    assert {tool.name for tool in result.tools} == EXPECTED_TOOLS
    assert all(tool.input_schema["type"] == "object" for tool in result.tools)


async def test_call_returns_the_dispatch_text(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get(path: str, params: dict | None = None) -> Any:
        assert path == "/tags"
        return [{"id": 1, "name": "Aegis", "color": "#123456", "description": None}]

    monkeypatch.setattr(server, "_get", fake_get)
    async with Client(server.server) as client:
        result = await client.call_tool("list_tags", {})

    assert not result.is_error
    assert "Aegis" in _text(result)


async def test_invalid_arguments_are_rejected_before_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    async def must_not_run(name: str, args: dict) -> str:
        raise AssertionError("dispatch called with invalid arguments")

    monkeypatch.setattr(server, "_dispatch", must_not_run)
    async with Client(server.server) as client:
        result = await client.call_tool("get_ticket", {"ticket_id": "not a number"})

    assert result.is_error
    assert _text(result).startswith("Input validation error:")


async def test_api_errors_come_back_as_text(monkeypatch: pytest.MonkeyPatch) -> None:
    async def failing_get(path: str, params: dict | None = None) -> Any:
        raise RuntimeError("API down")

    monkeypatch.setattr(server, "_get", failing_get)
    async with Client(server.server) as client:
        result = await client.call_tool("list_tags", {})

    assert not result.is_error
    assert _text(result) == "Erro: API down"
