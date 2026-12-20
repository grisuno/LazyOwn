"""Mutation recipe contract and deterministic application helpers."""

from __future__ import annotations

import json
import random
import re
import secrets
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

SCHEMA_ID = "lazyown.beacon-mutation/v1"
TARGET_BEACON = "beacon"
TARGET_BLACKSANDBEACON = "blacksandbeacon"
TARGET_ALIASES = {
    "beacon": TARGET_BEACON,
    "windows": TARGET_BEACON,
    "windows_beacon": TARGET_BEACON,
    "blacksandbeacon": TARGET_BLACKSANDBEACON,
    "bsb": TARGET_BLACKSANDBEACON,
    "blackwraith": TARGET_BLACKSANDBEACON,
}
TARGETS = frozenset({TARGET_BEACON, TARGET_BLACKSANDBEACON})
LINUX_TARGET = TARGET_BLACKSANDBEACON
ALLOWED_PARAM_KEYS = frozenset(
    {
        "anti_analysis",
        "sleep_base_ms",
        "min_jitter_pct",
        "max_jitter_pct",
        "sleep_obfuscation",
        "malleable_route",
        "user_agent",
        "user_agent_1",
        "user_agent_2",
        "user_agent_3",
        "xor_key_hex",
        "output_name",
        "binary_name",
        "client_id_suffix",
        "masq",
        "compile_on_victim",
        "self_delete",
        "anti_debug",
        "wipe_env",
        "seal_state",
    }
)
ANTI_ANALYSIS_KEYS = frozenset(
    {
        "skip_debugger",
        "skip_bios",
        "skip_uptime",
        "skip_ram",
        "pre_stage_jitter_sec",
        "bios_blacklist",
        "allow_vm_build",
        "lab_insecure_tls",
    }
)
ALLOWED_ENV_KEYS = frozenset(
    {
        "AA_SKIP_DEBUGGER",
        "AA_SKIP_BIOS",
        "AA_SKIP_UPTIME",
        "AA_SKIP_RAM",
        "AA_JITTER_SLEEP",
        "AA_BIOS_TOKENS_C",
        "AA_LAB_CFLAGS",
    }
)
PATCH_SUFFIXES = (".c", ".h", ".sh", ".py")
MAX_PATCHES = 12
MAX_PATCH_BYTES = 2_000_000
MAX_DIFF_CHARS = 2_000_000
CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
ROUTE_RE = re.compile(r"^/[A-Za-z0-9_./-]{0,180}$")
OUTPUT_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}\.exe$")
BINARY_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
XOR_RE = re.compile(r"^0x[0-9a-fA-F]{1,2}$")
SAFE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
BEACON_NONCE_MARKER = "#define PSAPI_VERSION 2"
STUB_NONCE_MARKER = '#define C2_PATH L"/s/beacon_windows.enc"'


class RecipeValidationError(ValueError):
    """Raised when a mutation recipe or patch is malformed."""


@dataclass(frozen=True)
class SourcePatch:
    """One allowlisted unified diff against a sandbox source file."""

    path: str
    sha256: str
    diff: str

    def to_mapping(self) -> dict[str, str]:
        """Serialize the patch for YAML storage."""
        return {"path": self.path, "sha256": self.sha256, "diff": self.diff}


