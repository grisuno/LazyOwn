"""Contract tests for the external lab readiness rows."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch


class ExternalLabsSpec(unittest.TestCase):
    """lab list / gym list must surface orchestrator-configured lab paths."""

    def test_rows_cover_three_labs(self):
        from modules import external_labs

        rows = external_labs.rows()
        ids = [row["id"] for row in rows]
        self.assertEqual(ids, ["ad-training-lab", "gym-storage", "winbox"])
        for row in rows:
            self.assertIn("ready", row)
            self.assertIn("found", row)
            self.assertIn("hint", row)

    def test_render_marks_ready_state(self):
        from modules import external_labs

        fake = [
            {
                "id": "ad-training-lab",
                "kind": "vm",
                "path": "/mnt/lab",
                "ready": True,
                "found": ["vm/dc01.vdi"],
                "hint": "attach the disk",
            },
            {
                "id": "gym-storage",
                "kind": "exports",
                "path": "/mnt/exp",
                "ready": False,
                "found": ["empty"],
                "hint": "",
            },
        ]
        with patch.object(external_labs, "rows", return_value=fake):
            lines = external_labs.render()
        joined = "\n".join(lines)
        self.assertIn("[x] ad-training-lab", joined)
        self.assertIn("[ ] gym-storage", joined)
        self.assertIn("/mnt/lab", joined)
        self.assertIn("attach the disk", joined)

    def test_ad_row_probe_failure_fails_soft(self):
        from modules import external_labs

        with patch.object(external_labs, "_ad_vm_row", side_effect=OSError("disk gone")):
            rows = external_labs.rows()
        self.assertEqual(len(rows), 3)
        failed = [row for row in rows if "probe failed" in str(row.get("found", []))]
        self.assertEqual(len(failed), 1)

    def test_gym_storage_counts_report_exports(self):
        from modules import external_labs

        with tempfile_dir() as tmp:
            (Path(tmp) / "run001").mkdir()
            (Path(tmp) / "run001" / "report.json").write_text("{}", encoding="utf-8")
            with patch("modules.voidbox_gym.export_dir", return_value=Path(tmp)):
                rows = external_labs.rows()
        storage = next(row for row in rows if row["id"] == "gym-storage")
        self.assertTrue(storage["ready"])
        self.assertTrue(any("run001" in item for item in storage["found"]))


class tempfile_dir:
    """Tiny context-manager shim avoiding a tempfile import at module top."""

    def __enter__(self):
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        return self._tmp.name

    def __exit__(self, *exc):
        self._tmp.cleanup()
        return False


if __name__ == "__main__":
    unittest.main()
