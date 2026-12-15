"""Unified tool runtime shared by every model transport.

Ported from opencode's tool method: one registry owns the tool
definitions, every model request captures an immutable snapshot, a
per-model policy chooses the transport and the visible/direct sets, and
one execution boundary validates arguments, normalizes and bounds the
output, and returns failures as model-facing content instead of raising.

Transports only move bytes. Native OpenAI-compatible function calls, the
JSON text protocol used by completion-only backends and ReAct-style text
all normalize into the same :class:`ToolCall` and settle through
:meth:`ToolSnapshot.execute`, so a tool behaves identically on every
model.
"""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace

DEFAULT_MAX_OUTPUT = 3000
MAX_REPORTED_ISSUES = 5
TRUNCATION_TEMPLATE = "\n\n[... OUTPUT TRUNCATED: {cut} chars omitted to save memory ...]"
CODE_MODE_REDUNDANT = frozenset({"run_command"})
_TOOL_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]{1,40}$", re.IGNORECASE)
_SCALAR_TYPES = frozenset({"string", "integer", "number", "boolean", "array", "object"})


@dataclass(frozen=True)
class ToolSpec:
    """One tool's complete model-facing definition and executor.

    Attributes:
        name: Tool name as advertised to the model.
        description: What the tool does, shown verbatim.
        parameters: Mapping of argument name to a JSON-schema-like property.
        required: Argument names the model should always send.
        executor: Python callable receiving keyword arguments.
        namespace: Optional group; the advertised name flattens to
            ``<namespace>_<name>``.
        codemode: Whether a Code Mode request may call it from a program.
        direct: Whether it must stay on the provider's native tool list.
    """

    name: str
    description: str = ""
    parameters: Mapping[str, Mapping[str, object]] = field(default_factory=dict)
    required: tuple[str, ...] = ()
    executor: Callable[..., object] | None = None
    namespace: str = ""
    codemode: bool = True
    direct: bool = False

    @property
    def effective_name(self) -> str:
        """Return the advertised name, flattened as ``<namespace>_<name>``."""
        return f"{self.namespace}_{self.name}" if self.namespace else self.name

    def input_schema(self) -> dict[str, object]:
        """Return the JSON schema advertised for the tool's arguments."""
        schema: dict[str, object] = {
            "type": "object",
            "properties": {str(key): dict(value) for key, value in self.parameters.items()},
            "required": list(self.required),
        }
        if not _accepts_arbitrary_arguments(self.executor):
            signature = _executor_signature(self.executor)
            declared = {str(key) for key in self.parameters}
            named: set[str] = set()
            if signature is not None:
                named = {
                    name
                    for name, parameter in signature.parameters.items()
                    if parameter.kind
                    in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
                }
            if named <= declared:
                schema["additionalProperties"] = False
        return schema

    def openai_definition(self) -> dict[str, object]:
        """Return the OpenAI-compatible function definition for this tool."""
        return {
            "type": "function",
            "function": {
                "name": self.effective_name,
                "description": self.description,
                "parameters": self.input_schema(),
            },
        }

    def catalogue_line(self) -> str:
        """Return the compact text-protocol line for completion models."""
        schema = json.dumps(self.input_schema(), default=str)
        return f"  {self.effective_name}: {self.description} Parameters: {schema}"


