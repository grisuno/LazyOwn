"""Contract tests for the VirtualBox-backed AD training lab lifecycle."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from modules import ad_training_lab

CFG = {
    "vm_name": ad_training_lab.DEFAULT_VM_NAME,
    "guest_ip": ad_training_lab.DEFAULT_GUEST_IP,
    "host_interface": ad_training_lab.DEFAULT_HOST_INTERFACE,
    "disk": ad_training_lab.DEFAULT_DISK_REL,
    "iso": ad_training_lab.DEFAULT_ISO_REL,
    "provision": ad_training_lab.DEFAULT_PROVISION_REL,
    "start_type": ad_training_lab.DEFAULT_START_TYPE,
    "stop_mode": ad_training_lab.DEFAULT_STOP_MODE,
}


class _FakeVBox:
    """Deterministic VBoxManage runner with in-memory VM state."""

    def __init__(self, state: str = "poweroff", start_rc: int = 0, acpi_settles: bool = True) -> None:
        self.state = state
        self.start_rc = start_rc
        self.acpi_settles = acpi_settles
        self.forced = False
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        op = argv[1] if len(argv) > 1 else ""
        if op == "showvminfo":
            return subprocess.CompletedProcess(argv, 0, f'VMState="{self.state}"\n', "")
        if op == "startvm":
            if self.start_rc == 0:
                self.state = "running"
            err = "startvm failed: fake error" if self.start_rc else ""
            return subprocess.CompletedProcess(argv, self.start_rc, "", err)
        if op == "controlvm":
            action = argv[3]
            if action == "poweroff":
                self.state = "poweroff"
                self.forced = True
            elif action == "acpipowerbutton" and self.acpi_settles:
                self.state = "poweroff"
            elif action == "savestate":
                self.state = "saved"
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 1, "", f"unexpected argv: {argv}")

    def operations(self, op: str) -> list[list[str]]:
        """Return recorded calls for one VBoxManage operation."""
        return [call for call in self.calls if len(call) > 1 and call[1] == op]


class _LabFiles:
    """Context manager creating the three expected lab artefacts."""

    def __enter__(self) -> Path:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        for rel in (CFG["disk"], CFG["iso"], CFG["provision"]):
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fake", encoding="utf-8")
        return root

    def __exit__(self, *exc) -> bool:
        self._tmp.cleanup()
        return False


class ConfigSpec(unittest.TestCase):
    """Configuration stays in payload.json with safe defaults."""

    def test_defaults_when_section_absent(self):
        result = ad_training_lab.config({})
        self.assertEqual(result, CFG)

    def test_injected_section_overrides_defaults(self):
        payload = {"ad_training_lab": {"vm_name": "dc01-lab", "guest_ip": "10.10.0.5", "stop_mode": "poweroff"}}
        result = ad_training_lab.config(payload)
        self.assertEqual(result["vm_name"], "dc01-lab")
        self.assertEqual(result["guest_ip"], "10.10.0.5")
        self.assertEqual(result["stop_mode"], "poweroff")
        self.assertEqual(result["disk"], CFG["disk"])

    def test_invalid_vm_name_rejected(self):
        with self.assertRaises(ValueError):
            ad_training_lab.config({"ad_training_lab": {"vm_name": "dc01; rm -rf /"}})


class VmStateSpec(unittest.TestCase):
    """State parsing is shell-free and fails soft."""

    def test_parses_machinereadable_state(self):
        fake = _FakeVBox("running")
        with patch.object(ad_training_lab, "binary_path", return_value="/usr/bin/VBoxManage"):
            state = ad_training_lab.vm_state("brmkit-dc01", fake)
        self.assertEqual(state, "running")
        self.assertEqual(fake.operations("showvminfo")[0][:2], ["/usr/bin/VBoxManage", "showvminfo"])

    def test_nonzero_exit_returns_empty_state(self):
        def fail(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(argv, 1, "", "VBoxManage: error")

        with patch.object(ad_training_lab, "binary_path", return_value="/usr/bin/VBoxManage"):
            self.assertEqual(ad_training_lab.vm_state("brmkit-dc01", fail), "")

    def test_missing_binary_returns_empty_state(self):
        with patch.object(ad_training_lab, "binary_path", return_value=""):
            self.assertEqual(ad_training_lab.vm_state("brmkit-dc01", _FakeVBox()), "")


class StartSpec(unittest.TestCase):
    """Start is idempotent and reports artefacts/stages."""

    def test_already_running_does_not_start_twice(self):
        fake = _FakeVBox("running")
        with _LabFiles() as root, patch.object(ad_training_lab, "root", return_value=root), \
                patch.object(ad_training_lab, "config", return_value=dict(CFG)), \
                patch.object(ad_training_lab, "binary_path", return_value="/usr/bin/VBoxManage"):
            result = ad_training_lab.start(runner=fake, probe=lambda ip: True)
        self.assertTrue(result["success"])
        self.assertTrue(result["already"])
        self.assertEqual(result["state"], "running")
        self.assertEqual(fake.operations("startvm"), [])
        self.assertIn("assign rhost", result["message"])

    def test_poweroff_vm_boots_to_running(self):
        fake = _FakeVBox("poweroff")
        with _LabFiles() as root, patch.object(ad_training_lab, "root", return_value=root), \
                patch.object(ad_training_lab, "config", return_value=dict(CFG)), \
                patch.object(ad_training_lab, "binary_path", return_value="/usr/bin/VBoxManage"), \
                patch.object(ad_training_lab, "SETTLE_POLL_SEC", 0):
            result = ad_training_lab.start(runner=fake, probe=lambda ip: True)
        self.assertTrue(result["success"])
        self.assertFalse(result["already"])
        self.assertEqual(result["state"], "running")
        self.assertTrue(result["stages"]["artifacts"]["ok"])
        self.assertEqual(fake.operations("startvm")[0][-2:], ["--type", "headless"])
        self.assertEqual(result["ip"], CFG["guest_ip"])

    def test_missing_artifacts_fail_with_concrete_error(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(ad_training_lab, "root", return_value=Path(tmp)), \
                patch.object(ad_training_lab, "config", return_value=dict(CFG)), \
                patch.object(ad_training_lab, "binary_path", return_value="/usr/bin/VBoxManage"):
            result = ad_training_lab.start(runner=_FakeVBox(), probe=lambda ip: True)
        self.assertFalse(result["success"])
        self.assertIn("missing lab artefacts", result["error"])
        self.assertFalse(result["stages"]["artifacts"]["ok"])

    def test_startvm_failure_is_reported(self):
        fake = _FakeVBox("poweroff", start_rc=1)
        with _LabFiles() as root, patch.object(ad_training_lab, "root", return_value=root), \
                patch.object(ad_training_lab, "config", return_value=dict(CFG)), \
                patch.object(ad_training_lab, "binary_path", return_value="/usr/bin/VBoxManage"):
            result = ad_training_lab.start(runner=fake, probe=lambda ip: True)
        self.assertFalse(result["success"])
        self.assertIn("startvm failed", result["error"])
        self.assertFalse(result["stages"]["vm"]["ok"])

    def test_guest_probe_failure_keeps_success_with_warning(self):
        fake = _FakeVBox("poweroff")
        with _LabFiles() as root, patch.object(ad_training_lab, "root", return_value=root), \
                patch.object(ad_training_lab, "config", return_value=dict(CFG)), \
                patch.object(ad_training_lab, "binary_path", return_value="/usr/bin/VBoxManage"), \
                patch.object(ad_training_lab, "SETTLE_POLL_SEC", 0):
            result = ad_training_lab.start(runner=fake, probe=lambda ip: False)
        self.assertTrue(result["success"])
        self.assertIn("not answering yet", result["message"])
        self.assertFalse(result["stages"]["guest"]["ok"])


class StopSpec(unittest.TestCase):
    """Stop uses clean shutdown and falls back to poweroff."""

    def test_acpi_shutdown_succeeds(self):
        fake = _FakeVBox("running")
        with patch.object(ad_training_lab, "config", return_value=dict(CFG)), \
                patch.object(ad_training_lab, "binary_path", return_value="/usr/bin/VBoxManage"), \
                patch.object(ad_training_lab, "SETTLE_POLL_SEC", 0):
            result = ad_training_lab.stop(runner=fake)
        self.assertTrue(result["success"])
        self.assertEqual(result["state"], "poweroff")
        self.assertEqual(fake.operations("controlvm")[0][-1], "acpipowerbutton")
        self.assertFalse(fake.forced)

    def test_acpi_timeout_forces_poweroff(self):
        fake = _FakeVBox("running", acpi_settles=False)
        with patch.object(ad_training_lab, "config", return_value=dict(CFG)), \
                patch.object(ad_training_lab, "binary_path", return_value="/usr/bin/VBoxManage"), \
                patch.object(ad_training_lab, "SETTLE_POLL_SEC", 0), \
                patch.object(ad_training_lab, "STOP_SETTLE_TIMEOUT_SEC", 0.01):
            result = ad_training_lab.stop(runner=fake)
        self.assertTrue(result["success"])
        self.assertTrue(fake.forced)
        self.assertIn("force", result["stages"])

    def test_stop_when_poweroff_fails_soft(self):
        fake = _FakeVBox("poweroff")
        with patch.object(ad_training_lab, "config", return_value=dict(CFG)), \
                patch.object(ad_training_lab, "binary_path", return_value="/usr/bin/VBoxManage"):
            result = ad_training_lab.stop(runner=fake)
        self.assertFalse(result["success"])
        self.assertIn("not running", result["error"])
        self.assertEqual(fake.operations("controlvm"), [])


class StatusSpec(unittest.TestCase):
    """Status never probes an inactive VM."""

    def test_running_vm_is_reachable(self):
        with patch.object(ad_training_lab, "config", return_value=dict(CFG)), \
                patch.object(ad_training_lab, "vm_state", return_value="running"), \
                patch.object(ad_training_lab, "root", return_value=Path("/tmp/ad-lab")), \
                patch.object(ad_training_lab, "_reachable", return_value=True) as probe:
            result = ad_training_lab.status()
        self.assertEqual(result["id"], ad_training_lab.LAB_ID)
        self.assertTrue(result["running"])
        self.assertTrue(result["reachable"])
        probe.assert_called_once_with(CFG["guest_ip"])

    def test_poweroff_vm_is_not_probed(self):
        with patch.object(ad_training_lab, "config", return_value=dict(CFG)), \
                patch.object(ad_training_lab, "vm_state", return_value="poweroff"), \
                patch.object(ad_training_lab, "root", return_value=Path("/tmp/ad-lab")), \
                patch.object(ad_training_lab, "_reachable", return_value=True) as probe:
            result = ad_training_lab.status()
        self.assertFalse(result["running"])
        self.assertFalse(result["reachable"])
        probe.assert_not_called()


class LabRuntimeVmSpec(unittest.TestCase):
    """lab_runtime delegates VM scenarios to the VM control plane."""

    def test_scenario_registered_as_vm_backend(self):
        from modules import lab_runtime

        self.assertIn("ad-training-lab", lab_runtime.vm_scenarios())
        self.assertNotIn("ad-lab", lab_runtime.vm_scenarios())

    def test_start_returns_ports_mapping(self):
        from modules import lab_runtime

        with patch.object(ad_training_lab, "start", return_value={"success": True, "ip": CFG["guest_ip"]}) as start:
            result = lab_runtime.start("ad-training-lab")
        start.assert_called_once_with()
        self.assertEqual(result, {"success": True, "ip": CFG["guest_ip"], "ports": {}})

    def test_stop_delegates(self):
        from modules import lab_runtime

        with patch.object(ad_training_lab, "stop", return_value={"success": True}) as stop:
            result = lab_runtime.stop("ad-training-lab")
        stop.assert_called_once_with()
        self.assertTrue(result["success"])

    def test_vm_status_delegates(self):
        from modules import lab_runtime

        with patch.object(ad_training_lab, "status", return_value={"running": True}) as status:
            result = lab_runtime.vm_status("ad-training-lab")
        status.assert_called_once_with()
        self.assertTrue(result["running"])


class GymVmSpec(unittest.TestCase):
    """gym start sees the VM challenge and spins the same control plane."""

    def test_challenge_registered_without_auto_chain(self):
        from modules import redteam_gym

        challenge = redteam_gym.list_challenges().get("ad-training-lab")
        self.assertIsNotNone(challenge)
        self.assertEqual(challenge.get("scenario"), "ad-training-lab")
        self.assertFalse(challenge.get("chain"))

    def test_spin_scenario_delegates_with_ip(self):
        from modules import redteam_gym

        with patch.object(ad_training_lab, "start", return_value={"success": True, "ip": CFG["guest_ip"],
                                                                  "vm": CFG["vm_name"], "state": "running"}) as start:
            result = redteam_gym._spin_scenario("ad-training-lab")
        start.assert_called_once_with(notify=None)
        self.assertTrue(result["success"])
        self.assertEqual(result["ip"], CFG["guest_ip"])


if __name__ == "__main__":
    unittest.main()
