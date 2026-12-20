"""Strict YAML attack-playbook prompt builder extracted from the shell."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

THINK_TAG = "<" + "think" + ">"

YAML_TEMPLATE = """apt_name: ShadowBreaker
description: Targeted attack chain for exposed services
steps:
- atomic_id: T1021.001
    name: Remote Services - SSH
    description: Attempt to brute force SSH credentials
    command: hydra -L users.txt -P passwords.txt ssh://192.168.1.1
    service: ssh
    mitre_info:
    mitre_id: T1021.001
    mitre_name: Remote Services - SSH
- atomic_id: T1190
    name: Exploit Public-Facing Application
    description: Exploit vulnerability in web application
    command: sqlmap -u http://192.168.1.1/login.php --forms --batch
    service: http
    mitre_info:
    mitre_id: T1190
    mitre_name: Exploit Public-Facing Application""".replace("        ", "")


def build_strict_yaml_prompt(
    base_prompt: str,
    nmap_services: Mapping[str, Any],
    knowledge_base: Any = None,
) -> str:
    """Build a prompt that forces a YAML-only attack-playbook response.

    Args:
        base_prompt: Reconnaissance context supplied by the caller.
        nmap_services: Mapping of service name to detected instance mappings.
        knowledge_base: Reserved compatibility argument; not interpolated.

    Returns:
        Prompt text requesting one strict YAML attack playbook.
    """
    del knowledge_base
    nmap_context = "Services detected during reconnaissance:\n"
    for service, instances in nmap_services.items():
        nmap_context += f"- {service}\n"
        for instance in instances:
            nmap_context += (
                f"   IP: {instance['ip']}, Port: {instance['port']}, Protocol: {instance.get('protocol', 'tcp')}\n"
            )

    return f"""
        You are a red team planner tasked with creating ATTACK PLAYBOOKS in YAML format.

        INSTRUCTIONS:
        1. Analyze the target environment below
        2. Generate ATTACK STEPS based on the services detected
        3. Format your ENTIRE response as a YAML document
        4. DO NOT include any explanatory text, thinking, or markdown formatting
        5. ONLY OUTPUT VALID YAML

        THE OUTPUT MUST BE VALID YAML with this exact structure:
        apt_name: [attack name]
        description: [short description]
        steps:
        - atomic_id: [technique id]
            name: [technique name]
            description: [brief description]
            command: [executable command]
            service: [associated service]
            mitre_info:
            mitre_id: [MITRE ATT&CK ID]
            mitre_name: [MITRE technique name]
        - [next step...]

        TARGET ENVIRONMENT:
        {base_prompt}

        {nmap_context}

        Example of valid output format:
        {YAML_TEMPLATE}

        DO NOT INCLUDE ANY TEXT BEFORE OR AFTER THE YAML CONTENT.
        DO NOT INCLUDE ```yaml or ``` MARKERS.
        NEVER USE {THINK_TAG} TAGS.
        YOUR COMPLETE RESPONSE MUST BE VALID YAML AND NOTHING ELSE.
        """.strip().replace("        ", "")


__all__ = ["YAML_TEMPLATE", "build_strict_yaml_prompt"]