@dataclass(frozen=True)
class ToolCall:
    """One model-requested tool invocation, normalized across transports.

    Attributes:
        name: Requested tool name.
        arguments: Already-decoded arguments when the transport provides them.
        call_id: Provider call id, echoed in native tool-result messages.
        transport: ``native``, ``text`` or ``react``.
        raw_arguments: Undecoded argument string from native protocols.
    """

    name: str
    arguments: Mapping[str, object] = field(default_factory=dict)
    call_id: str = ""
    transport: str = "native"
    raw_arguments: str = ""

    @classmethod
    def from_openai(cls, tool_call: object) -> ToolCall:
        """Normalize one OpenAI-style tool call object or dict.

        Args:
            tool_call: SDK object or mapping with ``id`` and ``function``.

        Returns:
            The normalized call; arguments stay raw until execution.
        """
        function = _member(tool_call, "function", None) or {}
        raw = _member(function, "arguments", "")
        if raw is None:
            raw = ""
        if not isinstance(raw, str):
            raw = json.dumps(raw, default=str) if raw else ""
        return cls(
            name=str(_member(function, "name", "") or ""),
            call_id=str(_member(tool_call, "id", "") or ""),
            transport="native",
            raw_arguments=raw,
        )

    @classmethod
    def from_text(cls, data: Mapping[str, object] | None, transport: str = "text") -> ToolCall | None:
        """Normalize a parsed text-protocol decision.

        Args:
            data: Mapping with ``tool``/``name`` and ``args``/``arguments``.
            transport: Transport label stored on the call.

        Returns:
            The normalized call, or ``None`` when no tool name is present.
        """
        if not isinstance(data, Mapping):
            return None
        name = str(data.get("tool") or data.get("name") or "").strip()
        if not name:
            return None
        args = data.get("args")
        if not isinstance(args, Mapping):
            args = data.get("arguments")
        if not isinstance(args, Mapping):
            args = {}
        return cls(name=name, arguments=dict(args), transport=transport)


@dataclass(frozen=True)
class ToolOutcome:
    """The settled result of one tool call, always safe to show the model.

    Attributes:
        name: Tool name that was invoked.
        call_id: Provider call id echoed from the request.
        ok: Whether the call executed without a failure.
        content: Normalized, bounded model-facing content.
        truncated: Characters omitted by output bounding.
    """

    name: str
    call_id: str
    ok: bool
    content: str
    truncated: int = 0


@dataclass(frozen=True)
class ModelCapabilities:
    """What one model can do, which decides how tools reach it.

    Attributes:
        native_tools: The backend speaks OpenAI-style function calling.
        code_mode: The request runs programmatic tool calling.
        websearch: A web search tool is available.
        disabled: Tool names turned off by configuration: hidden from the
            catalogue and refused at execution.
    """

    native_tools: bool = True
    code_mode: bool = False
    websearch: bool = False
    disabled: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ToolPolicy:
    """Per-model placement decided before a request is rendered.

    Attributes:
        transport: ``native`` for function calling, ``text`` otherwise.
        hidden: Tools removed from the advertised catalogue.
        direct: Tools that stay on the native list even in Code Mode.
        denied: Tools the model must not execute even when it names them.
    """

    transport: str = "native"
    hidden: frozenset[str] = frozenset()
    direct: frozenset[str] = frozenset()
    denied: frozenset[str] = frozenset()


def model_tools(capabilities: ModelCapabilities | None = None, available: Iterable[str] = ()) -> ToolPolicy:
    """Decide the transport and catalogue placement for one model request.

    Mirrors opencode's ``modelTools``: the model's capabilities, not its
    provider name, choose the transport; unavailable tools are hidden; a
    Code Mode request hides the tools its program makes redundant.

    Args:
        capabilities: Model capabilities; defaults to native tools.
        available: Tool names registered for the request.

    Returns:
        The resolved policy.
    """
    caps = capabilities or ModelCapabilities()
    names = {str(name) for name in available}
    hidden = set(caps.disabled)
    if not caps.websearch:
        hidden.add("websearch")
    if caps.code_mode:
        hidden |= names & CODE_MODE_REDUNDANT
    return ToolPolicy(
        transport="native" if caps.native_tools else "text",
        hidden=frozenset(hidden),
        denied=frozenset(str(name) for name in caps.disabled),
    )


