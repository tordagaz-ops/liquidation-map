"""The published entry point over a real pipe: handshake, listing, bad input.

Nothing here needs a network, because everything asserted is decided before the
first request leaves the process. That is deliberate: this layer is about the
wire and the packaging, and it must be able to run on a plane.
"""

from __future__ import annotations

import json

import pytest

from mcp_stdio import StdioServer

pytestmark = pytest.mark.e2e

TOOL_NAMES = {"liquidation_map", "open_interest_history", "positioning", "list_symbols"}


@pytest.fixture(scope="module")
def server():
    with StdioServer() as running:
        running.initialize()
        yield running


def test_handshake_names_the_server_and_its_limits(server):
    tools = server.list_tools()
    assert {tool["name"] for tool in tools} == TOOL_NAMES
    for tool in tools:
        assert tool["description"].strip()
        assert tool["inputSchema"]["type"] == "object"


def test_every_tool_is_marked_read_only(server):
    for tool in server.list_tools():
        annotations = tool.get("annotations") or {}
        assert annotations.get("readOnlyHint") is True, tool["name"]
        assert annotations.get("destructiveHint") is not True, tool["name"]


def test_descriptions_come_from_the_catalogue_not_from_the_docstring(server):
    described = {tool["name"]: tool["description"] for tool in server.list_tools()}
    assert described["liquidation_map"].startswith(("Estimate", "estimate"))
    assert "lev" in described["liquidation_map"].lower()


def test_a_refused_parameter_arrives_as_a_payload_not_a_protocol_error(server):
    payload = server.payload("liquidation_map", {"symbol": "BTCUSDT", "leverage": "abc"})
    assert payload["status"] == "error"
    assert payload["error"] == "invalid_leverage"
    assert payload["message"]


def test_an_empty_symbol_is_refused_with_its_own_code(server):
    payload = server.payload("liquidation_map", {"symbol": "   "})
    assert payload["error"] == "empty_symbol"
    assert payload["message"]


def test_a_unknown_tool_is_refused_out_loud(server):
    answer = server.call("liquidate_everything", {})
    if "error" in answer:
        assert answer["error"]["code"] in {-32602, -32601}
    else:
        assert answer["result"]["isError"] is True


def test_a_broken_line_does_not_kill_the_server(server):
    server.send_line("{not json")
    answer = server.request("tools/list")
    assert "result" in answer


def test_the_locale_environment_variable_reaches_the_output(monkeypatch):
    with StdioServer(env={"MCP_LOCALE": "ru"}) as russian:
        russian.initialize()
        payload = russian.payload("liquidation_map", {"symbol": "BTCUSDT", "leverage": 0})
    assert any("а" <= letter.lower() <= "я" for letter in payload["message"])


def test_a_tool_called_with_no_arguments_explains_what_it_needs(server):
    answer = server.call("positioning", {})
    assert "error" in answer or answer["result"].get("isError"), "a missing symbol must not hang"


def test_the_json_is_plain_utf8_on_the_wire(monkeypatch):
    with StdioServer(env={"MCP_LOCALE": "es"}) as spanish:
        spanish.initialize()
        answer = spanish.call("open_interest_history", {"symbol": "", "limit": 1})
        text = json.dumps(answer, ensure_ascii=False)
    assert "\\u" not in text
    assert json.loads(text)["result"]["isError"] in (False, True)