@dataclass(frozen=True)
class BeaconMutationRecipe:
    """One reproducible mutation recipe for a supported beacon target."""

    id: str
    description: str = ""
    target: str = TARGET_BEACON
    params: dict[str, Any] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    patches: tuple[SourcePatch, ...] = ()
    randomize: bool = False
    seed: str = ""
    budget: dict[str, int] = field(default_factory=dict)
    notes: str = ""
    schema: str = SCHEMA_ID

    def to_mapping(self) -> dict[str, Any]:
        """Serialize the recipe to a plain mapping."""
        data: dict[str, Any] = {
            "schema": self.schema,
            "id": self.id,
            "description": self.description,
            "target": self.target,
            "params": dict(self.params),
            "env": dict(self.env),
            "patches": [patch.to_mapping() for patch in self.patches],
            "randomize": self.randomize,
            "budget": dict(self.budget),
            "notes": self.notes,
        }
        if self.seed:
            data["seed"] = self.seed
        return data

    def digest(self) -> str:
        """Return a stable SHA-256 digest over the normalized recipe."""
        import hashlib

        body = json.dumps(self.to_mapping(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(body.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class RenderedRecipe:
    """Recipe resolved with one concrete random seed."""

    recipe: BeaconMutationRecipe
    seed: str
    nonce: str
    params: dict[str, Any]
    env: dict[str, str]

    def resolved_mapping(self) -> dict[str, Any]:
        """Return the candidate-provenance mapping stored in reports."""
        return {
            "recipe_id": self.recipe.id,
            "recipe_digest": self.recipe.digest(),
            "seed": self.seed,
            "nonce": self.nonce,
            "params": self.params,
            "env": self.env,
        }


def _check_text(value: Any, field_name: str, max_length: int = 512) -> str:
    text = str(value if value is not None else "")
    if CONTROL_CHARS_RE.search(text) or len(text) > max_length:
        raise RecipeValidationError(f"{field_name}: invalid control characters or length")
    return text


def _control_flag(value: Any, key: str) -> bool:
    """Validate and normalize a recipe boolean flag.

    Args:
        value: Raw YAML value.
        key: Parameter name used in error messages.

    Returns:
        Normalized boolean.

    Raises:
        RecipeValidationError: On unsupported values.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    text = str(value if value is not None else "").strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    raise RecipeValidationError(f"{key} must be a boolean")


def validate_params(params: Any) -> dict[str, Any]:
    """Validate and copy recipe parameter overrides.

    Args:
        params: Raw mapping from YAML.

    Returns:
        Validated parameter mapping.

    Raises:
        RecipeValidationError: On unknown keys or invalid values.
    """
    if params is None:
        return {}
    if not isinstance(params, dict):
        raise RecipeValidationError("params must be a mapping")
    unknown = sorted(set(params) - ALLOWED_PARAM_KEYS)
    if unknown:
        raise RecipeValidationError(f"unknown params: {', '.join(unknown)}")
    clean: dict[str, Any] = {}
    for key, value in params.items():
        if key == "anti_analysis":
            if not isinstance(value, dict):
                raise RecipeValidationError("anti_analysis must be a mapping")
            bad = sorted(set(value) - ANTI_ANALYSIS_KEYS)
            if bad:
                raise RecipeValidationError(f"unknown anti_analysis keys: {', '.join(bad)}")
            clean[key] = dict(value)
        elif key in ("sleep_base_ms", "min_jitter_pct", "max_jitter_pct"):
            if isinstance(value, bool) or not isinstance(value, int):
                raise RecipeValidationError(f"{key} must be an integer")
            clean[key] = int(value)
        elif key == "sleep_obfuscation":
            clean[key] = _check_text(value, key, 64)
        elif key == "malleable_route":
            route = _check_text(value, key, 181)
            if not ROUTE_RE.fullmatch(route):
                raise RecipeValidationError("malleable_route must start with / and use safe characters")
            clean[key] = route
        elif key == "xor_key_hex":
            key_text = _check_text(value, key, 8)
            if not XOR_RE.fullmatch(key_text):
                raise RecipeValidationError("xor_key_hex must look like 0x33")
            clean[key] = key_text.lower()
        elif key == "output_name":
            name = _check_text(value, key, 64)
            if not OUTPUT_RE.fullmatch(name):
                raise RecipeValidationError("output_name must be a safe .exe filename")
            clean[key] = name
        elif key == "binary_name":
            name = _check_text(value, key, 64)
            if not BINARY_NAME_RE.fullmatch(name) or name in (".", "..") or "/" in name or "\\" in name:
                raise RecipeValidationError("binary_name must be a safe filename")
            clean[key] = name
        elif key == "masq":
            text = _check_text(value, key, 63)
            if not text.strip():
                raise RecipeValidationError("masq must not be empty")
            clean[key] = text
        elif key in ("compile_on_victim", "self_delete", "anti_debug", "wipe_env", "seal_state"):
            clean[key] = _control_flag(value, key)
        elif key == "client_id_suffix":
            suffix = _check_text(value, key, 32)
            if not re.fullmatch(r"[A-Za-z0-9_]+", suffix):
                raise RecipeValidationError("client_id_suffix must be alphanumeric/underscore")
            clean[key] = suffix
        else:
            clean[key] = _check_text(value, key)
    min_jitter = clean.get("min_jitter_pct")
    max_jitter = clean.get("max_jitter_pct")
    if min_jitter is not None and not 0 <= int(min_jitter) <= 90:
        raise RecipeValidationError("min_jitter_pct out of range")
    if max_jitter is not None and not 0 <= int(max_jitter) <= 95:
        raise RecipeValidationError("max_jitter_pct out of range")
    if min_jitter is not None and max_jitter is not None and int(min_jitter) > int(max_jitter):
        raise RecipeValidationError("min_jitter_pct must not exceed max_jitter_pct")
    sleep = clean.get("sleep_base_ms")
    if sleep is not None and not 100 <= int(sleep) <= 600_000:
        raise RecipeValidationError("sleep_base_ms out of range")
    return clean


def validate_env(env: Any) -> dict[str, str]:
    """Validate recipe build environment overrides."""
    if env is None:
        return {}
    if not isinstance(env, dict):
        raise RecipeValidationError("env must be a mapping")
    unknown = sorted(set(env) - ALLOWED_ENV_KEYS)
    if unknown:
        raise RecipeValidationError(f"unknown env keys: {', '.join(unknown)}")
    clean: dict[str, str] = {}
    for key, value in env.items():
        text = _check_text(value, f"env.{key}", 512)
        if key in ("AA_SKIP_DEBUGGER", "AA_SKIP_BIOS", "AA_SKIP_UPTIME", "AA_SKIP_RAM") and text not in ("0", "1"):
            raise RecipeValidationError(f"env.{key} must be 0 or 1")
        clean[str(key)] = text
    return clean


def validate_patch_path(path: str) -> str:
    """Validate a relative source patch path."""
    raw = str(path or "").strip()
    if not raw or "\\" in raw:
        raise RecipeValidationError("patch path must be a POSIX relative path")
    posix = PurePosixPath(raw)
    if posix.is_absolute() or ".." in posix.parts or raw.startswith("."):
        raise RecipeValidationError(f"unsafe patch path: {raw}")
    if posix.name != "Makefile" and not raw.endswith(PATCH_SUFFIXES):
        raise RecipeValidationError(f"patch path suffix not allowed: {raw}")
    return raw


def validate_patches(patches: Any) -> tuple[SourcePatch, ...]:
    """Validate recipe patch declarations."""
    if patches is None:
        return ()
    if not isinstance(patches, list):
        raise RecipeValidationError("patches must be a list")
    if len(patches) > MAX_PATCHES:
        raise RecipeValidationError("too many patches")
    clean: list[SourcePatch] = []
    for index, item in enumerate(patches):
        if not isinstance(item, dict):
            raise RecipeValidationError(f"patch {index} must be a mapping")
        path = validate_patch_path(item.get("path", ""))
        digest = str(item.get("sha256", "") or "").strip().lower()
        if not SHA_RE.fullmatch(digest):
            raise RecipeValidationError(f"patch {path}: sha256 must be 64 hex characters")
        diff = str(item.get("diff", "") or "")
        if not diff.strip() or len(diff) > MAX_DIFF_CHARS:
            raise RecipeValidationError(f"patch {path}: diff is empty or too large")
        clean.append(SourcePatch(path=path, sha256=digest, diff=diff))
    return tuple(clean)


def validate_recipe(data: Any) -> BeaconMutationRecipe:
    """Validate a raw recipe mapping and build the dataclass.

    Args:
        data: Parsed YAML mapping.

    Returns:
        Validated recipe.

    Raises:
        RecipeValidationError: On schema, id or field violations.
    """
    if not isinstance(data, dict):
        raise RecipeValidationError("recipe must be a mapping")
    schema = str(data.get("schema", "") or "")
    if schema != SCHEMA_ID:
        raise RecipeValidationError(f"unsupported schema: {schema or '<missing>'}")
    recipe_id = str(data.get("id", "") or "").strip().lower()
    if not SAFE_ID_RE.fullmatch(recipe_id):
        raise RecipeValidationError("id must match [a-z0-9][a-z0-9_-]{0,63}")
    budget_raw = data.get("budget") or {}
    if not isinstance(budget_raw, dict):
        raise RecipeValidationError("budget must be a mapping")
    budget: dict[str, int] = {}
    for key, value in budget_raw.items():
        if key not in ("max_candidates", "max_seconds", "max_tokens", "candidate_timeout_s", "beacon_loop_rounds"):
            raise RecipeValidationError(f"unknown budget key: {key}")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise RecipeValidationError(f"budget.{key} must be a non-negative integer")
        budget[str(key)] = int(value)
    seed = str(data.get("seed", "") or "").strip().lower()
    if seed and not re.fullmatch(r"[0-9a-f]{8,64}", seed):
        raise RecipeValidationError("seed must be 8-64 hex characters")
    raw_target = str(data.get("target", TARGET_BEACON) or TARGET_BEACON).strip().lower()
    target = TARGET_ALIASES.get(raw_target)
    if target not in TARGETS:
        raise RecipeValidationError(f"unknown target: {raw_target}")
    return BeaconMutationRecipe(
        schema=schema,
        id=recipe_id,
        description=_check_text(data.get("description", ""), "description", 1000),
        target=target,
        params=validate_params(data.get("params")),
        env=validate_env(data.get("env")),
        patches=validate_patches(data.get("patches")),
        randomize=bool(data.get("randomize", False)),
        seed=seed,
        budget=budget,
        notes=_check_text(data.get("notes", ""), "notes", 2000),
    )


def load_recipe(path: str | Path) -> BeaconMutationRecipe:
    """Read and validate one recipe YAML file."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return validate_recipe(data)


def save_recipe(recipe: BeaconMutationRecipe, path: str | Path) -> Path:
    """Write one recipe YAML atomically."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
    temp.write_text(yaml.safe_dump(recipe.to_mapping(), sort_keys=False), encoding="utf-8")
    temp.replace(target)
    return target


def render_recipe(recipe: BeaconMutationRecipe, seed: str | None = None) -> RenderedRecipe:
    """Resolve randomization for one candidate while keeping reproducibility.

    Args:
        recipe: Validated mutation recipe.
        seed: Optional hex seed override. When omitted the recipe seed is
            used, then a fresh random seed.

    Returns:
        Rendered recipe including nonce and resolved params/env.

    Raises:
        RecipeValidationError: On an invalid seed.
    """
    chosen = str(seed or recipe.seed or secrets.token_hex(8)).strip().lower()
    if not re.fullmatch(r"[0-9a-f]{8,64}", chosen):
        raise RecipeValidationError("seed must be 8-64 hex characters")
    rng = random.Random(int(chosen, 16))
    params = dict(recipe.params)
    env = dict(recipe.env)
    nonce = "".join(f"{rng.getrandbits(8):02x}" for _ in range(16))
    if recipe.randomize:
        anti = dict(params.get("anti_analysis") or {})
        if recipe.target != LINUX_TARGET and "xor_key_hex" not in params:
            key = rng.randrange(0x21, 0x7F)
            while key in (0x22, 0x27, 0x5C):
                key = rng.randrange(0x21, 0x7F)
            params["xor_key_hex"] = f"0x{key:02x}"
        if "sleep_base_ms" not in params:
            params["sleep_base_ms"] = rng.randrange(4000, 9001)
        if "min_jitter_pct" not in params and "max_jitter_pct" not in params:
            low = rng.randrange(8, 36)
            high = min(85, low + rng.randrange(15, 51))
            params["min_jitter_pct"] = low
            params["max_jitter_pct"] = high
        if "client_id_suffix" not in params:
            params["client_id_suffix"] = nonce[:6]
        params["anti_analysis"] = anti
    if recipe.target == TARGET_BEACON:
        env.update(_anti_analysis_env(params.get("anti_analysis") or {}))
    return RenderedRecipe(recipe=recipe, seed=chosen, nonce=nonce, params=params, env=env)


def _anti_analysis_env(anti: dict[str, Any]) -> dict[str, str]:
    mapping = {
        "skip_debugger": "AA_SKIP_DEBUGGER",
        "skip_bios": "AA_SKIP_BIOS",
        "skip_uptime": "AA_SKIP_UPTIME",
        "skip_ram": "AA_SKIP_RAM",
        "pre_stage_jitter_sec": "AA_JITTER_SLEEP",
    }
    env: dict[str, str] = {}
    for key, env_key in mapping.items():
        if key in anti:
            env[env_key] = "1" if bool(anti[key]) and env_key != "AA_JITTER_SLEEP" else str(int(anti[key] or 0))
    tokens = anti.get("bios_blacklist")
    if isinstance(tokens, list):
        env["AA_BIOS_TOKENS_C"] = ",".join(f'"{token}"' for token in tokens if str(token).strip())
    elif isinstance(tokens, str) and tokens.strip():
        env["AA_BIOS_TOKENS_C"] = ",".join(f'"{token.strip()}"' for token in tokens.split(",") if token.strip())
    flags = ""
    if bool(anti.get("allow_vm_build", False)):
        flags += " -DLZ_ALLOW_VM"
    if bool(anti.get("lab_insecure_tls", False)):
        flags += " -DLZ_LAB_INSECURE_TLS"
    if flags:
        env["AA_LAB_CFLAGS"] = flags.strip()
    return env


def apply_unified_diff(original: str, diff: str) -> str:
    """Apply a small unified diff in-memory.

    Args:
        original: Source text to patch.
        diff: Unified diff text.

    Returns:
        Patched source text.

    Raises:
        RecipeValidationError: When a hunk cannot be matched.
    """
    lines = original.splitlines(keepends=True)
    diff_lines = diff.splitlines(keepends=True)
    index = 0
    while index < len(diff_lines):
        line = diff_lines[index]
        if line.startswith("---") or line.startswith("+++"):
            index += 1
            continue
        match = HUNK_RE.match(line)
        if not match:
            index += 1
            continue
        old_start = int(match.group(1))
        old_count = int(match.group(2) or 1)
        index += 1
        old_block: list[str] = []
        new_block: list[str] = []
        while index < len(diff_lines):
            candidate = diff_lines[index]
            if candidate.startswith("@@") or candidate.startswith("--- "):
                break
            tag = candidate[:1]
            if tag in (" ", "-"):
                old_block.append(candidate[1:])
            if tag in (" ", "+"):
                new_block.append(candidate[1:])
            index += 1
        if old_count == 0:
            position = max(0, old_start)
            lines[position:position] = new_block
            continue
        position = max(0, old_start - 1)
        if lines[position : position + len(old_block)] != old_block:
            found = -1
            for probe in range(0, len(lines) - len(old_block) + 1):
                if lines[probe : probe + len(old_block)] == old_block:
                    found = probe
                    break
            if found < 0:
                raise RecipeValidationError("patch hunk did not match the sandbox source")
            position = found
        lines[position : position + len(old_block)] = new_block
    return "".join(lines)


def apply_patches(source_root: Path, patches: tuple[SourcePatch, ...]) -> list[str]:
    """Apply recipe patches inside a sandbox source root.

    Args:
        source_root: Copied beacon source directory.
        patches: Validated source patches.

    Returns:
        Paths patched, in application order.

    Raises:
        RecipeValidationError: On hash mismatch, missing file or bad path.
    """
    import hashlib

    patched: list[str] = []
    root = source_root.resolve()
    for patch in patches:
        relative = validate_patch_path(patch.path)
        target = (source_root / relative).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise RecipeValidationError(f"patch escapes sandbox: {relative}") from exc
        if not target.is_file() or target.is_symlink():
            raise RecipeValidationError(f"patch target missing or symlink: {relative}")
        raw = target.read_bytes()
        if hashlib.sha256(raw).hexdigest() != patch.sha256:
            raise RecipeValidationError(f"patch base hash mismatch: {relative}")
        text = raw.decode("utf-8", errors="surrogateescape")
        target.write_text(apply_unified_diff(text, patch.diff), encoding="utf-8", errors="surrogateescape")
        patched.append(relative)
    return patched


def inject_build_nonce(source_root: Path, nonce: str) -> None:
    """Inject a per-candidate compiled nonce into the sandbox gen script.

    The nonce changes compiled binaries without touching repository source.

    Args:
        source_root: Sandbox beacon source directory holding ``gen_beacon.sh``.
        nonce: Hex nonce generated for the candidate.

    Raises:
        RecipeValidationError: When the script markers are missing.
    """
    if not re.fullmatch(r"[0-9a-f]{16,64}", nonce):
        raise RecipeValidationError("nonce must be 16-64 hex characters")
    script = source_root / "gen_beacon.sh"
    if not script.is_file():
        raise RecipeValidationError("sandbox gen_beacon.sh missing")
    text = script.read_text(encoding="utf-8", errors="surrogateescape")
    beacon_line = f'{BEACON_NONCE_MARKER}\nstatic const char LZ_BUILD_NONCE[] __attribute__((used)) = "{nonce}";'
    stub_line = f'{STUB_NONCE_MARKER}\nstatic const char LZ_BUILD_NONCE[] __attribute__((used)) = "{nonce}";'
    if BEACON_NONCE_MARKER not in text or STUB_NONCE_MARKER not in text:
        raise RecipeValidationError("gen_beacon.sh nonce markers missing")
    text = text.replace(BEACON_NONCE_MARKER, beacon_line, 1)
    text = text.replace(STUB_NONCE_MARKER, stub_line, 1)
    script.write_text(text, encoding="utf-8", errors="surrogateescape")


@dataclass
class RecipeStore:
    """Filesystem store for mutation seeds, promoted profiles and reports."""

    root: Path = Path("sessions/beacon_mutations")
    seeds_dir: Path = Path("config/beacon_mutations")

    @property
    def profiles_dir(self) -> Path:
        """Directory holding promoted recipes."""
        return self.root / "profiles"

    @property
    def work_dir(self) -> Path:
        """Directory holding disposable candidate sandboxes."""
        return self.root / "work"

    @property
    def reports_dir(self) -> Path:
        """Directory holding per-run JSONL reports."""
        return self.root / "reports"

    def list_seeds(self) -> list[BeaconMutationRecipe]:
        """Load every valid seed recipe, skipping malformed files."""
        recipes: list[BeaconMutationRecipe] = []
        for path in sorted(self.seeds_dir.glob("*.yaml")):
            try:
                recipes.append(load_recipe(path))
            except (OSError, yaml.YAMLError, RecipeValidationError):
                continue
        return recipes

    def list_profiles(self) -> list[BeaconMutationRecipe]:
        """Load every valid promoted profile, newest first."""
        recipes: list[BeaconMutationRecipe] = []
        for path in sorted(self.profiles_dir.glob("*.yaml")):
            try:
                recipes.append(load_recipe(path))
            except (OSError, yaml.YAMLError, RecipeValidationError):
                continue
        return recipes

    def save_profile(self, recipe: BeaconMutationRecipe) -> Path:
        """Persist one promoted recipe YAML."""
        return save_recipe(recipe, self.profiles_dir / f"{recipe.id}.yaml")

    def delete_profile(self, recipe_id: str) -> bool:
        """Remove one promoted recipe by id."""
        safe = str(recipe_id or "").strip().lower()
        if not SAFE_ID_RE.fullmatch(safe):
            return False
        path = self.profiles_dir / f"{safe}.yaml"
        try:
            path.unlink()
        except OSError:
            return False
        return True

    def latest_profile(self) -> BeaconMutationRecipe | None:
        """Return the newest promoted profile by modification time."""
        profiles = self.list_profiles()
        if not profiles:
            return None
        paths = {profile.id: self.profiles_dir / f"{profile.id}.yaml" for profile in profiles}
        paths = {key: path for key, path in paths.items() if path.is_file()}
        if not paths:
            return profiles[-1]
        newest = max(paths, key=lambda key: paths[key].stat().st_mtime)
        return next(profile for profile in profiles if profile.id == newest)

    def append_report(self, run_id: str, row: dict[str, Any]) -> Path:
        """Append one JSONL audit row for a mutation run."""
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        path = self.reports_dir / f"{run_id}.jsonl"
        entry = {"ts": datetime.now(UTC).isoformat(), **row}
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")
        return path

    def cleanup_work(self, run_id: str) -> None:
        """Remove one run's disposable sandbox directory."""
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(run_id or ""))
        target = self.work_dir / safe
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