class ToolRegistry:
    """The single home of tool definitions for a scope.

    Registration is idempotent per effective name: the latest valid
    registration wins, updates preserve the name and namespace, and
    removal reveals nothing because the registry holds one definition
    per name.
    """

    def __init__(self, tools: Iterable[ToolSpec] = ()) -> None:
        """Create a registry, optionally seeded with definitions.

        Args:
            tools: Initial tool specs.
        """
        self._tools: dict[str, ToolSpec] = {}
        for spec in tools:
            self.add(spec)

    @classmethod
    def from_mapping(cls, tools: Mapping[str, Callable[..., object]]) -> ToolRegistry:
        """Build a registry from a legacy ``{name: callable}`` mapping.

        Args:
            tools: Executor mapping; docstrings become descriptions.

        Returns:
            A new registry.
        """
        return cls(
            ToolSpec(
                name=str(name),
                description=str(getattr(func, "__doc__", "") or "").strip(),
                executor=func,
            )
            for name, func in tools.items()
        )

    def add(self, spec: ToolSpec) -> ToolSpec:
        """Register one tool, replacing any earlier definition of the name.

        Args:
            spec: Complete tool definition.

        Returns:
            The registered spec.

        Raises:
            TypeError: When the name is invalid or the executor is not callable.
        """
        if not _TOOL_NAME_RE.match(spec.effective_name):
            raise TypeError(f"invalid tool name: {spec.effective_name!r}")
        if spec.executor is not None and not callable(spec.executor):
            raise TypeError(f"tool {spec.effective_name!r} executor is not callable")
        self._tools[spec.effective_name] = spec
        return spec

    def update(self, name: str, **changes: object) -> bool:
        """Update one registered tool in place.

        Args:
            name: Registered effective name.
            **changes: Fields to replace; ``name`` and ``namespace`` are immutable.

        Returns:
            True when the tool existed and was updated.
        """
        current = self.get(name)
        if current is None:
            return False
        forbidden = {"name", "namespace"} & set(changes)
        if forbidden:
            raise TypeError(f"cannot rename a tool registration: {sorted(forbidden)}")
        self._tools[current.effective_name] = replace(current, **changes)  # type: ignore[arg-type]
        return True

    def remove(self, name: str) -> bool:
        """Remove one tool by effective name.

        Args:
            name: Registered effective name.

        Returns:
            True when a definition was removed.
        """
        current = self.get(name)
        if current is None:
            return False
        del self._tools[current.effective_name]
        return True

    def get(self, name: str) -> ToolSpec | None:
        """Return one tool by name, exact match first then case-insensitive."""
        key = str(name or "")
        spec = self._tools.get(key)
        if spec is not None:
            return spec
        folded = key.casefold()
        for candidate in self._tools.values():
            if candidate.effective_name.casefold() == folded:
                return candidate
        return None

    def list(self) -> tuple[ToolSpec, ...]:
        """Return every registered tool in stable name order."""
        return tuple(sorted(self._tools.values(), key=lambda spec: spec.effective_name))

    def names(self) -> tuple[str, ...]:
        """Return every registered effective name in stable order."""
        return tuple(spec.effective_name for spec in self.list())

    def snapshot(self, policy: ToolPolicy | None = None, max_output: int = DEFAULT_MAX_OUTPUT) -> ToolSnapshot:
        """Capture what one model request sees and may execute.

        Later registry changes do not affect the returned snapshot.

        Args:
            policy: Placement decision; defaults to :func:`model_tools`.
            max_output: Output bound in characters (0 disables it).

        Returns:
            An immutable request snapshot.
        """
        resolved = policy or model_tools(available=self.names())
        executors = {spec.effective_name: spec for spec in self._tools.values()}
        direct = {spec.effective_name for spec in executors.values() if spec.direct}
        hidden = set(resolved.hidden) - direct
        effective = replace(resolved, hidden=frozenset(hidden), direct=frozenset(direct | set(resolved.direct)))
        visible = tuple(spec for spec in self.list() if spec.effective_name not in hidden)
        return ToolSnapshot(tools=visible, policy=effective, max_output=max(0, int(max_output)), executors=executors)


