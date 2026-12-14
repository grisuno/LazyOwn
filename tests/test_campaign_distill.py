import json
from pathlib import Path

from modules import campaign_distill


def _seed_task(root: Path, task: str = "t0100") -> None:
    task_dir = root / task
    task_dir.mkdir(parents=True)
    graph = {
        "seq": 4,
        "nodes": [
            {"node_id": 1, "kind": "goal", "text": "map the host", "state": "done", "priority": 5, "meta": {}},
            {"node_id": 2, "kind": "intent", "text": "scan", "state": "done", "priority": 5, "meta": {}},
            {"node_id": 3, "kind": "fact", "text": "22 open", "state": "done", "priority": 5, "meta": {}},
        ],
        "edges": [{"src": 1, "dst": 2, "kind": "spawns"}, {"src": 2, "dst": 3, "kind": "yields"}],
        "anchors": [],
    }
    (task_dir / f"exp_{task}.json").write_text(json.dumps(graph), encoding="utf-8")
    rows = [
        {
            "ts": 1.0,
            "kind": "bash",
            "command": "lazynmap 10.0.0.5",
            "output": "22/tcp open ssh",
            "digest": "a",
            "meta": {"intent": 2},
        },
        {
            "ts": 2.0,
            "kind": "bash",
            "command": "frobnicate 10.0.0.5",
            "output": "widget ready",
            "digest": "b",
            "meta": {"intent": 2},
        },
    ]
    (task_dir / f"traffic_{task}.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")


def test_distill_campaign_writes_overlays(tmp_path):
    sessions = tmp_path / "sessions"
    _seed_task(sessions)
    out = tmp_path / "out"
    bundle = campaign_distill.distill_campaign("t0100", out, sessions_dir=sessions)
    assert bundle.chain_path, bundle.errors
    assert Path(bundle.chain_path).is_file()
    assert Path(bundle.playbook_path).is_file()
    assert Path(bundle.addon_path).is_file()
    assert Path(bundle.manifest_path).is_file()
    assert "lazynmap" in bundle.verbs
    assert "frobnicate" in bundle.verbs

    import yaml

    addon = yaml.safe_load(Path(bundle.addon_path).read_text())
    assert addon["enabled"] is False
    assert addon["tool"]["lazycommand"].startswith("apt_chain ")

    playbook = yaml.safe_load(Path(bundle.playbook_path).read_text())
    assert playbook["apt_name"] == "ref_t0100"
    assert playbook["phases"]

    manifest = yaml.safe_load(Path(bundle.manifest_path).read_text())
    assert "frobnicate" in manifest["manifests"]
    assert "lazynmap" not in manifest["manifests"]


def test_distill_campaign_missing_task(tmp_path):
    bundle = campaign_distill.distill_campaign("absent", tmp_path / "out", sessions_dir=tmp_path)
    assert bundle.chain_path == ""
    assert bundle.errors
