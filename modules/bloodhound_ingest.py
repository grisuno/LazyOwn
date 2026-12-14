"""BloodHound ZIP parsing and idempotent world-model fusion.

The C2 upload route and the CLI collector share this module so neither
imports the other. Raw collections remain available under the world-model
``bloodhound`` section while their edges join the network graph.
"""

from __future__ import annotations

import hashlib
import json
import logging
import zipfile
from collections import deque
from datetime import UTC, datetime
from pathlib import Path

from modules.dacl_abuse import ABUSE_TECHNIQUES

log = logging.getLogger(__name__)

BLOODHOUND_SECTION = "bloodhound"
_HASH_CHUNK_BYTES = 1_048_576
_PRIMARY_GROUP_ORIGIN = "primary_group"


def edge_endpoints(edge: dict) -> tuple[str, str]:
    """Return the semantic ``(principal, object)`` endpoints of one edge.

    Legacy ACE rows were stored as ``ObjectIdentifier -> PrincipalSID``;
    BloodHound reads that as ``PrincipalSID -> ObjectIdentifier``. Edges
    with ``origin == "primary_group"`` (and legacy ``MemberOf`` rows) are
    already principal -> group and stay untouched.

    Args:
        edge: Parsed BloodHound edge.

    Returns:
        ``(source_id, target_id)`` in BloodHound semantics.
    """
    raw_from = str(edge.get("from", "") or "")
    raw_to = str(edge.get("to", "") or "")
    label = str(edge.get("label", "") or "")
    origin = str(edge.get("origin", "") or "")
    if origin == _PRIMARY_GROUP_ORIGIN or (not origin and label == "MemberOf"):
        return raw_from, raw_to
    return raw_to, raw_from


def _normalized_label(node: dict) -> str:
    """Lowercase AD object label without the ``@DOMAIN`` suffix."""
    return str(node.get("label", "") or "").split("@", 1)[0].strip().lower()


_GOLDEN_TARGET_LABELS = ("domain admins", "enterprise admins", "administrators")
_GOLDEN_MAX_PATHS = 12


def find_golden_paths(
    nodes: list[dict],
    edges: list[dict],
    *,
    max_paths: int = _GOLDEN_MAX_PATHS,
) -> list[dict]:
    """Compute shortest principal-to-domain-admin paths over the AD graph.

    Pure BFS over the BloodHound edge semantics of :func:`edge_endpoints`:
    from every high-value target group backwards, then reconstruct the
    fewest-hop route for every user/computer principal that can reach it.

    Args:
        nodes: Parsed BloodHound nodes.
        edges: Parsed BloodHound edges.
        max_paths: Cap on returned paths (ranked fewest hops first).

    Returns:
        Ranked list of ``{"nodes", "labels", "hops", "entry", "target"}``
        dicts; empty when the collection has no high-value target group.
    """
    node_index = {str(node.get("id", "")): node for node in nodes}
    if not node_index or not edges:
        return []

    adjacency: dict[str, list[tuple[str, str]]] = {}
    reverse: dict[str, list[tuple[str, str]]] = {}
    abusable = frozenset(ABUSE_TECHNIQUES) | {"MemberOf"}
    for edge in edges:
        source_id, target_id = edge_endpoints(edge)
        if source_id not in node_index or target_id not in node_index:
            continue
        label = str(edge.get("label", "") or "")
        adjacency.setdefault(source_id, []).append((target_id, label))
        if label in abusable:
            reverse.setdefault(target_id, []).append((source_id, label))

    target_ids: list[str] = []
    for node in nodes:
        if (
            str(node.get("type", "") or "").lower() in ("group", "groups")
            and _normalized_label(node) in _GOLDEN_TARGET_LABELS
        ):
            target_ids.append(str(node.get("id", "")))
    if not target_ids:
        return []
    target_set = set(target_ids)

    distance: dict[str, int] = {tid: 0 for tid in target_ids}
    parent: dict[str, tuple[str, str]] = {}
    frontier = deque(target_ids)
    while frontier:
        current = frontier.popleft()
        for neighbour, label in reverse.get(current, ()):
            if neighbour in distance:
                continue
            distance[neighbour] = distance[current] + 1
            parent[neighbour] = (current, label)
            frontier.append(neighbour)

    paths: list[dict] = []
    for node in nodes:
        node_id = str(node.get("id", ""))
        if node_id in target_set or node_id not in distance:
            continue
        node_type = str(node.get("type", "") or "").lower()
        if node_type not in ("user", "users", "computer", "computers"):
            continue
        chain_ids = [node_id]
        chain_labels: list[str] = []
        cursor = node_id
        while cursor not in target_set:
            hop = parent.get(cursor)
            if hop is None:
                break
            cursor, label = hop
            chain_ids.append(cursor)
            chain_labels.append(label)
        if cursor not in target_set:
            continue
        target_node = node_index[cursor]
        paths.append(
            {
                "nodes": chain_ids,
                "labels": chain_labels,
                "hops": len(chain_labels),
                "entry": {"id": node_id, "label": node.get("label", ""), "type": node.get("type", "")},
                "target": target_node.get("label", ""),
            }
        )

    paths.sort(key=lambda item: (item["hops"], str(item["entry"]["label"])))
    return paths[:max_paths]