@dataclass(frozen=True)
class ToolSnapshot:
    """The immutable tool view of one model request.

    Attributes:
        tools: Advertised definitions after policy filtering.
        policy: The placement decision that produced the view.
        max_output: Output bound in characters (0 disables it).
        executors: Every registered spec captured at snapshot time.
    """

    tools: tuple[ToolSpec, ...]
    policy: ToolPolicy
    max_output: int
    executors: Mapping[str, ToolSpec]

    def names(self) -> tuple[str, ...]:
        """Return the advertised tool names."""
        return tuple(spec.effective_name for spec in self.tools)

    def get(self, name: str) -> ToolSpec | None:
        """Return one captured tool by name, exact then case-insensitive."""
        key = str(name or "")
        spec = self.executors.get(key)
        if spec is not None:
            return spec
        folded = key.casefold()
        for candidate in self.executors.values():
            if candidate.effective_name.casefold() == folded:
                return candidate
        return None

    def openai_tools(self) -> list[dict[str, object]]:
        """Return the advertised definitions in OpenAI function format."""
        return [spec.openai_definition() for spec in self.tools]

    def prompt_catalogue(self) -> str:
        """Return the advertised catalogue as text-protocol prompt lines."""
        return "\n".join(spec.catalogue_line() for spec in self.tools)

    def parse(self, reply: str, extra_allowed: Iterable[str] = ()) -> ToolCall | None:
        """Parse one text-protocol reply into a normalized call.

        Args:
            reply: Raw model reply.
            extra_allowed: Additional names accepted besides the advertised set.

        Returns:
            The normalized call, or ``None`` when the reply carries none.
        """
        allowed = set(self.names()) | {str(name) for name in extra_allowed}
        return ToolCall.from_text(parse_text_call(reply, allowed=allowed))

    def execute(self, call: ToolCall, max_output: int = 0) -> ToolOutcome:
        """Settle one call: validate, execute, normalize, bound, never raise.

        Args:
            call: Normalized invocation.
            max_output: Per-call bound; 0 uses the snapshot bound.

        Returns:
            The settled outcome, with failures as model-facing content.
        """
        spec = self.get(call.name)
        if spec is None:
            return ToolOutcome(
                name=call.name,
                call_id=call.call_id,
                ok=False,
                content=(
                    f"Tool {call.name!r} is not available in this request. "
                    f"Available tools: {', '.join(self.names()) or 'none'}."
                ),
            )
        if spec.effective_name in self.policy.denied:
            return ToolOutcome(
                name=spec.effective_name,
                call_id=call.call_id,
                ok=False,
                content=f"Tool {spec.effective_name!r} is disabled for this request.",
            )
        arguments, problem = _decode_arguments(spec, call)
        if problem:
            return ToolOutcome(name=spec.effective_name, call_id=call.call_id, ok=False, content=problem)
        if spec.executor is None:
            return ToolOutcome(
                name=spec.effective_name,
                call_id=call.call_id,
                ok=False,
                content=f"Tool {spec.effective_name!r} has no executor in this request.",
            )
        try:
            result = spec.executor(**arguments)
        except TypeError as exc:
            return ToolOutcome(
                name=spec.effective_name,
                call_id=call.call_id,
                ok=False,
                content=f"Parameter error invoking {spec.effective_name}: {exc}",
            )
        except Exception as exc:  # noqa: BLE001 - the boundary is the last resort
            return ToolOutcome(
                name=spec.effective_name,
                call_id=call.call_id,
                ok=False,
                content=f"Tool error in {spec.effective_name}: {type(exc).__name__}: {exc}"[:500],
            )
        content, truncated = settle_content(result, max_output or self.max_output)
        return ToolOutcome(
            name=spec.effective_name, call_id=call.call_id, ok=True, content=content, truncated=truncated
        )


def execute_spec(spec: ToolSpec, call: ToolCall, max_output: int = DEFAULT_MAX_OUTPUT) -> ToolOutcome:
    """Execute one tool definition without a request snapshot.

    Args:
        spec: The tool to run.
        call: Normalized invocation.
        max_output: Output bound in characters (0 disables it).

    Returns:
        The settled outcome.
    """
    snapshot = ToolSnapshot(
        tools=(spec,),
        policy=ToolPolicy(),
        max_output=max(0, int(max_output)),
        executors={spec.effective_name: spec},
    )
    return snapshot.execute(call)


def settle_content(result: object, max_output: int = DEFAULT_MAX_OUTPUT) -> tuple[str, int]:
    """Normalize one executor result and bound its size.

    Args:
        result: Any executor return value.
        max_output: Character bound; 0 keeps the full text.

    Returns:
        ``(content, truncated)`` with the omitted character count.
    """
    content = normalize_content(result)
    limit = max(0, int(max_output))
    if limit and len(content) > limit:
        cut = len(content) - limit
        return content[:limit] + TRUNCATION_TEMPLATE.format(cut=cut), cut
    return content, 0


