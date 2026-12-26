"""LoRA trainer dry-run exposes merge/convert/reload plan and presets align."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_dry_run_emits_pipeline_plan_without_creating_files(tmp_path):
    data = tmp_path / "train.jsonl"
    data.write_text(
        json.dumps({"messages": [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]}) + "\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "adapter"
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "train_local_lora.py"),
            "--dry-run",
            "--preset",
            str(ROOT / "config" / "lora" / "7b_qlora.yaml"),
            "--data",
            str(data),
            "--out",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    payload = json.loads(result.stdout)
    assert payload["dry_run"] is True
    plan = payload["plan"]
    assert plan["valid_rows"] == 1
    pipeline = plan["pipeline"]
    assert pipeline["steps"][1] == "model.merge_and_unload()"
    assert pipeline["merged_dir"] == str(out_dir / "merged")
    assert pipeline["gguf"] == str(out_dir / "adapter.gguf")
    convert_cmd = pipeline["convert_cmd"]
    assert "convert_hf_to_gguf.py" in " ".join(convert_cmd)
    assert str(out_dir / "merged") in convert_cmd
    reload_cmd = pipeline["reload_cmd"]
    assert reload_cmd[0] == "llama-server"
    assert str(out_dir / "adapter.gguf") in reload_cmd
    assert not out_dir.exists()


def test_presets_target_served_qwen38_family_and_docs_cover_pipeline():
    for name in ("7b_qlora.yaml", "14b_qlora.yaml"):
        text = (ROOT / "config" / "lora" / name).read_text(encoding="utf-8")
        assert "Qwen3.8" in text
        assert "Qwen2.5" not in text
    readme = (ROOT / "config" / "lora" / "README.md").read_text(encoding="utf-8")
    assert "merge_and_unload" in readme
    assert "convert_hf_to_gguf.py" in readme
    assert "llama-server" in readme
    assert "requirements-lora.txt" in readme