def extract_attack_vectors(nodes: list[dict], edges: list[dict]) -> dict:
    """Extract privileged accounts, dangerous rights and AD attack paths.

    Args:
        nodes: Graph nodes produced by :func:`process_bloodhound_zip`.
        edges: Graph edges produced by :func:`process_bloodhound_zip`.

    Returns:
        Structured BloodHound attack-vector data for C2 and world-model views.
    """
    ad_data = {
        "privileged_accounts": [],
        "dangerous_permissions": [],
        "potential_attack_paths": [],
        "golden_paths": [],
        "misconfigurations": [],
        "roast_candidates": [],
    }
    node_index = {str(node.get("id", "")): node for node in nodes}
    for node in nodes:
        node_type = str(node.get("type", "") or "").lower()
        if node_type in ("user", "users", "group", "groups") and _normalized_label(node) in [
            "domain admins",
            "enterprise admins",
            "administrators",
        ]:
            ad_data["privileged_accounts"].append(
                {"id": node["id"], "label": node["label"], "type": node["type"], "details": node["title"]}
            )

    dangerous_rights = ["GenericAll", "WriteDacl", "WriteOwner", "Owns", "AllExtendedRights", "DCSync"]
    for edge in edges:
        if edge.get("label") in dangerous_rights:
            source_id, target_id = edge_endpoints(edge)
            source_node = node_index.get(source_id)
            target_node = node_index.get(target_id)
            if source_node and target_node:
                ad_data["dangerous_permissions"].append(
                    {
                        "from": source_node["label"],
                        "to": target_node["label"],
                        "right": edge["label"],
                        "source_type": source_node["type"],
                        "target_type": target_node["type"],
                    }
                )

    domain_admin_group = next((node for node in nodes if _normalized_label(node) == "domain admins"), None)
    if domain_admin_group:
        paths = []
        for edge in edges:
            source_id, target_id = edge_endpoints(edge)
            if target_id == domain_admin_group["id"] and edge.get("label") == "MemberOf":
                source_node = node_index.get(source_id)
                if source_node:
                    paths.append(
                        {
                            "path": f"{source_node['label']} -> Domain Admins",
                            "type": source_node["type"],
                            "details": f"{source_node['type']} has direct membership to Domain Admins",
                        }
                    )
            if edge.get("label") in ["AdminTo", "DCSync"]:
                source_node = node_index.get(source_id)
                target_node = node_index.get(target_id)
                if source_node and target_node:
                    paths.append(
                        {
                            "path": f"{source_node['label']} -> {target_node['label']}",
                            "type": edge["label"],
                            "details": f"{source_node['type']} has {edge['label']} rights on {target_node['type']}",
                        }
                    )
        ad_data["potential_attack_paths"] = paths

    for node in nodes:
        if str(node.get("type", "") or "").lower() in ("computer", "computers"):
            try:
                properties = json.loads(node.get("title", "{}"))
            except (TypeError, ValueError):
                properties = {}
            if isinstance(properties, dict) and properties.get("unconstraineddelegation", False):
                ad_data["misconfigurations"].append(
                    {
                        "label": node["label"],
                        "type": "Unconstrained Delegation",
                        "details": "Computer allows unconstrained delegation, enabling potential privilege escalation.",
                    }
                )
    ad_data["golden_paths"] = find_golden_paths(nodes, edges)
    for node in nodes:
        if str(node.get("type", "") or "").lower() not in ("user", "users"):
            continue
        try:
            properties = json.loads(node.get("title", "{}"))
        except (TypeError, ValueError):
            properties = {}
        if not isinstance(properties, dict) or not properties.get("enabled", False):
            continue
        if properties.get("hasspn", False) and _normalized_label(node) != "krbtgt":
            ad_data["roast_candidates"].append({"label": node.get("label", ""), "method": "kerberoast"})
        if properties.get("dontreqpreauth", False):
            ad_data["roast_candidates"].append({"label": node.get("label", ""), "method": "asreproast"})
    return ad_data