def normalize_content(value: object) -> str:
    """Coerce one executor result into model-facing text.

    Args:
        value: Executor return value.

    Returns:
        A string; mappings and sequences become JSON, bytes decode, and
        ``None`` becomes the empty string.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, (Mapping, list, tuple)):
        try:
            return json.dumps(value, default=str, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def scalar_defaults(schema: Mapping[str, object] | None) -> dict[str, object]:
    """Extract scalar defaults from a schema's top-level properties.

    Args:
        schema: JSON-schema-like mapping.

    Returns:
        Mapping of property name to default for string, integer, number
        and boolean properties.
    """
    properties = (schema or {}).get("properties")
    if not isinstance(properties, Mapping):
        return {}
    out: dict[str, object] = {}
    for name, raw in properties.items():
        if not isinstance(raw, Mapping) or "default" not in raw:
            continue
        value = raw.get("default")
        if isinstance(value, (str, int, float, bool)):
            out[str(name)] = value
    return out


def apply_defaults(args: Mapping[str, object] | None, schema: Mapping[str, object] | None) -> dict[str, object]:
    """Merge scalar defaults into arguments without overwriting values.

    Args:
        args: Model-supplied arguments.
        schema: Resolved tool schema.

    Returns:
        A new mapping with missing or empty scalar arguments filled in.
    """
    merged = dict(args or {})
    for name, value in scalar_defaults(schema).items():
        current = merged.get(name)
        if current is None or current == "":
            merged[name] = value
    return merged


def _member(obj: object, key: str, default: object = "") -> object:
    """Read ``key`` from a mapping or an SDK object."""
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _decode_arguments(spec: ToolSpec, call: ToolCall) -> tuple[dict[str, object], str]:
    """Decode, coerce and default a call's arguments against the spec.

    Args:
        spec: Tool being invoked.
        call: Normalized invocation.

    Returns:
        ``(arguments, problem)``; ``problem`` is a model-facing error
        string when the arguments cannot be used.
    """
    raw = dict(call.arguments or {})
    if not raw and call.raw_arguments:
        try:
            parsed = json.loads(call.raw_arguments or "{}")
        except ValueError as exc:
            return {}, (
                f'Invalid arguments for tool "{spec.effective_name}": the arguments are not valid JSON '
                f"({exc}).\n\nUpdate the arguments and call the tool again."
            )
        if not isinstance(parsed, dict):
            return {}, (
                f'Invalid arguments for tool "{spec.effective_name}": expected a JSON object, '
                f"got {type(parsed).__name__}.\n\nUpdate the arguments and call the tool again."
            )
        raw = parsed
    issues: list[tuple[str, str]] = []
    defaulted = _defaulted_parameters(spec.executor)
    for key in spec.required:
        if key not in raw:
            if key in defaulted:
                continue
            issues.append((key, "missing required argument"))
            continue
        value = raw[key]
        schema = spec.parameters.get(key)
        declared = str(schema.get("type", "") or "") if isinstance(schema, Mapping) else ""
        if value is None:
            issues.append((key, "required argument is null"))
        elif declared == "string" and isinstance(value, str) and not value.strip():
            issues.append((key, "required argument is empty"))
    if not _accepts_arbitrary_arguments(spec.executor):
        signature = _executor_signature(spec.executor)
        known = {str(key) for key in spec.parameters}
        if signature is not None:
            known |= {
                name
                for name, parameter in signature.parameters.items()
                if parameter.kind
                in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
            }
        for key in raw:
            if key not in known:
                issues.append((key, "unknown argument"))
    for key, value in list(raw.items()):
        schema = spec.parameters.get(key)
        if not isinstance(schema, Mapping):
            continue
        coerced, issue = _coerce_scalar(value, schema)
        if issue:
            issues.append((key, issue))
        else:
            raw[key] = coerced
    raw = apply_defaults(raw, spec.input_schema())
    if issues:
        return {}, format_argument_issues(spec.effective_name, issues, raw)
    return raw, ""


def _executor_signature(executor: Callable[..., object] | None) -> inspect.Signature | None:
    """Return an executor's signature, or None when it cannot be inspected."""
    if executor is None:
        return None
    try:
        return inspect.signature(executor)
    except (TypeError, ValueError):
        return None


