"""AST-guided extraction of one top-level definition from a module.

Rewrites every reference to a host-module global as ``_host().NAME`` so the
moved code keeps resolving names through the original module at call time
(preserving monkeypatch seams and shared mutable globals).
"""

from __future__ import annotations

import argparse
import ast
import textwrap
from pathlib import Path


def _lazy_host_template() -> str:
    return '''

def _host():
    """Return the host module for call-time lookups of shared state."""
    from modules import lazy_loop

    return lazy_loop
'''


def extract(
    source_path: Path,
    names: list[str],
    host_names: set[str],
    header: str,
    imports: str,
) -> str:
    """Return a standalone module with the requested definitions moved out."""
    src = source_path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    lines = src.splitlines()
    segments: list[str] = []
    for node in tree.body:
        if not isinstance(node, (ast.ClassDef, ast.FunctionDef)) or node.name not in names:
            continue
        segment = ast.get_source_segment(src, node) or ""
        start_line = node.lineno
        offsets = []
        for child in ast.walk(node):
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load) and child.id in host_names:
                offsets.append((child.lineno - start_line, child.col_offset, len(child.id), child.id))
        seg_lines = segment.splitlines()
        for row, col, length, ident in sorted(offsets, reverse=True):
            line = seg_lines[row]
            seg_lines[row] = line[:col] + f"_host().{ident}" + line[col + length :]
        segments.append("\n".join(seg_lines))
    if not segments:
        raise SystemExit(f"none of {names} found in {source_path}")
    return f"{header}\n\n{imports}\n{_lazy_host_template()}\n\n" + "\n\n\n".join(segments) + "\n"


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--names", required=True, nargs="+")
    parser.add_argument("--host", default="", nargs="*")
    parser.add_argument("--header", default='"""Extracted module."""')
    parser.add_argument("--imports", default="from __future__ import annotations")
    args = parser.parse_args()
    output = extract(
        Path(args.source),
        args.names,
        set(args.host),
        args.header,
        args.imports,
    )
    Path(args.out).write_text(output, encoding="utf-8")


if __name__ == "__main__":
    main()
