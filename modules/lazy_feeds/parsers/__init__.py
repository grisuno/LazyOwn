"""Feed parser registry: one module per source, one uniform contract.

Every parser module exports ``NAME`` and a pure function::

    parse(documents: Sequence[tuple[str, bytes]],
          params: Mapping[str, Any]) -> list[dict[str, Any]]

``documents`` are the successfully fetched ``(url, payload)`` pairs of one
feed; ``params`` are the feed YAML parameters merged with CLI overrides.
Parsers never touch the network or the filesystem - the sync engine owns
I/O, so each parser is unit-testable from a byte fixture.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from modules.lazy_feeds.parsers import (
    attack,
    epss,
    exploitdb,
    kev,
    metasploit,
    mitre,
    nuclei,
    nvd,
    osv,
    pocgithub,
    vulhub,
)


class Parser(Protocol):
    """Contract every feed parser module satisfies."""

    NAME: str

    def parse(self, documents: Sequence[tuple[str, bytes]], params: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Turn fetched documents into normalized rows."""
        ...


_MODULES: tuple[Parser, ...] = (
    attack,
    epss,
    exploitdb,
    kev,
    metasploit,
    mitre,
    nuclei,
    nvd,
    osv,
    pocgithub,
    vulhub,
)

PARSERS: dict[str, Parser] = {module.NAME: module for module in _MODULES}


def get(name: str) -> Parser | None:
    """Return the parser registered under ``name``.

    Args:
        name: Parser name (``kev``).

    Returns:
        The parser module, or None when unknown.
    """
    return PARSERS.get(str(name or "").strip().lower())


def names() -> list[str]:
    """Return every registered parser name."""
    return sorted(PARSERS)


__all__ = ["PARSERS", "Parser", "get", "names"]
