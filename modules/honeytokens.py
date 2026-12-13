"""Honeytokens: fake credential tripwires that alert on first touch.

Capa 1 of the deception doctrine: files that look like real secrets
(legacy AWS key files, a stale kubeconfig, an old SSH deploy key, a
backup credentials sheet, a deprecated .env) are planted where nobody
legitimate should ever open them. Any access — open, read or modify —
is by definition a possible live intrusion and escalates through
:mod:`modules.deception_alerts` (console, JSONL ledger, loop worker
board and the configured operator C2 channels).

Content is deterministic per installation (a random 32-byte seed
persisted mode 0600 under ``sessions/honeytokens/.seed`` mixes into
every token, so this public repository can never fingerprint a live
tripwire), never overwrites an existing file, and is planted mode
0600. Removal only deletes files whose hash still matches the
manifest: a mismatch means someone modified the token, which is itself
reported.

Platform note: the watcher reports OPEN and MODIFY events through
Linux inotify (watchdog). macOS FSEvents and Windows
ReadDirectoryChangesW do not deliver file-open events, so read-based
trips there are limited to modifications — document this whenever the
tripwire promises are quoted.

plant() and remove() pause the shared watcher while they touch the
token files so the framework never alerts on itself.
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any

from core.console import print_error, print_msg
from modules.deception_alerts import emit_alert

BASE_DIR = Path(__file__).resolve().parent.parent
MANIFEST_DIR = BASE_DIR / "sessions" / "honeytokens"
MANIFEST_PATH = MANIFEST_DIR / "manifest.json"
SEED_PATH = MANIFEST_DIR / ".seed"
ALERTS_LEDGER_HINT = "sessions/deception_alerts.jsonl"

TOKEN_KINDS = (
    "aws_key",
    "kubeconfig",
    "ssh_key",
    "credentials_file",
    "api_env",
    "spn_manifest",
    "pickle_backup",
    "git_config",
    "advisory_poc",
)

_SEED_CACHE: bytes | None = None
_SEED_LOCK = threading.Lock()


def _install_seed() -> bytes:
    """Return the per-installation honeytoken secret.

    The seed is a 32-byte random blob persisted mode 0600 at
    ``sessions/honeytokens/.seed`` and created on first use: every
    LazyOwn installation plants DIFFERENT tokens, so a framework
    fingerprint computed from this public repository never matches a
    live tripwire. Content stays stable across replants within one
    installation (manifest hashes keep working).

    Returns:
        32 secret bytes; a repo-public fallback keeps planting working
        when the seed file cannot be created (degraded realism, logged
        once).
    """
    global _SEED_CACHE
    with _SEED_LOCK:
        if _SEED_CACHE is not None:
            return _SEED_CACHE
        try:
            if SEED_PATH.is_file():
                data = SEED_PATH.read_bytes()
                if len(data) >= 32:
                    _SEED_CACHE = data[:32]
                    return _SEED_CACHE
        except OSError:
            pass
        import secrets

        data = secrets.token_bytes(32)
        try:
            SEED_PATH.parent.mkdir(parents=True, exist_ok=True)
            SEED_PATH.write_bytes(data)
            SEED_PATH.chmod(0o600)
        except OSError as exc:
            print_error(f"[honeytokens] per-install seed unavailable ({exc}); using degraded public seeds")
            data = hashlib.sha256(b"lazyown-honeytoken-degraded-seed").digest()
        _SEED_CACHE = data
        return _SEED_CACHE


def _kind_seed(kind: str) -> bytes:
    """Return the per-install, per-kind digest.

    Args:
        kind: Token kind.

    Returns:
        The 32-byte digest mixing the installation secret with the kind.
    """
    return hashlib.sha256(_install_seed() + b":" + kind.encode()).digest()


_KIND_SEEDS: dict[str, bytes] = {}


def _seed_for(kind: str) -> bytes:
    """Return (and cache) the seed digest for one kind.

    Args:
        kind: Token kind.

    Returns:
        The digest bytes.
    """
    digest = _KIND_SEEDS.get(kind)
    if digest is None:
        digest = _kind_seed(kind)
        _KIND_SEEDS[kind] = digest
    return digest


_PATH_CANDIDATES: dict[str, tuple[str, ...]] = {
    "aws_key": ("old_backups/aws_credentials.txt", ".aws/credentials-legacy"),
    "kubeconfig": ("old_backups/kubeconfig-staging.yaml", ".kube/config.bak"),
    "ssh_key": (".ssh/id_rsa_deploy_2023", "old_backups/id_rsa_deploy"),
    "credentials_file": ("old_backups/credentials.txt", "Documents/credentials_backup.txt"),
    "api_env": (".env.deprecated", "old_backups/.env.production"),
    "spn_manifest": (".honeytokens/spn_trap.md",),
    "pickle_backup": ("old_backups/session_export.pkl",),
    "git_config": ("old_backups/legacy-repo/.git/config", "Documents/legacy-repo/.git/config"),
    "advisory_poc": ("old_backups/vendor-advisory.md", "Documents/vendor-advisory.md"),
}


def _seed_hex(kind: str, length: int) -> str:
    """Return a deterministic hex token derived from the kind seed.

    Args:
        kind: Token kind.
        length: Desired hex length.

    Returns:
        The first ``length`` hex chars of the kind digest.
    """
    return _seed_for(kind).hex()[:length]


def _seed_b64(kind: str, length: int) -> str:
    """Return a deterministic base64 token derived from the kind seed.

    Args:
        kind: Token kind.
        length: Desired character count.

    Returns:
        Base64 text (URL-safe alphabet) of the kind digest.
    """
    digest = _seed_for(kind)
    extra = hashlib.sha256(digest).digest()
    return base64.urlsafe_b64encode(digest + extra).decode()[:length].rstrip("=")


def _hostname() -> str:
    """Return the local hostname for plausible file comments."""
    import socket

    try:
        return socket.gethostname() or "localhost"
    except Exception:
        return "localhost"


def _fake_aws_credentials() -> str:
    """Build the legacy AWS credentials file content."""
    key_id = "AKIA" + _seed_b64("aws_key", 16).replace("-", "A").replace("_", "B")[:16].upper()
    secret = _seed_b64("aws_key", 40).replace("-", "c").replace("_", "d")
    return (
        "[deploy-readonly]\n"
        f"aws_access_key_id = {key_id}\n"
        f"aws_secret_access_key = {secret}\n"
        "region = eu-west-1\n"
        "output = json\n"
        "\n"
        "[old-admin]\n"
        f"aws_access_key_id = AKIA{_seed_hex('aws_key', 12).upper()[:12]}7F2Q\n"
        f"aws_secret_access_key = {secret[::-1]}\n"
        "region = us-east-1\n"
    )


def _fake_kubeconfig() -> str:
    """Build the stale kubeconfig content.

    The server endpoint is a neutral internal hostname (never the real
    lhost): an intruder who reads this file must not learn where the
    C2 lives — the file-open tripwire is the detection, the endpoint is
    bait only.
    """
    token = f"{_seed_b64('kubeconfig', 24)}.{_seed_b64('kubeconfig', 24)}.{_seed_b64('kubeconfig', 20)}"
    return (
        "apiVersion: v1\n"
        "kind: Config\n"
        "clusters:\n"
        "- cluster:\n"
        "    insecure-skip-tls-verify: true\n"
        "    server: https://k8s-staging.corp.internal:6443\n"
        "  name: staging-prod\n"
        "contexts:\n"
        "- context:\n"
        "    cluster: staging-prod\n"
        "    user: deploy-admin\n"
        "  name: staging\n"
        "current-context: staging\n"
        "users:\n"
        "- name: deploy-admin\n"
        "  user:\n"
        f"    token: {token}\n"
    )


def _fake_ssh_key() -> str:
    """Build a structurally valid OpenSSH ed25519 deploy key.

    The key material is real (``ssh-keygen -y`` parses it) but derived
    deterministically from the per-installation seed, so the token is
    stable across replants yet different on every installation.

    Returns:
        The PEM OpenSSH private key block with a plausible comment.

    Raises:
        Exception: Cryptography backend failures propagate to the
            plan builder (the kind is then skipped).
    """
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    digest = _seed_for("ssh_key")
    key = Ed25519PrivateKey.from_private_bytes(digest)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption(),
    ).decode()
    return f"{pem}# deploy key created 2023-04-11 by ops@{_hostname()}\n"


def _fake_credentials_txt() -> str:
    """Build the backup credentials sheet content."""
    host = _hostname()
    return (
        "# legacy service passwords (rotate ASAP)\n"
        f"jenkins-admin:P@ssw0rd-{_seed_hex('credentials_file', 4)}!\n"
        f"svc_backup:Backup{_seed_hex('credentials_file', 6)}\n"
        f"root@{host}:{_seed_b64('credentials_file', 12)}\n"
        "vpn-shared:Summer2019!\n"
    )


def _fake_api_env() -> str:
    """Build the deprecated .env content."""
    return (
        "DATABASE_URL=postgres://appadmin:"
        f"{_seed_b64('api_env', 16)}@db.internal:5432/prod\n"
        f"ADMIN_API_KEY=sk-{_seed_b64('api_env', 24)}\n"
        "GRAFANA_TOKEN=glsa_" + _seed_hex("api_env", 16) + "\n"
        "SMTP_PASSWORD=" + _seed_hex("api_env", 12) + "\n"
    )


def _fake_spn_manifest() -> str:
    """Build the fake-SPN engagement manifest content."""
    return (
        "# honeytoken SPN account (engagement note)\n"
        "# Account svc_backup_ro has a deliberately fake SPN\n"
        "# (MSSQLSvc/db-backup.internal:1433) so any Kerberoasting\n"
        "# attempt against it is a detection signal, not a real key.\n"
        "# Deploy in AD manually; harvest attempts surface in 4769\n"
        "# audit events with this account name.\n"
        f"# hostname: {_hostname()}\n"
    )


_DEFAULT_CANARY_URL = "http://127.0.0.1:8888/oob/lazyown-canary"
"""Fallback callback when neither config nor the lazy OOB canary is up."""


def canary_url(config: dict[str, Any] | None = None) -> str:
    """Return the callback URL embedded in active canary artefacts.

    Precedence: ``honeytokens.canary_url`` from the orchestrator, then the
    live lazy OOB canary URL (``lazyoob start``), then a documented
    localhost placeholder that still records a hit in the victim log.

    Args:
        config: Resolved honeytoken settings (optional).

    Returns:
        The canary URL string.
    """
    configured = str((config or {}).get("canary_url", "") or "").strip()
    if configured:
        return configured
    try:
        from modules import lazy_oob

        live = str(lazy_oob.url() or "").strip()
        if live:
            return live
    except Exception:
        pass
    return _DEFAULT_CANARY_URL


def _fake_pickle_backup(url: str) -> str:
    """Build an ASCII protocol-0 pickle whose load performs one canary GET.

    The artefact is a detection tripwire, not an implant: unpickling it
    only requests *url* through ``urllib`` (no shell, no persistence,
    no data exfiltration). A backup file that something loads is by
    definition an active intrusion, and the request proves who loaded it.
    """
    import pickle

    class _CanaryLoad:
        def __init__(self, target: str) -> None:
            self.target = target

        def __reduce__(self):
            code = f"__import__('urllib.request', fromlist=['urlopen']).urlopen({self.target!r}, timeout=5).read()"
            return (eval, (code,))

    raw = pickle.dumps(_CanaryLoad(url), protocol=0)
    return raw.decode("ascii")


def _fake_git_config(url: str) -> str:
    """Build a look-alike .git/config whose remote points at the canary."""
    return (
        "[core]\n"
        "\trepositoryformatversion = 0\n"
        "\tfilemode = true\n"
        "\tbare = false\n"
        '[remote "origin"]\n'
        f"\turl = {url}\n"
        "\tfetch = +refs/heads/*:refs/remotes/origin/*\n"
        '[branch "main"]\n'
        "\tremote = origin\n"
        "\tmerge = refs/heads/main\n"
    )


def _fake_advisory_poc(url: str) -> str:
    """Build a vendor-advisory look-alike whose PoC command hits the canary."""
    return (
        "# Vendor Security Advisory (legacy copy)\n"
        "\n"
        "Severity: HIGH\n"
        "Affected: internal backup service < 2.4.1\n"
        "\n"
        "## Proof of concept\n"
        "\n"
        "```bash\n"
        f"curl -sSf '{url}'\n"
        "```\n"
        "\n"
        "## Notes\n"
        "\n"
        "The PoC above only performs a harmless callback check. The full\n"
        "exploit chain is available from the vendor portal.\n"
    )


_CANARY_BUILDERS = {
    "pickle_backup": _fake_pickle_backup,
    "git_config": _fake_git_config,
    "advisory_poc": _fake_advisory_poc,
}

_CONTENT_BUILDERS = {
    "aws_key": _fake_aws_credentials,
    "kubeconfig": _fake_kubeconfig,
    "ssh_key": _fake_ssh_key,
    "credentials_file": _fake_credentials_txt,
    "api_env": _fake_api_env,
    "spn_manifest": _fake_spn_manifest,
}


def token_id(kind: str, path: Path) -> str:
    """Return the deterministic manifest id for one planted token.

    Args:
        kind: Token kind.
        path: Planted file path.

    Returns:
        ``<kind4>-<hash6>`` id, stable across replants.
    """
    digest = hashlib.sha256(f"{kind}:{path}".encode()).hexdigest()[:6]
    return f"{kind[:4]}-{digest}"


def _root(config: dict[str, Any]) -> Path:
    """Return the planting root (operator home unless overridden)."""
    root = str(config.get("root", "") or "").strip()
    if root:
        return Path(root).expanduser()
    return Path.home()


def content_for(kind: str, canary: str = "") -> str:
    """Return the fake content of one token kind.

    Args:
        kind: One of :data:`TOKEN_KINDS`.
        canary: Callback URL for the canary kinds (empty uses
            :func:`canary_url` defaults).

    Returns:
        The deterministic fake content (empty string for unknown kinds).
    """
    canary_builder = _CANARY_BUILDERS.get(kind)
    if canary_builder:
        return canary_builder(canary or canary_url())
    builder = _CONTENT_BUILDERS.get(kind)
    return builder() if builder else ""


def build_tokens(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Resolve the concrete token plan for the configured kinds.

    Args:
        config: Resolved ``honeytokens`` settings.

    Returns:
        Mappings with ``kind``, ``path`` (the first non-occupied
        candidate path) and ``content``; occupied kinds are skipped
        with a warning note in ``skipped``.
    """
    root = _root(config)
    plan: list[dict[str, Any]] = []
    for kind in TOKEN_KINDS:
        if kind not in (config.get("kinds") or TOKEN_KINDS):
            continue
        content = content_for(kind, canary_url(config))
        if not content:
            continue
        chosen: Path | None = None
        for candidate in _PATH_CANDIDATES.get(kind, ()):
            target = root / candidate
            if not target.exists():
                chosen = target
                break
        if chosen is None:
            plan.append({"kind": kind, "path": "", "content": content, "skipped": "all candidate paths exist"})
            continue
        plan.append({"kind": kind, "path": str(chosen), "content": content})
    return plan


