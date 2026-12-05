"""AD lab specs must never turn enumeration output into a shell claim."""

from __future__ import annotations

from pathlib import Path

from modules.atomic_exploit.evidence import detect_shell
from modules.atomic_exploit.parser import EXPLOITS_DIR, load_all


def test_ad_lab_specs_have_no_literal_shell_indicators() -> None:
    for path in sorted(Path(EXPLOITS_DIR).glob("ad_lab_*.yaml")):
        spec = load_all(EXPLOITS_DIR).get(path.stem)
        if spec is None:
            continue
        assert spec.shell_indicators == [], f"{path.name}: enumeration markers must not claim a shell"


def test_ldap_enumeration_output_is_not_shell_evidence() -> None:
    spec = load_all(EXPLOITS_DIR)["ad_lab_ldap_enum"]
    output = """# extended LDIF
dn:
namingContexts: DC=lazylab,DC=local
sAMAccountName: Administrator
"""
    assert detect_shell(spec, output) is False