def process_bloodhound_zip(zip_filepath: str | Path) -> tuple[list[dict], list[dict], str | None, dict]:
    """Parse BloodHound JSON members without extracting them to disk.

    Args:
        zip_filepath: BloodHound collector ZIP path.

    Returns:
        ``(nodes, edges, error_message, attack_vectors)`` compatible with the
        original C2 ingestor.
    """
    nodes_data: dict[str, dict] = {}
    edges_data: list[dict] = []
    error_message = None
    ad_data: dict = {}
    try:
        with zipfile.ZipFile(zip_filepath, "r") as zip_ref:
            json_files = [name for name in zip_ref.namelist() if name.endswith(".json")]
            if not json_files:
                return [], [], "No JSON files found in the ZIP", {}
            for name in json_files:
                with zip_ref.open(name) as handle:
                    try:
                        data = json.load(handle)
                        items = data.get("data", []) if isinstance(data, dict) else data
                        if not isinstance(items, list):
                            continue
                        for item in items:
                            if "ObjectIdentifier" in item and "Properties" in item:
                                node_id = item["ObjectIdentifier"]
                                if node_id not in nodes_data:
                                    properties = item["Properties"]
                                    nodes_data[node_id] = {
                                        "id": node_id,
                                        "label": properties.get("name", node_id),
                                        "title": json.dumps(properties, indent=2),
                                        "type": name.split("_")[1].replace(".json", ""),
                                    }
                            if "Aces" in item and isinstance(item["Aces"], list):
                                for ace in item["Aces"]:
                                    if "PrincipalSID" in ace and "RightName" in ace:
                                        edges_data.append(
                                            {
                                                "from": item["ObjectIdentifier"],
                                                "to": ace["PrincipalSID"],
                                                "label": ace["RightName"],
                                                "origin": "ace",
                                            }
                                        )
                            if "PrimaryGroupSID" in item and item["PrimaryGroupSID"]:
                                edges_data.append(
                                    {
                                        "from": item["ObjectIdentifier"],
                                        "to": item["PrimaryGroupSID"],
                                        "label": "MemberOf",
                                        "origin": _PRIMARY_GROUP_ORIGIN,
                                    }
                                )
                    except json.JSONDecodeError:
                        error_message = f"Error decoding JSON in {name}: "
                    except Exception:
                        error_message = f"Error processing {name}: "
        if not nodes_data and not edges_data:
            error_message = "No valid nodes or edges extracted from the ZIP"
        ad_data = extract_attack_vectors(list(nodes_data.values()), edges_data)
    except FileNotFoundError:
        error_message = f"File not found: {zip_filepath}"
    except zipfile.BadZipFile:
        error_message = f"Invalid or corrupted ZIP file: {zip_filepath}"
    except Exception as exc:
        error_message = "An unexpected error occurred while processing BloodHound ZIP"
        log.warning("%s: %s", error_message, exc)
    return list(nodes_data.values()), edges_data, error_message, ad_data


def snapshot_zip_state(directory: str | Path) -> dict[str, tuple[int, int]]:
    """Return ZIP path to ``(mtime_ns, size)`` for change detection."""
    state: dict[str, tuple[int, int]] = {}
    try:
        for path in Path(directory).glob("*.zip"):
            try:
                stat = path.stat()
            except OSError:
                continue
            if path.is_file():
                state[str(path)] = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        pass
    return state


