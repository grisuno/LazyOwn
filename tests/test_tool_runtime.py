"""Contracts of the unified tool runtime shared by every model transport."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from modules.tool_runtime import (
    ModelCapabilities,
    ToolCall,
    ToolRegistry,
    ToolSpec,
    model_tools,
    normalize_content,
    parse_text_call,
    settle_content,
)


def _echo(text: str = "") -> str:
    """Echo the text argument."""
    return f"echo:{text}"


def _add(limit: int = 20, query: str = "") -> str:
    """Return the coerced arguments."""
    return json.dumps({"limit": limit, "query": query})


def _boom() -> str:
    """Raise on purpose."""
    raise RuntimeError("kaput")


def _never() -> str:
    """Never called."""
    return "no"


_ECHO = ToolSpec(name="echo", description="Echo text.", parameters={"text": {"type": "string"}}, executor=_echo)
_ADD = ToolSpec(
    name="add",
    description="Coerce arguments.",
    parameters={"limit": {"type": "integer", "default": 20}, "query": {"type": "string", "default": ""}},
    executor=_add,
)
_BOOM = ToolSpec(name="boom", description="Fail.", executor=_boom)


class TestRegistry:
    """Registration precedence and mutation contracts."""

    def test_latest_registration_wins(self) -> None:
        registry = ToolRegistry([_ECHO])
        replacement = ToolSpec(name="echo", description="Second.", executor=_echo)
        registry.add(replacement)
        assert registry.get("echo").description == "Second."
        assert len(registry.list()) == 1

    def test_update_preserves_name_and_rejects_rename(self) -> None:
        registry = ToolRegistry([_ECHO])
        assert registry.update("echo", description="Updated.") is True
        assert registry.get("echo").description == "Updated."
        with pytest.raises(TypeError):
            registry.update("echo", name="other")

    def test_remove_and_missing_update(self) -> None:
        registry = ToolRegistry([_ECHO])
        assert registry.update("absent", description="x") is False
        assert registry.remove("echo") is True
        assert registry.remove("echo") is False
        assert registry.get("echo") is None

    def test_case_insensitive_lookup(self) -> None:
        registry = ToolRegistry([_ECHO])
        assert registry.get("ECHO") is not None

    def test_invalid_name_rejected(self) -> None:
        with pytest.raises(TypeError):
            ToolRegistry().add(ToolSpec(name="bad name!"))

    def test_from_mapping_uses_docstrings(self) -> None:
        registry = ToolRegistry.from_mapping({"echo": _echo})
        assert registry.get("echo").description == "Echo the text argument."


class TestModelPolicy:
    """Per-model placement mirrors opencode ``modelTools``."""

    def test_native_capability_selects_transport(self) -> None:
        assert model_tools(ModelCapabilities(native_tools=True)).transport == "native"
        assert model_tools(ModelCapabilities(native_tools=False)).transport == "text"

    def test_websearch_hidden_when_unavailable(self) -> None:
        policy = model_tools(ModelCapabilities(), available={"websearch", "echo"})
        assert "websearch" in policy.hidden
        assert "echo" not in policy.hidden

    def test_websearch_visible_when_available(self) -> None:
        policy = model_tools(ModelCapabilities(websearch=True), available={"websearch"})
        assert "websearch" not in policy.hidden

    def test_code_mode_hides_redundant_command_tool(self) -> None:
        policy = model_tools(
            ModelCapabilities(code_mode=True), available={"run_command", "record_fact"}
        )
        assert policy.hidden == frozenset({"run_command", "websearch"})

    def test_disabled_capability_hides_named_tools(self) -> None:
        policy = model_tools(ModelCapabilities(disabled=frozenset({"boom"})), available={"boom", "echo"})
        assert "boom" in policy.hidden


class TestSnapshot:
    """A snapshot is the immutable tool view of one model request."""

    def test_later_registration_does_not_leak_into_snapshot(self) -> None:
        registry = ToolRegistry([_ECHO])
        snapshot = registry.snapshot()
        registry.add(_ADD)
        assert snapshot.names() == ("echo",)
        assert registry.snapshot().names() == ("add", "echo")

    def test_disabled_tool_not_advertised_and_not_executable(self) -> None:
        registry = ToolRegistry([_ECHO, _ADD])
        policy = model_tools(ModelCapabilities(disabled=frozenset({"echo"})), available=registry.names())
        snapshot = registry.snapshot(policy=policy)
        assert snapshot.names() == ("add",)
        outcome = snapshot.execute(ToolCall(name="echo", arguments={"text": "x"}))
        assert outcome.ok is False
        assert "disabled for this request" in outcome.content

    def test_code_mode_hidden_tool_stays_executable(self) -> None:
        command = ToolSpec(name="run_command", description="Shell.", executor=_echo)
        registry = ToolRegistry([command])
        policy = model_tools(ModelCapabilities(code_mode=True), available=registry.names())
        snapshot = registry.snapshot(policy=policy)
        assert snapshot.names() == ()
        assert snapshot.execute(ToolCall(name="run_command", arguments={"text": "x"})).ok is True

    def test_direct_tool_survives_code_mode_hiding(self) -> None:
        direct = ToolSpec(name="run_command", description="Direct.", executor=_echo, direct=True)
        registry = ToolRegistry([direct])
        policy = model_tools(ModelCapabilities(code_mode=True), available=registry.names())
        assert registry.snapshot(policy=policy).names() == ("run_command",)

    def test_openai_definitions_shape(self) -> None:
        definition = ToolRegistry([_ECHO]).snapshot().openai_tools()[0]
        assert definition["type"] == "function"
        assert definition["function"]["name"] == "echo"
        assert definition["function"]["parameters"]["properties"]["text"]["type"] == "string"

    def test_prompt_catalogue_lists_advertised_tools(self) -> None:
        catalogue = ToolRegistry([_ECHO]).snapshot().prompt_catalogue()
        assert "echo: Echo text." in catalogue


class TestExecutionBoundary:
    """Decode, execute, settle: failures are content, never exceptions."""

    def test_unknown_tool_lists_available(self) -> None:
        outcome = ToolRegistry([_ECHO]).snapshot().execute(ToolCall(name="ghost"))
        assert outcome.ok is False
        assert "not available" in outcome.content
        assert "echo" in outcome.content

    def test_missing_required_argument_is_model_facing(self) -> None:
        spec = ToolSpec(name="need", parameters={"value": {"type": "string"}}, required=("value",), executor=lambda value: value)
        outcome = ToolRegistry([spec]).snapshot().execute(ToolCall(name="need"))
        assert outcome.ok is False
        assert 'Invalid arguments for tool "need"' in outcome.content
        assert "value: missing required argument" in outcome.content
        assert "call the tool again" in outcome.content

    def test_required_with_executor_default_is_not_rejected(self) -> None:
        spec = ToolSpec(
            name="lenient",
            parameters={"value": {"type": "string"}},
            required=("value",),
            executor=lambda value="fallback": value,
        )
        outcome = ToolRegistry([spec]).snapshot().execute(ToolCall(name="lenient"))
        assert outcome.ok is True
        assert outcome.content == "fallback"

    def test_invalid_json_raw_arguments_ask_for_retry(self) -> None:
        outcome = ToolRegistry([_ECHO]).snapshot().execute(ToolCall(name="echo", raw_arguments="{not json"))
        assert outcome.ok is False
        assert "not valid JSON" in outcome.content
        assert "call the tool again" in outcome.content

    def test_raw_arguments_are_decoded(self) -> None:
        outcome = ToolRegistry([_ECHO]).snapshot().execute(
            ToolCall(name="echo", raw_arguments='{"text": "hi"}')
        )
        assert outcome.content == "echo:hi"

    def test_string_integer_is_coerced(self) -> None:
        outcome = ToolRegistry([_ADD]).snapshot().execute(ToolCall(name="add", arguments={"limit": "7"}))
        assert json.loads(outcome.content)["limit"] == 7

    def test_uncoercible_type_is_rejected(self) -> None:
        outcome = ToolRegistry([_ADD]).snapshot().execute(ToolCall(name="add", arguments={"limit": "many"}))
        assert outcome.ok is False
        assert "expected integer" in outcome.content

    def test_sequence_is_not_stringified_for_string_parameter(self) -> None:
        outcome = ToolRegistry([_ECHO]).snapshot().execute(
            ToolCall(name="echo", arguments={"text": ["nmap", "-sV", "10.0.0.5"]})
        )
        assert outcome.ok is False
        assert "expected string, got list" in outcome.content

    def test_mapping_is_not_stringified_for_string_parameter(self) -> None:
        outcome = ToolRegistry([_ECHO]).snapshot().execute(
            ToolCall(name="echo", arguments={"text": {"cmd": "id"}})
        )
        assert outcome.ok is False
        assert "expected string, got dict" in outcome.content

    def test_required_null_is_rejected(self) -> None:
        spec = ToolSpec(
            name="need",
            parameters={"value": {"type": "string"}},
            required=("value",),
            executor=lambda value: value,
        )
        outcome = ToolRegistry([spec]).snapshot().execute(ToolCall(name="need", arguments={"value": None}))
        assert outcome.ok is False
        assert "value: required argument is null" in outcome.content

    def test_required_empty_string_is_rejected(self) -> None:
        spec = ToolSpec(
            name="need",
            parameters={"value": {"type": "string"}},
            required=("value",),
            executor=lambda value: value,
        )
        outcome = ToolRegistry([spec]).snapshot().execute(ToolCall(name="need", arguments={"value": "  "}))
        assert outcome.ok is False
        assert "value: required argument is empty" in outcome.content

    def test_unknown_argument_is_model_facing(self) -> None:
        outcome = ToolRegistry([_ECHO]).snapshot().execute(
            ToolCall(name="echo", arguments={"evil": "x"})
        )
        assert outcome.ok is False
        assert "evil: unknown argument" in outcome.content

    def test_kwargs_executor_accepts_extra_arguments(self) -> None:
        spec = ToolSpec(name="loose", executor=lambda **kwargs: json.dumps(kwargs))
        outcome = ToolRegistry([spec]).snapshot().execute(
            ToolCall(name="loose", arguments={"evil": "x"})
        )
        assert outcome.ok is True
        assert "evil" in outcome.content

    def test_strict_schema_closes_additional_properties(self) -> None:
        assert _ECHO.input_schema()["additionalProperties"] is False

    def test_kwargs_schema_leaves_additional_properties_open(self) -> None:
        spec = ToolSpec(name="loose", executor=lambda **kwargs: json.dumps(kwargs))
        assert "additionalProperties" not in spec.input_schema()

    def test_defaults_are_injected(self) -> None:
        outcome = ToolRegistry([_ADD]).snapshot().execute(ToolCall(name="add"))
        assert json.loads(outcome.content) == {"limit": 20, "query": ""}

    def test_executor_exception_becomes_content(self) -> None:
        outcome = ToolRegistry([_BOOM]).snapshot().execute(ToolCall(name="boom"))
        assert outcome.ok is False
        assert "RuntimeError" in outcome.content
        assert "kaput" in outcome.content

    def test_output_is_bounded_with_count(self) -> None:
        spec = ToolSpec(name="big", executor=lambda: "x" * 5000)
        outcome = ToolRegistry([spec]).snapshot(max_output=1000).execute(ToolCall(name="big"))
        assert outcome.ok is True
        assert outcome.truncated == 4000
        assert "OUTPUT TRUNCATED: 4000 chars" in outcome.content
        assert len(outcome.content) < 1200

    def test_mapping_result_normalizes_to_json(self) -> None:
        assert normalize_content({"a": 1}) == '{"a": 1}'
        assert normalize_content(None) == ""
        assert normalize_content(b"bytes") == "bytes"

    def test_settle_content_without_bound(self) -> None:
        content, truncated = settle_content("abc", 0)
        assert content == "abc"
        assert truncated == 0


class TestCallNormalization:
    """Every transport normalizes into one ToolCall shape."""

    def test_from_openai_object(self) -> None:
        raw = SimpleNamespace(
            id="call_1",
            function=SimpleNamespace(name="echo", arguments='{"text": "x"}'),
        )
        call = ToolCall.from_openai(raw)
        assert call.name == "echo"
        assert call.call_id == "call_1"
        assert call.transport == "native"
        assert call.raw_arguments == '{"text": "x"}'

    def test_from_openai_mapping(self) -> None:
        call = ToolCall.from_openai({"id": "c2", "function": {"name": "add", "arguments": {"limit": 3}}})
        assert call.raw_arguments == '{"limit": 3}'

    def test_from_openai_null_arguments_mean_empty(self) -> None:
        call = ToolCall.from_openai({"id": "c3", "function": {"name": "echo", "arguments": None}})
        assert call.raw_arguments == ""
        outcome = ToolRegistry([_ECHO]).snapshot().execute(call)
        assert outcome.ok is True

    def test_from_text(self) -> None:
        call = ToolCall.from_text({"tool": "echo", "args": {"text": "y"}}, transport="react")
        assert call.name == "echo"
        assert call.arguments == {"text": "y"}
        assert call.transport == "react"

    def test_from_text_rejects_nameless(self) -> None:
        assert ToolCall.from_text({"args": {}}) is None

    def test_transport_parity(self) -> None:
        registry = ToolRegistry([_ECHO])
        snapshot = registry.snapshot()
        native = snapshot.execute(ToolCall(name="echo", raw_arguments='{"text": "same"}'))
        text = snapshot.execute(ToolCall.from_text({"tool": "echo", "args": {"text": "same"}}))
        assert native.content == text.content
        assert native.ok == text.ok


class TestTextParser:
    """The text parser lives once here and serves every text transport."""

    def test_shapes(self) -> None:
        assert parse_text_call('{"tool": "echo", "args": {}}')["tool"] == "echo"
        assert parse_text_call("**Tool Call: `echo`**\n```json\n{}\n```")["tool"] == "echo"
        assert parse_text_call("<function=echo>")["tool"] == "echo"
        assert parse_text_call("prose only") is None

    def test_allowlist(self) -> None:
        assert parse_text_call('{"tool": "echo"}', allowed={"add"}) is None


class TestAgentToolAdapter:
    """The native agent loop uses the same registry and boundary."""

    def test_definition_and_execution(self) -> None:
        from modules.agent_runner import AgentTool

        tool = AgentTool("echo", "Echo text.", _echo, {"text": {"type": "string"}}, required=["text"])
        assert tool.to_api_format()["function"]["name"] == "echo"
        assert tool.execute(text="hello") == "echo:hello"

    def test_execution_error_is_content(self) -> None:
        from modules.agent_runner import AgentTool

        tool = AgentTool("boom", "Fail.", _boom, {})
        assert "RuntimeError" in tool.execute()

    def test_runner_snapshot_is_per_request(self) -> None:
        from modules.agent_runner import AgentRunner, AgentTool

        runner = AgentRunner(SimpleNamespace(model="test", client=None), "sys", max_iterations=1)
        runner.register_tool(AgentTool("echo", "Echo.", _echo, {"text": {"type": "string"}}))
        first = runner.get_tools_for_api()
        runner.register_tool(AgentTool("add", "Add.", _add, {"limit": {"type": "integer"}}))
        second = runner.get_tools_for_api()
        assert [item["function"]["name"] for item in first] == ["echo"]
        assert [item["function"]["name"] for item in second] == ["add", "echo"]


class TestBridgeTransport:
    """LLMBridge routes native and text backends through one registry."""

    @staticmethod
    def _bridge(backend: str):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills"))
        try:
            from lazyown_llm import LLMBridge
        finally:
            sys.path.pop(0)
        bridge = LLMBridge(backend=backend, api_key="test")
        bridge.register_tool("echo", "Echo text.", {"text": {"type": "string"}}, _echo)
        return bridge

    def test_groq_policy_is_native_and_ollama_is_text(self) -> None:
        assert self._bridge("groq")._snapshot().policy.transport == "native"
        assert self._bridge("ollama")._snapshot().policy.transport == "text"

    def test_call_tool_uses_boundary(self) -> None:
        bridge = self._bridge("ollama")
        assert bridge._call_tool("echo", {"text": "z"}) == "echo:z"
        assert "not available" in bridge._call_tool("ghost", {})