def _accepts_arbitrary_arguments(executor: Callable[..., object] | None) -> bool:
    """Return whether an executor declares ``**kwargs``."""
    signature = _executor_signature(executor)
    if signature is None:
        return False
    return any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in signature.parameters.values()
    )


def _defaulted_parameters(executor: Callable[..., object] | None) -> set[str]:
    """Return the executor's parameters that carry a default value."""
    signature = _executor_signature(executor)
    if signature is None:
        return set()
    return {
        name
        for name, parameter in signature.parameters.items()
        if parameter.default is not inspect.Parameter.empty
        and parameter.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    }


def _coerce_scalar(value: object, schema: Mapping[str, object]) -> tuple[object, str]:
    """Check one argument against its declared scalar type, coercing leniently.

    Args:
        value: Model-supplied argument value.
        schema: Declared property schema.

    Returns:
        ``(value, issue)``; ``issue`` is empty on success.
    """
    declared = str(schema.get("type", "") or "")
    if declared not in _SCALAR_TYPES or value is None:
        return value, ""
    if declared == "string":
        if isinstance(value, str):
            return value, ""
        if isinstance(value, (list, tuple, Mapping)):
            return value, f"expected string, got {type(value).__name__}"
        return str(value), ""
    if declared == "integer":
        if isinstance(value, bool):
            return value, "expected integer, got boolean"
        if isinstance(value, int):
            return value, ""
        if isinstance(value, float) and value.is_integer():
            return int(value), ""
        try:
            return int(str(value).strip()), ""
        except (TypeError, ValueError):
            return value, f"expected integer, got {type(value).__name__}"
    if declared == "number":
        if isinstance(value, bool):
            return value, "expected number, got boolean"
        if isinstance(value, (int, float)):
            return float(value), ""
        try:
            return float(str(value).strip()), ""
        except (TypeError, ValueError):
            return value, f"expected number, got {type(value).__name__}"
    if declared == "boolean":
        if isinstance(value, bool):
            return value, ""
        text = str(value).strip().lower()
        if text in ("true", "1", "yes"):
            return True, ""
        if text in ("false", "0", "no"):
            return False, ""
        return value, f"expected boolean, got {type(value).__name__}"
    if declared == "array":
        if isinstance(value, (list, tuple)):
            return list(value), ""
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except ValueError:
                parsed = None
            if isinstance(parsed, list):
                return parsed, ""
        return value, f"expected array, got {type(value).__name__}"
    if isinstance(value, Mapping):
        return dict(value), ""
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            return parsed, ""
    return value, f"expected object, got {type(value).__name__}"


def format_argument_issues(tool: str, issues: Iterable[tuple[str, str]], provided: Mapping[str, object]) -> str:
    """Render argument problems the way opencode reports them.

    Args:
        tool: Tool name.
        issues: ``(path, message)`` pairs.
        provided: Arguments the model sent.

    Returns:
        Model-facing error text that asks for corrected arguments.
    """
    rows = list(issues)
    details = [f"- {path}: {message}" for path, message in rows[:MAX_REPORTED_ISSUES]]
    if len(rows) > MAX_REPORTED_ISSUES:
        details.append(f"- ...and {len(rows) - MAX_REPORTED_ISSUES} more issues")
    return (
        f'Invalid arguments for tool "{tool}":\n'
        + "\n".join(details)
        + "\n\nArguments provided:\n"
        + json.dumps(provided, default=str, indent=2)
        + "\n\nUpdate the arguments and call the tool again."
    )


def _strip_fence(text: str) -> str:
    """Strip one surrounding markdown fence from a reply."""
    body = str(text or "").strip()
    if body.startswith("```"):
        body = re.sub(r"^```[a-zA-Z0-9]*\n?", "", body)
        body = re.sub(r"\n?```$", "", body).strip()
    return body


def _json_objects(text: str) -> list[dict]:
    """Return every balanced JSON object found in a reply.

    Args:
        text: Raw reply.

    Returns:
        Parsed dictionaries in encounter order; invalid fragments are skipped.
    """
    out: list[dict] = []
    body = str(text or "")
    index = 0
    length = len(body)
    while index < length:
        if body[index] != "{":
            index += 1
            continue
        depth = 0
        in_string = False
        escaped = False
        end = index
        while end < length:
            char = body[end]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
            elif char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    try:
                        value = json.loads(body[index : end + 1])
                    except ValueError:
                        value = None
                    if isinstance(value, dict):
                        out.append(value)
                    index = end
                    break
            end += 1
        index += 1
    return out


