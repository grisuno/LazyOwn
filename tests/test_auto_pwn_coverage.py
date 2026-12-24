"""Auto-pwn coverage matrix exposes measured gaps and facets."""

from __future__ import annotations

from modules.auto_pwn_coverage import build_matrix, render_matrix


class _Spec:
    requires_binaries = ["gcc"]
    probe_only = False
    platforms = ["linux"]
    services = ["distccd"]
    products = []
    commands = [object()]
    shell_indicators = ["uid="]
    has_exec = True
    success_artifact = "sessions/ctf/out.txt"


def test_build_matrix_counts_only_captured_ok_runs():
    runs = [
        {"vuln_id": "v1", "chain_name": "c1", "status": "ok", "capture": "captured"},
        {"vuln_id": "v2", "chain_name": "c2", "status": "failed", "capture": "missing"},
    ]
    matrix = build_matrix(runs, specs={"e1": _Spec()}, catalogue_get=lambda _: {"exploit": "e1"})
    assert matrix["total"] == 2
    assert matrix["covered"] == 1
    assert matrix["gaps"] == ["v2"]
    assert "binary:gcc" in matrix["rows"][0]["preconditions"]
    assert "exec_trigger_or_session" in matrix["rows"][0]["postconditions"]
    assert "auto_pwn coverage: 1/2" in render_matrix(matrix)


def test_unmapped_spec_is_a_gap():
    matrix = build_matrix([{"vuln_id": "v1", "status": "ok", "capture": "captured"}])
    assert matrix["gaps"] == ["v1"]
    assert matrix["rows"][0]["preconditions"] == ["unmapped_spec"]


def test_build_from_sessions_loads_persisted_matrix(tmp_path):
    from modules.auto_pwn_coverage import build_from_sessions
    from modules.ctf_capture import output_dir

    root = output_dir(tmp_path)
    root.mkdir(parents=True, exist_ok=True)
    (root / "matrix_run.json").write_text(
        '{"runs": [{"vuln_id": "v1", "status": "ok", "capture": "captured"}]}', encoding="utf-8"
    )
    matrix = build_from_sessions(tmp_path, specs={})
    assert matrix["total"] == 1