def changed_zip_files(before: dict[str, tuple[int, int]], directory: str | Path) -> list[Path]:
    """Return ZIP files created or modified since a prior snapshot."""
    after = snapshot_zip_state(directory)
    return [Path(name) for name in sorted(after) if before.get(name) != after[name]]


def _file_sha256(path: Path) -> str:
    """Hash one collector artifact in bounded chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_HASH_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def merge_bloodhound_data(
    zip_filepath: str | Path,
    nodes: list[dict],
    edges: list[dict],
    ad_data: dict,
    target: str = "",
    world=None,
) -> dict:
    """Fuse one parsed collection into the world model exactly once.

    Args:
        zip_filepath: Source ZIP used for identity and provenance.
        nodes: Parsed BloodHound nodes.
        edges: Parsed BloodHound edges.
        ad_data: Extracted attack-vector summary.
        target: Optional collector target bound to a host note.
        world: Optional WorldModel-compatible instance for isolated callers.

    Returns:
        Fusion summary with counts, identity and idempotency status.
    """
    path = Path(zip_filepath)
    result = {
        "ok": False,
        "error": "",
        "sha256": "",
        "already_ingested": False,
        "nodes": len(nodes),
        "edges": len(edges),
        "relations_added": 0,
    }
    if not nodes and not edges:
        result["error"] = "No valid data extracted from the ZIP"
        return result
    try:
        from modules.world_model import NetworkRelation, get_world_model

        digest = _file_sha256(path)
        result["sha256"] = digest
        if world is None:
            world = get_world_model()
            world.reload()
        previous = world.read_section(BLOODHOUND_SECTION) or {}
        collections = dict(previous.get("collections", {})) if isinstance(previous, dict) else {}
        if digest in collections:
            result.update(ok=True, already_ingested=True)
            return result
        relations = []
        for edge in edges:
            if not edge.get("from") or not edge.get("to") or not edge.get("label"):
                continue
            source_id, target_id = edge_endpoints(edge)
            relations.append(
                NetworkRelation(
                    source=f"ad:{source_id}",
                    target=f"ad:{target_id}",
                    relation=f"bloodhound:{edge['label']}",
                    attributes={"source": BLOODHOUND_SECTION},
                )
            )
        result["relations_added"] = world.merge_relations(relations)
        collections[digest] = {
            "source": path.name,
            "target": str(target or ""),
            "ingested_at": datetime.now(UTC).isoformat(),
            "nodes": nodes,
            "edges": edges,
            "attack_vectors": ad_data,
        }
        world.write_section(BLOODHOUND_SECTION, {"collections": collections})
        if target:
            world.add_note(
                str(target),
                f"BloodHound {path.name}: {len(nodes)} nodes, {len(edges)} edges, sha256={digest[:12]}",
            )
        result["ok"] = True
    except Exception as exc:
        result["error"] = str(exc)
        log.warning("BloodHound world-model fusion failed for %s: %s", path, exc)
    return result


def ingest_bloodhound_zip(zip_filepath: str | Path, target: str = "", world=None) -> dict:
    """Parse and fuse one BloodHound ZIP, returning a serializable summary."""
    nodes, edges, error, ad_data = process_bloodhound_zip(zip_filepath)
    if error:
        return {
            "ok": False,
            "error": error,
            "sha256": "",
            "already_ingested": False,
            "nodes": len(nodes),
            "edges": len(edges),
            "relations_added": 0,
        }
    return merge_bloodhound_data(zip_filepath, nodes, edges, ad_data, target=target, world=world)


def ingest_changed_bloodhound_zips(
    before: dict[str, tuple[int, int]], directory: str | Path, target: str = "", world=None
) -> list[dict]:
    """Ingest every ZIP created or modified after a collector invocation."""
    results = []
    for path in changed_zip_files(before, directory):
        result = ingest_bloodhound_zip(path, target=target, world=world)
        result["path"] = str(path)
        results.append(result)
    return results