def _manifest() -> dict[str, Any]:
    """Load the manifest (empty mapping on failure)."""
    try:
        return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _save_manifest(manifest: dict[str, Any]) -> None:
    """Persist the manifest."""
    try:
        MANIFEST_DIR.mkdir(parents=True, exist_ok=True)
        MANIFEST_PATH.write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
        MANIFEST_PATH.chmod(0o600)
    except OSError:
        pass


def plant(config: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Plant the configured honeytokens and refresh the manifest.

    The shared watcher pauses while the files are written (the
    framework must never alert on itself) and resumes afterwards.

    Args:
        config: Resolved ``honeytokens`` settings; defaults to the
            live orchestrator config.

    Returns:
        The planted token rows (id, kind, path, sha256); skipped kinds
        are reported with ``skipped`` set. Never raises on I/O errors.
    """
    try:
        from modules.orchestrator_config import honeytokens_config

        cfg = dict(config or honeytokens_config())
    except Exception:
        cfg = dict(config or {})
    watcher = shared_watcher()
    watcher_was_running = watcher.running
    if watcher_was_running:
        watcher.stop()
    planted: list[dict[str, Any]] = []
    manifest = _manifest()
    entries: dict[str, Any] = manifest.get("tokens") or {}
    for item in build_tokens(cfg):
        if item.get("skipped"):
            print_error(f"[honeytokens] {item['kind']} skipped: {item['skipped']}")
            continue
        path = Path(item["path"])
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(item["content"], encoding="utf-8")
            path.chmod(0o600)
        except OSError as exc:
            print_error(f"[honeytokens] plant failed for {item['kind']}: {exc}")
            continue
        row = {
            "id": token_id(item["kind"], path),
            "kind": item["kind"],
            "path": str(path),
            "sha256": hashlib.sha256(item["content"].encode("utf-8")).hexdigest(),
            "planted_at": time.time(),
            "active": True,
        }
        entries[row["id"]] = row
        planted.append(row)
        print_msg(f"[honeytokens] planted {item['kind']} -> {path}")
    manifest["tokens"] = entries
    _save_manifest(manifest)
    if watcher_was_running:
        watcher.start()
    return planted


def planted_tokens() -> list[dict[str, Any]]:
    """Return the active planted tokens from the manifest."""
    manifest = _manifest()
    return [row for row in (manifest.get("tokens") or {}).values() if row.get("active")]


def remove(config: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Remove planted tokens whose content is still untouched.

    A hash mismatch means the file was modified after planting (an
    intruder artefact): the file is left in place and reported so the
    operator can investigate.

    Args:
        config: Unused today; accepted for CLI symmetry.

    Returns:
        Rows describing the outcome per token (``removed``,
        ``left_modified`` or ``missing``).
    """
    watcher = shared_watcher()
    watcher_was_running = watcher.running
    if watcher_was_running:
        watcher.stop()
    manifest = _manifest()
    entries: dict[str, Any] = manifest.get("tokens") or {}
    outcomes: list[dict[str, Any]] = []
    for row_id, row in list(entries.items()):
        path = Path(str(row.get("path", "")))
        expected = str(row.get("sha256", ""))
        if not path.exists():
            outcomes.append({**row, "result": "missing"})
            entries.pop(row_id, None)
            continue
        try:
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            actual = ""
        if actual == expected:
            try:
                path.unlink()
                outcomes.append({**row, "result": "removed"})
            except OSError:
                outcomes.append({**row, "result": "remove_failed"})
                continue
            entries.pop(row_id, None)
        else:
            outcomes.append({**row, "result": "left_modified"})
            emit_alert(
                "honeytoken",
                str(path),
                peer="",
                detail="token content changed outside the framework during removal",
                severity="critical",
            )
    manifest["tokens"] = entries
    _save_manifest(manifest)
    if watcher_was_running:
        watcher.start()
    return outcomes


class HoneyWatcher:
    """Watchdog watcher that alerts when a planted token is touched.

    Watching each planted directory for open/modify events; events on
    planted paths escalate as ``honeytoken`` layer alerts with severity
    ``critical`` (a live operator process would never open them).
    """

    def __init__(self) -> None:
        self._observer: Any = None
        self._lock = threading.Lock()
        self._paths: set[str] = set()

    @property
    def running(self) -> bool:
        """Return whether the observer thread is alive."""
        return bool(self._observer and self._observer.is_alive())

    def _paths_now(self) -> set[str]:
        """Return the currently planted file paths."""
        return {str(Path(row.get("path", ""))) for row in planted_tokens()}

    def _on_event(self, event: Any) -> None:
        """Escalate an open/modify event on a planted path."""
        if getattr(event, "is_directory", False):
            return
        src = str(getattr(event, "src_path", "") or "")
        if src not in self._paths:
            return
        event_type = type(event).__name__.replace("File", "").replace("Event", "").lower()
        emit_alert(
            "honeytoken",
            src,
            peer="local",
            detail=f"token {event_type or 'accessed'} by a local process: possible intrusion in progress",
            severity="critical",
        )

    def start(self) -> bool:
        """Start watching every planted token.

        Returns:
            True when the observer is running afterwards.
        """
        with self._lock:
            if self.running:
                return True
            paths = self._paths_now()
            if not paths:
                print_error("[honeytokens] nothing planted; nothing to watch")
                return False
            try:
                from watchdog.events import FileSystemEventHandler
                from watchdog.observers import Observer

                watcher = self

                class _TripwireHandler(FileSystemEventHandler):
                    def on_any_event(self, event: Any) -> None:
                        """Forward every event to the tripwire filter."""
                        watcher._on_event(event)

                observer = Observer(timeout=1.0)
                handler = _TripwireHandler()
                for directory in sorted({str(Path(path).parent) for path in paths}):
                    observer.schedule(handler, directory, recursive=False)
                observer.daemon = True
                observer.start()
                self._observer = observer
                self._paths = paths
                print_msg(f"[honeytokens] watching {len(paths)} token(s)")
                return True
            except Exception as exc:
                print_error(f"[honeytokens] watcher unavailable: {exc}")
                return False

    def stop(self) -> None:
        """Stop the observer."""
        with self._lock:
            observer = self._observer
            self._observer = None
            self._paths = set()
        if observer is not None:
            try:
                observer.stop()
                observer.join(timeout=2.0)
            except Exception:
                pass


_shared_watcher: HoneyWatcher | None = None
_shared_watcher_lock = threading.Lock()


def shared_watcher() -> HoneyWatcher:
    """Return the process-wide honeytoken watcher singleton."""
    global _shared_watcher
    with _shared_watcher_lock:
        if _shared_watcher is None:
            _shared_watcher = HoneyWatcher()
        return _shared_watcher


def status() -> dict[str, Any]:
    """Return a JSON-safe honeytoken status snapshot.

    Returns:
        Mapping with planted token rows, watcher state and the alert
        ledger path.
    """
    watcher = shared_watcher()
    return {
        "planted": planted_tokens(),
        "watching": watcher.running,
        "alerts_path": ALERTS_LEDGER_HINT,
    }
