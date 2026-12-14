"""Feed catalogue schema, validation and endpoint expansion.

Contract: one feed is one YAML addon carrying a ``feed`` mapping (the
``lazyaddons/cve_<name>.yaml`` files). The schema is data only - adding a
feed means adding a file, never editing Python. Every value is validated
before use: names are identifiers, endpoints are http(s) URLs without shell
metacharacters, TTLs and byte caps are bounded positive integers.
"""

from __future__ import annotations

import itertools
import re
import urllib.parse
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from core.urls import validate_fetch_url

DEFAULT_TTL_SEC = 86_400
DEFAULT_MAX_BYTES = 512 * 1024 * 1024
MAX_TTL_SEC = 90 * 24 * 3600
MAX_BYTES_CAP = 4 * 1024 * 1024 * 1024

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_PLACEHOLDER_RE = re.compile(r"\{([a-z][a-z0-9_]*)\}")


class FeedSpecError(ValueError):
    """Raised when a feed YAML violates the schema."""


@dataclass(frozen=True)
class FeedSpec:
    """Validated feed declaration loaded from one lazyaddon YAML.

    Attributes:
        name: Feed identifier (``kev``); the YAML addon name is ``cve_kev``.
        title: Human title from ``tool.name``.
        description: Operator-facing description.
        parser: Parser module name registered under
            :mod:`modules.lazy_feeds.parsers`.
        endpoints: URL templates; ``{key}`` placeholders expand from
            :attr:`params`.
        params: Default parameters for endpoint expansion and parsing.
        ttl_sec: Cache freshness window in seconds.
        max_bytes: Per-download byte cap.
        contributes: What the feed adds to the library (documentation).
        stock: Whether rows join the exploit stock.
        licence: Data licence note.
        enabled: Whether ``lazyfeed sync`` without arguments includes it.
        source: YAML file path the spec came from.
    """

    name: str
    title: str = ""
    description: str = ""
    parser: str = ""
    endpoints: tuple[str, ...] = ()
    params: Mapping[str, str] = field(default_factory=dict)
    ttl_sec: int = DEFAULT_TTL_SEC
    max_bytes: int = DEFAULT_MAX_BYTES
    contributes: tuple[str, ...] = ()
    stock: bool = False
    licence: str = ""
    enabled: bool = True
    source: str = ""

    def endpoint_urls(self, overrides: Mapping[str, Any] | None = None) -> list[str]:
        """Expand endpoint templates with merged parameters.

        Args:
            overrides: Values that win over the YAML defaults (CLI flags).

        Returns:
            Concrete URLs; templates whose placeholders resolve to nothing
            are skipped.
        """
        merged = dict(self.params)
        for key, value in (overrides or {}).items():
            if value is not None:
                merged[str(key)] = value
        return expand_endpoints(self.endpoints, merged)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable view for ``lazyfeed list`` output."""
        return {
            "name": self.name,
            "title": self.title,
            "parser": self.parser,
            "ttl_sec": self.ttl_sec,
            "max_bytes": self.max_bytes,
            "contributes": list(self.contributes),
            "stock": self.stock,
            "enabled": self.enabled,
            "endpoints": list(self.endpoints),
            "licence": self.licence,
            "source": self.source,
        }


def _param_values(value: Any) -> list[str]:
    """Normalize one parameter value into its expanded alternatives.

    Args:
        value: YAML value (string, number, bool or list).

    Returns:
        Ordered, stripped alternatives; list values are flattened and
        comma-separated strings are split so ``years: "2024,2025"``
        expands to two endpoints.
    """
    raw: Iterable[Any]
    if isinstance(value, (list, tuple)):
        raw = value
    else:
        raw = str(value if value is not None else "").split(",")
    out: list[str] = []
    for item in raw:
        text = str(item).strip()
        if text and text not in out:
            out.append(text)
    return out


def expand_endpoints(endpoints: Iterable[str], params: Mapping[str, Any]) -> list[str]:
    """Expand ``{key}`` placeholders in endpoint templates.

    Each template expands to the cartesian product of its placeholder
    values; a placeholder with no value skips the whole template so a feed
    without configured ecosystems performs no download.

    Args:
        endpoints: URL templates.
        params: Parameter mapping (values may be lists or CSV strings).

    Returns:
        Concrete URLs in declaration order, deduplicated.
    """
    out: list[str] = []
    for template in endpoints or ():
        template = str(template or "").strip()
        if not template:
            continue
        keys = _PLACEHOLDER_RE.findall(template)
        if not keys:
            candidates = [template]
        else:
            values: list[list[str]] = []
            for key in keys:
                options = _param_values(params.get(key, ""))
                if not options:
                    values = []
                    break
                values.append(options)
            if not values:
                continue
            candidates = [
                template.format(
                    **{
                        key: urllib.parse.quote(str(value), safe="")
                        for key, value in zip(keys, combo, strict=True)
                    }
                )
                for combo in itertools.product(*values)
            ]
        for url in candidates:
            try:
                url = validate_fetch_url(url)
            except ValueError:
                continue
            if url not in out:
                out.append(url)
    return out


def parse_feed(
    data: Mapping[str, Any],
    *,
    source: str = "",
    addon_name: str = "",
) -> FeedSpec | None:
    """Build a :class:`FeedSpec` from one parsed addon YAML.

    Args:
        data: Parsed YAML mapping.
        source: YAML file path for diagnostics.
        addon_name: Addon ``name`` used when the feed block has none.

    Returns:
        The validated spec, or None when the mapping carries no ``feed``
        block (an ordinary lazyaddon).

    Raises:
        FeedSpecError: When the feed block violates the schema.
    """
    block = data.get("feed")
    if not isinstance(block, Mapping):
        return None
    tool_raw = data.get("tool")
    tool = tool_raw if isinstance(tool_raw, Mapping) else {}
    raw_name = str(block.get("name") or addon_name or data.get("name") or "").strip().lower()
    if raw_name.startswith("cve_"):
        raw_name = raw_name[4:]
    if not _NAME_RE.match(raw_name):
        raise FeedSpecError(f"invalid feed name {raw_name!r} in {source}")
    parser = str(block.get("parser") or raw_name).strip().lower()
    if not _NAME_RE.match(parser):
        raise FeedSpecError(f"invalid parser name {parser!r} in {source}")
    endpoints_raw = block.get("endpoints") or []
    if isinstance(endpoints_raw, str):
        endpoints_raw = [endpoints_raw]
    endpoints: list[str] = []
    for endpoint in endpoints_raw:
        text = str(endpoint or "").strip()
        if not text:
            continue
        try:
            validate_fetch_url(_PLACEHOLDER_RE.sub("placeholder", text))
        except ValueError as exc:
            raise FeedSpecError(f"invalid endpoint {text!r}: {exc}") from exc
        endpoints.append(text)
    params_raw = block.get("params")
    if not isinstance(params_raw, Mapping):
        params_raw = {}
    params = {str(key).strip(): str(value if value is not None else "").strip() for key, value in params_raw.items()}
    try:
        ttl_sec = int(block.get("ttl_sec", DEFAULT_TTL_SEC))
    except (TypeError, ValueError) as exc:
        raise FeedSpecError(f"ttl_sec must be an integer in {source}") from exc
    ttl_sec = min(max(ttl_sec, 60), MAX_TTL_SEC)
    try:
        max_bytes = int(block.get("max_bytes", DEFAULT_MAX_BYTES))
    except (TypeError, ValueError) as exc:
        raise FeedSpecError(f"max_bytes must be an integer in {source}") from exc
    max_bytes = min(max(max_bytes, 1 << 20), MAX_BYTES_CAP)
    contributes = block.get("contributes") or []
    if isinstance(contributes, str):
        contributes = [contributes]
    return FeedSpec(
        name=raw_name,
        title=str(tool.get("name") or data.get("name") or raw_name),
        description=str(data.get("description") or "").strip(),
        parser=parser,
        endpoints=tuple(endpoints),
        params=params,
        ttl_sec=ttl_sec,
        max_bytes=max_bytes,
        contributes=tuple(str(item) for item in contributes),
        stock=bool(block.get("stock", False)),
        licence=str(block.get("licence") or ""),
        enabled=bool(data.get("enabled", True)),
        source=str(source),
    )


__all__ = [
    "DEFAULT_MAX_BYTES",
    "DEFAULT_TTL_SEC",
    "FeedSpec",
    "FeedSpecError",
    "expand_endpoints",
    "parse_feed",
]