def _call_from_dict(data: dict, allowed: set[str]) -> dict | None:
    """Build a text-protocol call from one parsed object or return ``None``."""
    nested = data.get("tool_call")
    if isinstance(nested, dict):
        data = {**data, **nested}
    name = str(data.get("tool") or data.get("action") or data.get("name") or "").strip()
    args = data.get("args")
    if not isinstance(args, dict):
        args = data.get("arguments")
    if not isinstance(args, dict):
        args = data.get("input")
    if not isinstance(args, dict):
        args = {
            key: value
            for key, value in data.items()
            if key not in ("tool", "action", "name", "args", "arguments", "input", "tool_call")
        }
    if not name and isinstance(data.get("command"), str):
        name = "run_command"
        args = {"command": data["command"]}
    if not name or not _TOOL_NAME_RE.match(name):
        return None
    if allowed and name.lower() not in allowed:
        return None
    return {"tool": name, "args": args}


def parse_text_call(reply: str, allowed: Iterable[str] | None = None) -> dict | None:
    """Parse one text-protocol tool call from a model reply.

    Accepted shapes include a bare object, a fenced block, a markdown
    ``Tool Call: name`` line, an XML ``<function=name>`` line and an object
    nested under ``tool_call``. Every balanced object is scanned, so prose
    around the JSON does not hide the call.

    Args:
        reply: Raw model reply.
        allowed: Optional tool-name allowlist (case-insensitive).

    Returns:
        ``{"tool": name, "args": {...}}`` or ``None`` when the reply is
        not a usable tool call.
    """
    text = _strip_fence(reply)
    if not text:
        return None
    wanted = {str(item).lower() for item in (allowed or [])}
    candidates: list[dict] = []
    try:
        direct = json.loads(text)
        if isinstance(direct, dict):
            candidates.append(direct)
    except ValueError:
        pass
    for block in re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL):
        try:
            value = json.loads(block)
        except ValueError:
            continue
        if isinstance(value, dict):
            candidates.append(value)
    candidates.extend(_json_objects(text))
    for data in candidates:
        call = _call_from_dict(data, wanted)
        if call is not None:
            return call
    xml_match = re.search(
        r"<function\s*[=:]\s*[\"']?([a-z_][a-z0-9_]{1,40})",
        text,
        re.IGNORECASE,
    )
    if xml_match and (not wanted or xml_match.group(1).lower() in wanted):
        args: dict = {}
        for item in candidates:
            for key in ("args", "arguments", "input"):
                if isinstance(item.get(key), dict):
                    args = dict(item[key])
                    break
            if args:
                break
        return {"tool": xml_match.group(1), "args": args}
    match = re.search(
        r"tool\s*(?:call|_call)\s*[:\-]?\s*[`*_\"']*\s*([a-z_][a-z0-9_]{1,40})",
        text,
        re.IGNORECASE,
    )
    if match and (not wanted or match.group(1).lower() in wanted):
        args = {}
        for item in candidates:
            for key in ("args", "arguments", "input"):
                if isinstance(item.get(key), dict):
                    args = dict(item[key])
                    break
            if args:
                break
        if not args:
            for item in candidates:
                extra = {
                    key: value
                    for key, value in item.items()
                    if key not in ("tool", "action", "name", "args", "arguments", "input", "tool_call")
                }
                if extra:
                    args = extra
                    break
        return {"tool": match.group(1), "args": args}
    return None


__all__ = [
    "CODE_MODE_REDUNDANT",
    "DEFAULT_MAX_OUTPUT",
    "ModelCapabilities",
    "ToolCall",
    "ToolOutcome",
    "ToolPolicy",
    "ToolRegistry",
    "ToolSnapshot",
    "ToolSpec",
    "apply_defaults",
    "execute_spec",
    "format_argument_issues",
    "model_tools",
    "normalize_content",
    "parse_text_call",
    "scalar_defaults",
    "settle_content",
]
