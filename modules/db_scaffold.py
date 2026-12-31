"""Generic SQLite CRUD scaffolding for every LazyOwn framework database.

The scaffold introspects each registered SQLite file at request time and
builds table/column allowlists from the live schema. Table names, column
names and ordering expressions are never interpolated from raw request
input: they must match the allowlist and are quoted defensively, while
every value travels as a bound parameter. System tables and FTS shadow
tables are hidden, secret-looking columns are redacted on read, and
missing files are never created by CRUD operations.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_PAGE_LIMIT = 50
MAX_PAGE_LIMIT = 200
BUSY_TIMEOUT_MS = 5000
MAX_FILTER_VALUES = 100
MAX_TEXT_BYTES = 1_048_576
MAX_MESSAGE_TEXT = 120
REDACTED = "***REDACTED***"

_FILTER_OPERATORS = frozenset({"eq", "ne", "lt", "lte", "gt", "gte", "like", "in", "isnull"})
_COMPARISON_SQL = {
    "eq": "=",
    "ne": "!=",
    "lt": "<",
    "lte": "<=",
    "gt": ">",
    "gte": ">=",
}
_ROWID_ALIASES = ("rowid", "_rowid_", "oid")
_WITHOUT_ROWID_RE = re.compile(r"\bWITHOUT\s+ROWID\b", re.IGNORECASE)
_PROTECTED_TABLE_RE = re.compile(
    r"(?:^|_)(?:rbac|audit|approval|approvals|lease|leases|account|accounts)(?:$|_)",
    re.IGNORECASE,
)
_SENSITIVE_COLUMN_RE = re.compile(
    r"(?:^|_)(?:password|passwd|passphrase|secret|token|api_key|apikey|ciphertext|"
    r"credential|credentials|cookie|authorization|private_key|mfa_secret|recovery_codes)(?:$|_)",
    re.IGNORECASE,
)


class ScaffoldError(Exception):
    """Base error for database scaffolding operations."""


class DatabaseNotFound(ScaffoldError):
    """Raised when a database name is unknown or its file is unavailable."""


class TableNotFound(ScaffoldError):
    """Raised when a table is missing from the introspected allowlist."""


class RowNotFound(ScaffoldError):
    """Raised when a keyed row does not exist."""


class ValidationError(ScaffoldError):
    """Raised when request input fails schema or type validation."""


class ConflictError(ScaffoldError):
    """Raised when SQLite rejects an integrity constraint."""


class StorageError(ScaffoldError):
    """Raised for unexpected SQLite failures without leaking SQL."""


@dataclass(frozen=True)
class DatabaseSpec:
    """Registry entry for one framework-owned SQLite database.

    Attributes:
        name: Stable logical name used in URLs.
        relative_path: Path relative to the sessions root.
        label: Human-readable title.
        description: Short description for API discovery.
        env_var: Optional environment variable overriding the database path.
    """

    name: str
    relative_path: str
    label: str
    description: str
    env_var: str = ""


DATABASE_SPECS: tuple[DatabaseSpec, ...] = (
    DatabaseSpec(
        name="lazyown",
        relative_path="db/lazyown.db",
        label="Campaign database",
        description="Workspaces, hosts, services, vulnerabilities, credentials, loot and notes",
    ),
    DatabaseSpec(
        name="campaign",
        relative_path="db/campaign.db",
        label="Campaign spine",
        description="Normalized campaign events, file offsets, world frames and artifacts",
        env_var="LAZYOWN_CAMPAIGN_DB",
    ),
    DatabaseSpec(
        name="loop_state",
        relative_path="db/loop_state.db",
        label="Loop state",
        description="Autonomous loop leases, budgets, events, notifications, RBAC and threat intel",
        env_var="LAZYOWN_LOOP_DB",
    ),
    DatabaseSpec(
        name="hebb",
        relative_path="lazy/hebb.sqlite",
        label="LazyHebb memory",
        description="Zero-inference inter-agent semantic memory",
        env_var="LAZYOWN_HEBB_DB",
    ),
    DatabaseSpec(
        name="memory",
        relative_path="memory.db",
        label="Episodic memory",
        description="Loop command outcomes and FTS-indexed experiences",
    ),
    DatabaseSpec(
        name="apt_distil",
        relative_path="apt_distil/experience.db",
        label="APT distillation experience",
        description="Scenario attempts and EDR feedback",
        env_var="LAZYOWN_APT_DISTIL_DB",
    ),
    DatabaseSpec(
        name="cve_snapshot",
        relative_path="cve_local/snapshot.db",
        label="Local CVE snapshot",
        description="Offline NVD CVEs, Exploit-DB rows and service context",
    ),
    DatabaseSpec(
        name="cve_service_context",
        relative_path="cve_local/service_context.db",
        label="CVE service context",
        description="Dedicated service-to-CVE context database path",
    ),
    DatabaseSpec(
        name="traffic",
        relative_path="traffic/index.sqlite",
        label="Traffic recorder index",
        description="Recorded HTTP exchange index and blob references",
    ),
    DatabaseSpec(
        name="hive",
        relative_path="hive/hive_memory.db",
        label="Hive memory",
        description="Episodic hive events and drone state persistence",
    ),
    DatabaseSpec(
        name="phishing",
        relative_path="phishing/tracking.db",
        label="Phishing tracking",
        description="Phishing campaign, behavioral and multivector tracking",
    ),
    DatabaseSpec(
        name="c2",
        relative_path="c2.db",
        label="C2 API database",
        description="Database path configured for the versioned C2 API",
    ),
)


def default_sessions_root() -> Path:
    """Return the sessions root used to resolve relative database paths.

    Returns:
        ``LAZYOWN_SESSIONS_DIR`` when set, else ``sessions``.
    """
    raw = str(os.environ.get("LAZYOWN_SESSIONS_DIR", "") or "").strip()
    return Path(raw).expanduser() if raw else Path("sessions")


def database_specs() -> dict[str, DatabaseSpec]:
    """Return the framework database registry.

    Returns:
        Ordered mapping of logical database name to :class:`DatabaseSpec`.
    """
    return {spec.name: spec for spec in DATABASE_SPECS}


def _spec_path(spec: DatabaseSpec, sessions_root: str | Path | None) -> Path:
    """Resolve one registry entry to a filesystem path."""
    if sessions_root is not None:
        return Path(sessions_root) / spec.relative_path
    override = str(os.environ.get(spec.env_var, "") or "").strip() if spec.env_var else ""
    if override:
        return Path(override).expanduser()
    return default_sessions_root() / spec.relative_path


def _spec(db_name: str, sessions_root: str | Path | None) -> DatabaseSpec:
    """Look up one database name or raise :class:`DatabaseNotFound`."""
    spec = database_specs().get(str(db_name or ""))
    if spec is None:
        raise DatabaseNotFound(f"unknown database: {str(db_name)[:MAX_MESSAGE_TEXT]}")
    return spec


def _quote_ident(value: str) -> str:
    """Quote an already allowlisted SQLite identifier defensively."""
    return '"' + str(value).replace('"', '""') + '"'


@contextmanager
def _connection(
    spec: DatabaseSpec, sessions_root: str | Path | None, *, readonly: bool
) -> Iterator[sqlite3.Connection]:
    """Open a configured connection for a registry database.

    Args:
        spec: Registry entry being opened.
        sessions_root: Optional root used to resolve the file.
        readonly: Open with ``mode=ro`` and ``PRAGMA query_only=ON``.

    Yields:
        An open connection with ``sqlite3.Row`` rows.

    Raises:
        DatabaseNotFound: When the database file is absent.
        StorageError: When SQLite refuses the connection.
    """
    path = _spec_path(spec, sessions_root)
    if not path.is_file():
        raise DatabaseNotFound(f"database unavailable: {spec.name}")
    connection: sqlite3.Connection | None = None
    try:
        if readonly:
            uri = f"{path.resolve().as_uri()}?mode=ro"
            connection = sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_MS / 1000.0)
            connection.execute("PRAGMA query_only=ON")
        else:
            connection = sqlite3.connect(str(path), timeout=BUSY_TIMEOUT_MS / 1000.0)
            connection.execute("PRAGMA foreign_keys=ON")
            try:
                connection.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:
                pass
        connection.row_factory = sqlite3.Row
        connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        yield connection
    except sqlite3.Error as exc:
        raise StorageError("database unavailable") from exc
    finally:
        if connection is not None:
            connection.close()


def _table_names(connection: sqlite3.Connection) -> list[str]:
    """List ordinary user tables, excluding SQLite internals and FTS shadows."""
    try:
        rows = connection.execute("PRAGMA main.table_list").fetchall()
        return sorted(
            str(row["name"])
            for row in rows
            if str(row["schema"]) == "main"
            and str(row["type"]) == "table"
            and not str(row["name"]).startswith("sqlite_")
            and not _is_protected_table(str(row["name"]))
        )
    except sqlite3.OperationalError:
        rows = connection.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'").fetchall()
        virtual_names = [
            str(row["name"])
            for row in rows
            if "using fts" in str(row["sql"] or "").lower() or "using rtree" in str(row["sql"] or "").lower()
        ]
        names: list[str] = []
        for row in rows:
            name = str(row["name"])
            if name.startswith("sqlite_") or name in virtual_names:
                continue
            if any(name.startswith(prefix + "_") for prefix in virtual_names):
                continue
            if _is_protected_table(name):
                continue
            names.append(name)
        return sorted(names)


def _is_protected_table(name: str) -> bool:
    """Return whether a table is security state excluded from generic CRUD."""
    return bool(_PROTECTED_TABLE_RE.search(str(name or "")))


def _is_sensitive_column(name: str) -> bool:
    """Return whether a column name looks like it stores a secret."""
    return bool(_SENSITIVE_COLUMN_RE.search(str(name or "")))


def _column_meta(connection: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    """Read column metadata for one allowlisted table."""
    rows = connection.execute(f"PRAGMA table_xinfo({_quote_ident(table)})").fetchall()
    columns: list[dict[str, Any]] = []
    for row in rows:
        hidden = int(row["hidden"] or 0)
        generated = hidden in (2, 3)
        columns.append(
            {
                "name": str(row["name"]),
                "type": str(row["type"] or ""),
                "notnull": bool(row["notnull"]),
                "default": row["dflt_value"],
                "primary_key": int(row["pk"] or 0),
                "generated": generated,
                "writable": hidden == 0,
                "sensitive": _is_sensitive_column(str(row["name"])),
            }
        )
    return columns


def _without_rowid(connection: sqlite3.Connection, table: str) -> bool:
    """Return whether a table is declared ``WITHOUT ROWID``."""
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone()
    return bool(row and _WITHOUT_ROWID_RE.search(str(row["sql"] or "")))


def _table_meta(connection: sqlite3.Connection, table: str) -> dict[str, Any]:
    """Build validated table metadata including key columns.

    Raises:
        TableNotFound: When the table is not in the introspected allowlist.
    """
    canonical_name = next((name for name in _table_names(connection) if name == table), None)
    if canonical_name is None:
        raise TableNotFound(f"unknown table: {str(table)[:MAX_MESSAGE_TEXT]}")
    if _is_protected_table(canonical_name):
        raise TableNotFound(f"unknown table: {str(table)[:MAX_MESSAGE_TEXT]}")
    columns = _column_meta(connection, canonical_name)
    pk_columns = [
        column["name"] for column in sorted(columns, key=lambda item: item["primary_key"]) if column["primary_key"] > 0
    ]
    without_rowid = _without_rowid(connection, canonical_name)
    if pk_columns:
        key_kind = "primary"
        key_columns = pk_columns
    elif not without_rowid:
        declared = {column["name"].lower() for column in columns}
        alias = next((candidate for candidate in _ROWID_ALIASES if candidate not in declared), "rowid")
        key_kind = "rowid"
        key_columns = [alias]
    else:
        key_kind = "none"
        key_columns = []
    column_by_name = {column["name"]: column for column in columns}
    return {
        "name": canonical_name,
        "columns": columns,
        "column_by_name": column_by_name,
        "key_kind": key_kind,
        "key_columns": key_columns,
        "readable_columns": [column for column in columns if column["writable"] or column["generated"]],
        "writable_columns": [column for column in columns if column["writable"]],
    }


def _public_column(column: dict[str, Any]) -> dict[str, Any]:
    """Return the JSON-facing projection of one column."""
    return {
        "name": column["name"],
        "type": column["type"],
        "notnull": column["notnull"],
        "default": column["default"],
        "primary_key": column["primary_key"],
        "generated": column["generated"],
        "writable": column["writable"],
        "sensitive": column["sensitive"],
    }


def _public_table(table: str, meta: dict[str, Any]) -> dict[str, Any]:
    """Return the JSON-facing projection of one table."""
    return {
        "name": table,
        "columns": [_public_column(column) for column in meta["columns"]],
        "key_kind": meta["key_kind"],
        "key_columns": list(meta["key_columns"]),
    }


def introspect_database(db_name: str, sessions_root: str | Path | None = None) -> dict[str, Any]:
    """Describe a database's tables, columns and row keys.

    Args:
        db_name: Registry database name.
        sessions_root: Optional root overriding relative paths.

    Returns:
        Database metadata with table schemas.

    Raises:
        DatabaseNotFound: When the database is unknown or unavailable.
    """
    spec = _spec(db_name, sessions_root)
    with _connection(spec, sessions_root, readonly=True) as connection:
        tables = [_public_table(table, _table_meta(connection, table)) for table in _table_names(connection)]
    return {
        "name": spec.name,
        "label": spec.label,
        "description": spec.description,
        "available": True,
        "tables": tables,
    }


def table_schema(db_name: str, table: str, sessions_root: str | Path | None = None) -> dict[str, Any]:
    """Describe one table's columns and row key.

    Args:
        db_name: Registry database name.
        table: Table name present in the live schema.
        sessions_root: Optional root overriding relative paths.

    Returns:
        Public table schema projection.

    Raises:
        DatabaseNotFound: When the database is unavailable.
        TableNotFound: When the table is not in the allowlist.
    """
    spec = _spec(db_name, sessions_root)
    with _connection(spec, sessions_root, readonly=True) as connection:
        return _public_table(table, _table_meta(connection, table))


def list_databases(sessions_root: str | Path | None = None) -> list[dict[str, Any]]:
    """List registry databases without exposing filesystem paths.

    Args:
        sessions_root: Optional root overriding relative paths.

    Returns:
        Summary rows with availability and table counts.
    """
    entries: list[dict[str, Any]] = []
    for spec in DATABASE_SPECS:
        path = _spec_path(spec, sessions_root)
        available = path.is_file()
        table_count = 0
        if available:
            try:
                with _connection(spec, sessions_root, readonly=True) as connection:
                    table_count = len(_table_names(connection))
            except ScaffoldError:
                table_count = 0
        entries.append(
            {
                "name": spec.name,
                "label": spec.label,
                "description": spec.description,
                "available": available,
                "tables": table_count,
            }
        )
    return entries


def _select_expressions(meta: dict[str, Any]) -> str:
    """Build the SELECT expression list from allowlisted columns."""
    expressions = [_quote_ident(column["name"]) for column in meta["readable_columns"]]
    if meta["key_kind"] == "rowid":
        alias = _quote_ident(meta["key_columns"][0])
        expressions.append(f"{alias} AS {alias}")
    return ", ".join(expressions)


def _encode_value(value: Any) -> Any:
    """Convert SQLite values into JSON-safe representations."""
    if isinstance(value, bytes):
        return {"__blob__": base64.b64encode(value).decode("ascii")}
    return value


def _row_dict(row: sqlite3.Row, meta: dict[str, Any]) -> dict[str, Any]:
    """Project one SQLite row and redact sensitive columns."""
    sensitive = {column["name"] for column in meta["columns"] if column["sensitive"]}
    result: dict[str, Any] = {}
    for key in row.keys():
        value = row[key]
        if key in sensitive and value not in (None, ""):
            result[key] = REDACTED
        else:
            result[key] = _encode_value(value)
    return result


def _normalize_limit(limit: Any) -> int:
    """Validate a page size within the scaffold bounds."""
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValidationError("limit must be an integer")
    if limit < 1 or limit > MAX_PAGE_LIMIT:
        raise ValidationError(f"limit must be between 1 and {MAX_PAGE_LIMIT}")
    return limit


def _normalize_offset(offset: Any) -> int:
    """Validate a non-negative page offset."""
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValidationError("offset must be a non-negative integer")
    return offset


def _key_column_meta(meta: dict[str, Any], name: str) -> dict[str, Any]:
    """Return metadata for one key column, synthesizing rowid metadata."""
    column = meta["column_by_name"].get(name)
    if column is not None:
        return column
    return {"name": name, "type": "INTEGER", "notnull": True, "writable": False}


def _coerce_scalar(value: Any, column: dict[str, Any]) -> Any:
    """Coerce a JSON scalar to the declared SQLite column affinity."""
    if value is None or isinstance(value, (dict, list)):
        raise ValidationError(f"invalid value for column {column['name']}")
    declared = str(column.get("type", "") or "").upper()
    try:
        if "INT" in declared:
            if isinstance(value, bool):
                return int(value)
            if isinstance(value, float):
                if not value.is_integer():
                    raise ValueError
                return int(value)
            return int(str(value).strip())
        if any(token in declared for token in ("REAL", "FLOA", "DOUB")):
            if isinstance(value, bool):
                return int(value)
            return float(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"invalid value for column {column['name']}") from exc
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return str(value)
    return str(value)


def _normalize_key(meta: dict[str, Any], key: Any) -> list[Any]:
    """Normalize a path or JSON key value against the table key columns."""
    key_columns = meta["key_columns"]
    if not key_columns:
        raise ValidationError("table has no usable key")
    if len(key_columns) == 1:
        raw = key[0] if isinstance(key, list) and len(key) == 1 else key
        if isinstance(raw, list):
            raise ValidationError("key must be a scalar value")
        return [_coerce_scalar(raw, _key_column_meta(meta, key_columns[0]))]
    if isinstance(key, str):
        try:
            decoded = json.loads(key)
        except json.JSONDecodeError as exc:
            raise ValidationError("composite key must be a JSON array") from exc
        key = decoded
    if not isinstance(key, list) or len(key) != len(key_columns):
        raise ValidationError("composite key must match key_columns")
    return [_coerce_scalar(value, _key_column_meta(meta, name)) for value, name in zip(key, key_columns, strict=True)]


def _key_where(meta: dict[str, Any]) -> str:
    """Build the parameterized WHERE clause for the row key."""
    return " AND ".join(f"{_quote_ident(name)} = ?" for name in meta["key_columns"])


def _fetch_row(connection: sqlite3.Connection, meta: dict[str, Any], key_values: list[Any]) -> dict[str, Any] | None:
    """Fetch one row by normalized key values."""
    sql = f"SELECT {_select_expressions(meta)} FROM {_quote_ident(meta['name'])} WHERE {_key_where(meta)}"
    row = connection.execute(sql, key_values).fetchone()
    return _row_dict(row, meta) if row is not None else None


def _escape_like(value: str) -> str:
    """Escape LIKE wildcards with a backslash escape character."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _sensitive_column_names(meta: dict[str, Any]) -> set[str]:
    """Return the column names whose values are redacted on read."""
    return {column["name"] for column in meta["columns"] if column["sensitive"]}


def _reject_sensitive_column(meta: dict[str, Any], name: str) -> None:
    """Reject filtering or ordering on a redacted column."""
    if name in _sensitive_column_names(meta):
        raise ValidationError(f"sensitive column cannot be filtered or ordered: {name[:MAX_MESSAGE_TEXT]}")


def _build_filters(meta: dict[str, Any], filters: dict[str, Any] | None) -> tuple[str, list[Any]]:
    """Validate filters and build a parameterized WHERE clause."""
    if not filters:
        return "", []
    if not isinstance(filters, dict):
        raise ValidationError("filter must be a JSON object")
    allowed = [column["name"] for column in meta["readable_columns"]]
    allowed.extend(name for name in meta["key_columns"] if name not in allowed)
    clauses: list[str] = []
    params: list[Any] = []
    for column_name, condition in filters.items():
        canonical_column = (
            next((name for name in allowed if name == column_name), None) if isinstance(column_name, str) else None
        )
        if canonical_column is None:
            raise ValidationError(f"unknown filter column: {str(column_name)[:MAX_MESSAGE_TEXT]}")
        _reject_sensitive_column(meta, canonical_column)
        quoted = _quote_ident(canonical_column)
        if isinstance(condition, (dict, list)):
            if not isinstance(condition, dict) or len(condition) != 1:
                raise ValidationError("filter condition must be a scalar or one operator object")
            operator, operand = next(iter(condition.items()))
            operator = str(operator or "").lower()
            if operator not in _FILTER_OPERATORS:
                raise ValidationError(f"unknown filter operator: {operator[:MAX_MESSAGE_TEXT]}")
            if operator == "isnull":
                if not isinstance(operand, bool):
                    raise ValidationError("isnull operator requires a boolean")
                clauses.append(f"{quoted} IS {'NULL' if operand else 'NOT NULL'}")
            elif operator == "like":
                if not isinstance(operand, str):
                    raise ValidationError("like operator requires a string")
                clauses.append(f"{quoted} LIKE ? ESCAPE '\\'")
                params.append(f"%{_escape_like(operand)}%")
            elif operator == "in":
                if not isinstance(operand, list) or not operand or len(operand) > MAX_FILTER_VALUES:
                    raise ValidationError(f"in operator requires 1-{MAX_FILTER_VALUES} values")
                if any(isinstance(item, (dict, list)) for item in operand):
                    raise ValidationError("in operator values must be scalars")
                placeholders = ", ".join("?" for _ in operand)
                clauses.append(f"{quoted} IN ({placeholders})")
                params.extend(_encode_filter_scalar(item) for item in operand)
            else:
                clauses.append(f"{quoted} {_COMPARISON_SQL[operator]} ?")
                params.append(_encode_filter_scalar(operand))
        else:
            clauses.append(f"{quoted} = ?")
            params.append(_encode_filter_scalar(condition))
    if not clauses:
        return "", []
    return " WHERE " + " AND ".join(clauses), params


def _encode_filter_scalar(value: Any) -> Any:
    """Validate and normalize one scalar filter operand."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return int(value) if isinstance(value, bool) else value
    raise ValidationError("filter values must be scalars")


def _build_order(meta: dict[str, Any], order_by: str | None, order_dir: str | None) -> str:
    """Validate ORDER BY columns/direction from the table allowlist."""
    direction = str(order_dir or "asc").strip().lower()
    if direction not in {"asc", "desc"}:
        raise ValidationError("order must be asc or desc")
    direction_sql = "ASC" if direction == "asc" else "DESC"
    allowed = [
        column["name"] for column in meta["readable_columns"] if not column["sensitive"]
    ]
    if meta["key_kind"] == "rowid" and meta["key_columns"][0] not in allowed:
        allowed.append(meta["key_columns"][0])
    if order_by is None or order_by == "":
        order_columns = list(meta["key_columns"])
    else:
        canonical_order = (
            next((name for name in allowed if name == order_by), None) if isinstance(order_by, str) else None
        )
        if canonical_order is None:
            raise ValidationError(f"unknown order_by column: {str(order_by)[:MAX_MESSAGE_TEXT]}")
        _reject_sensitive_column(meta, canonical_order)
        order_columns = [canonical_order]
    for key_column in meta["key_columns"]:
        if key_column not in order_columns:
            order_columns.append(key_column)
    if not order_columns:
        raise ValidationError("table has no orderable key")
    return " ORDER BY " + ", ".join(f"{_quote_ident(column)} {direction_sql}" for column in order_columns)


def _validate_write_data(
    meta: dict[str, Any],
    data: Any,
    *,
    partial: bool,
) -> tuple[list[str], list[Any]]:
    """Validate column names and JSON scalar values for insert/update."""
    if not isinstance(data, dict) or not data:
        raise ValidationError("body must be a non-empty JSON object")
    writable = [column["name"] for column in meta["writable_columns"]]
    key_columns = set(meta["key_columns"])
    columns: list[str] = []
    values: list[Any] = []
    for raw_name, raw_value in data.items():
        canonical_name = (
            next((name for name in writable if name == raw_name), None) if isinstance(raw_name, str) else None
        )
        if canonical_name is None:
            raise ValidationError(f"unknown or read-only column: {str(raw_name)[:MAX_MESSAGE_TEXT]}")
        if partial and canonical_name in key_columns:
            raise ValidationError("primary key columns cannot be updated")
        value = _decode_write_value(canonical_name, raw_value)
        columns.append(canonical_name)
        values.append(value)
    return columns, values


def _decode_write_value(column_name: str, raw_value: Any) -> Any:
    """Validate one JSON scalar or base64 blob wrapper for a write."""
    if isinstance(raw_value, dict) and set(raw_value) == {"__blob__"} and isinstance(raw_value["__blob__"], str):
        try:
            decoded = base64.b64decode(raw_value["__blob__"], validate=True)
        except (ValueError, TypeError) as exc:
            raise ValidationError(f"column {column_name[:MAX_MESSAGE_TEXT]} has invalid blob encoding") from exc
        if len(decoded) > MAX_TEXT_BYTES:
            raise ValidationError(f"column {column_name[:MAX_MESSAGE_TEXT]} exceeds value size limit")
        return decoded
    if isinstance(raw_value, (dict, list)):
        raise ValidationError(f"column {column_name[:MAX_MESSAGE_TEXT]} requires a scalar value")
    if isinstance(raw_value, bool):
        return int(raw_value)
    if raw_value is None or isinstance(raw_value, (int, float, str)):
        if isinstance(raw_value, str) and len(raw_value.encode("utf-8")) > MAX_TEXT_BYTES:
            raise ValidationError(f"column {column_name[:MAX_MESSAGE_TEXT]} exceeds value size limit")
        return raw_value
    raise ValidationError(f"column {column_name[:MAX_MESSAGE_TEXT]} requires a scalar value")


def list_rows(
    db_name: str,
    table: str,
    *,
    sessions_root: str | Path | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
    offset: int = 0,
    order_by: str | None = None,
    order_dir: str | None = "asc",
    filters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """List rows from an allowlisted table with pagination and filters.

    Args:
        db_name: Registry database name.
        table: Table name present in the live schema.
        sessions_root: Optional root overriding relative paths.
        limit: Page size (1-200).
        offset: Non-negative row offset.
        order_by: Optional allowlisted column name.
        order_dir: ``asc`` or ``desc``.
        filters: Optional safe filter mapping.

    Returns:
        Rows plus pagination and schema metadata.

    Raises:
        DatabaseNotFound: When the database is unavailable.
        TableNotFound: When the table is not in the allowlist.
        ValidationError: When pagination, ordering or filters are invalid.
    """
    limit = _normalize_limit(limit)
    offset = _normalize_offset(offset)
    spec = _spec(db_name, sessions_root)
    with _connection(spec, sessions_root, readonly=True) as connection:
        meta = _table_meta(connection, table)
        where_sql, params = _build_filters(meta, filters)
        order_sql = _build_order(meta, order_by, order_dir)
        base = f"FROM {_quote_ident(meta['name'])}{where_sql}"
        total = int(connection.execute(f"SELECT COUNT(*) {base}", params).fetchone()[0])
        sql = f"SELECT {_select_expressions(meta)} {base}{order_sql} LIMIT ? OFFSET ?"
        rows = [_row_dict(row, meta) for row in connection.execute(sql, [*params, limit, offset]).fetchall()]
    return {
        "database": spec.name,
        "table": meta["name"],
        "columns": [column["name"] for column in meta["readable_columns"]],
        "key_kind": meta["key_kind"],
        "key_columns": list(meta["key_columns"]),
        "rows": rows,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


def get_row(db_name: str, table: str, key: Any, *, sessions_root: str | Path | None = None) -> dict[str, Any]:
    """Fetch one row by primary key or rowid.

    Args:
        db_name: Registry database name.
        table: Table name present in the live schema.
        key: Scalar key or JSON array for composite keys.
        sessions_root: Optional root overriding relative paths.

    Returns:
        Database, table, normalized key and row.

    Raises:
        DatabaseNotFound: When the database is unavailable.
        TableNotFound: When the table is not in the allowlist.
        RowNotFound: When the key matches no row.
        ValidationError: When the key fails validation.
    """
    spec = _spec(db_name, sessions_root)
    with _connection(spec, sessions_root, readonly=True) as connection:
        meta = _table_meta(connection, table)
        key_values = _normalize_key(meta, key)
        row = _fetch_row(connection, meta, key_values)
        if row is None:
            raise RowNotFound("row not found")
    return {
        "database": spec.name,
        "table": meta["name"],
        "key": key_values,
        "row": row,
    }


def create_row(
    db_name: str,
    table: str,
    data: Any,
    *,
    sessions_root: str | Path | None = None,
) -> dict[str, Any]:
    """Insert one row using allowlisted columns and bound values.

    Args:
        db_name: Registry database name.
        table: Table name present in the live schema.
        data: JSON object of column values.
        sessions_root: Optional root overriding relative paths.

    Returns:
        Database, table, key and inserted row when resolvable.

    Raises:
        DatabaseNotFound: When the database is unavailable.
        TableNotFound: When the table is not in the allowlist.
        ValidationError: When the payload or columns are invalid.
        ConflictError: When SQLite rejects a constraint.
    """
    spec = _spec(db_name, sessions_root)
    with _connection(spec, sessions_root, readonly=False) as connection:
        meta = _table_meta(connection, table)
        columns, values = _validate_write_data(meta, data, partial=False)
        placeholders = ", ".join("?" for _ in columns)
        sql = f"INSERT INTO {_quote_ident(meta['name'])} ({', '.join(_quote_ident(c) for c in columns)}) VALUES ({placeholders})"
        try:
            cursor = connection.execute(sql, values)
            connection.commit()
        except sqlite3.IntegrityError as exc:
            connection.rollback()
            raise ConflictError("constraint violation") from exc
        key_values = _inserted_key(meta, data, cursor.lastrowid)
        row = _fetch_row(connection, meta, key_values) if key_values is not None else None
    return {
        "database": spec.name,
        "table": meta["name"],
        "key": key_values,
        "row": row,
    }


def _inserted_key(meta: dict[str, Any], data: dict[str, Any], lastrowid: int | None) -> list[Any] | None:
    """Resolve the key of a freshly inserted row."""
    if meta["key_kind"] == "rowid":
        return [int(lastrowid)] if lastrowid is not None else None
    values: list[Any] = []
    for name in meta["key_columns"]:
        if name in data and data[name] is not None:
            values.append(_coerce_scalar(data[name], _key_column_meta(meta, name)))
        elif len(meta["key_columns"]) == 1 and lastrowid is not None:
            values.append(int(lastrowid))
        else:
            return None
    return values


def update_row(
    db_name: str,
    table: str,
    key: Any,
    data: Any,
    *,
    sessions_root: str | Path | None = None,
) -> dict[str, Any]:
    """Update one keyed row without touching primary key columns.

    Args:
        db_name: Registry database name.
        table: Table name present in the live schema.
        key: Scalar key or JSON array for composite keys.
        data: JSON object of columns to update.
        sessions_root: Optional root overriding relative paths.

    Returns:
        Database, table, key and updated row.

    Raises:
        DatabaseNotFound: When the database is unavailable.
        TableNotFound: When the table is not in the allowlist.
        RowNotFound: When the key matches no row.
        ValidationError: When the key or payload is invalid.
        ConflictError: When SQLite rejects a constraint.
    """
    spec = _spec(db_name, sessions_root)
    with _connection(spec, sessions_root, readonly=False) as connection:
        meta = _table_meta(connection, table)
        key_values = _normalize_key(meta, key)
        connection.execute("BEGIN IMMEDIATE")
        try:
            if _fetch_row(connection, meta, key_values) is None:
                connection.rollback()
                raise RowNotFound("row not found")
            columns, values = _validate_write_data(meta, data, partial=True)
            assignments = ", ".join(f"{_quote_ident(column)} = ?" for column in columns)
            sql = f"UPDATE {_quote_ident(meta['name'])} SET {assignments} WHERE {_key_where(meta)}"
            connection.execute(sql, [*values, *key_values])
            connection.commit()
        except sqlite3.IntegrityError as exc:
            connection.rollback()
            raise ConflictError("constraint violation") from exc
        except sqlite3.Error:
            connection.rollback()
            raise
        except Exception:
            connection.rollback()
            raise
        row = _fetch_row(connection, meta, key_values)
    return {
        "database": spec.name,
        "table": meta["name"],
        "key": key_values,
        "row": row,
    }


def delete_row(
    db_name: str,
    table: str,
    key: Any,
    *,
    sessions_root: str | Path | None = None,
) -> dict[str, Any]:
    """Delete one keyed row.

    Args:
        db_name: Registry database name.
        table: Table name present in the live schema.
        key: Scalar key or JSON array for composite keys.
        sessions_root: Optional root overriding relative paths.

    Returns:
        Database, table, normalized key and deletion flag.

    Raises:
        DatabaseNotFound: When the database is unavailable.
        TableNotFound: When the table is not in the allowlist.
        RowNotFound: When the key matches no row.
        ValidationError: When the key is invalid.
        ConflictError: When SQLite rejects a constraint.
    """
    spec = _spec(db_name, sessions_root)
    with _connection(spec, sessions_root, readonly=False) as connection:
        meta = _table_meta(connection, table)
        key_values = _normalize_key(meta, key)
        connection.execute("BEGIN IMMEDIATE")
        try:
            if _fetch_row(connection, meta, key_values) is None:
                connection.rollback()
                raise RowNotFound("row not found")
            sql = f"DELETE FROM {_quote_ident(meta['name'])} WHERE {_key_where(meta)}"
            connection.execute(sql, key_values)
            connection.commit()
        except sqlite3.IntegrityError as exc:
            connection.rollback()
            raise ConflictError("constraint violation") from exc
        except sqlite3.Error:
            connection.rollback()
            raise
        except Exception:
            connection.rollback()
            raise
    return {
        "database": spec.name,
        "table": meta["name"],
        "key": key_values,
        "deleted": True,
    }


class ScaffoldModel:
    """Model facade for the generic SQLite CRUD scaffold.

    Args:
        sessions_root: Optional root overriding relative database paths.
    """

    def __init__(self, sessions_root: str | Path | None = None) -> None:
        self.sessions_root = sessions_root

    def databases(self) -> list[dict[str, Any]]:
        """Return registry database summaries."""
        return list_databases(self.sessions_root)

    def introspect(self, db_name: str) -> dict[str, Any]:
        """Return a database schema description."""
        return introspect_database(db_name, self.sessions_root)

    def table_schema(self, db_name: str, table: str) -> dict[str, Any]:
        """Return one table schema description."""
        return table_schema(db_name, table, self.sessions_root)

    def rows(
        self,
        db_name: str,
        table: str,
        *,
        limit: int = DEFAULT_PAGE_LIMIT,
        offset: int = 0,
        order_by: str | None = None,
        order_dir: str | None = "asc",
        filters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """List one table's rows with pagination and filters."""
        return list_rows(
            db_name,
            table,
            sessions_root=self.sessions_root,
            limit=limit,
            offset=offset,
            order_by=order_by,
            order_dir=order_dir,
            filters=filters,
        )

    def get(self, db_name: str, table: str, key: Any) -> dict[str, Any]:
        """Fetch one keyed row."""
        return get_row(db_name, table, key, sessions_root=self.sessions_root)

    def create(self, db_name: str, table: str, data: dict[str, Any]) -> dict[str, Any]:
        """Create one row."""
        return create_row(db_name, table, data, sessions_root=self.sessions_root)

    def update(self, db_name: str, table: str, key: Any, data: dict[str, Any]) -> dict[str, Any]:
        """Update one keyed row."""
        return update_row(db_name, table, key, data, sessions_root=self.sessions_root)

    def delete(self, db_name: str, table: str, key: Any) -> dict[str, Any]:
        """Delete one keyed row."""
        return delete_row(db_name, table, key, sessions_root=self.sessions_root)


__all__ = [
    "ConflictError",
    "DATABASE_SPECS",
    "DEFAULT_PAGE_LIMIT",
    "DatabaseNotFound",
    "DatabaseSpec",
    "MAX_PAGE_LIMIT",
    "REDACTED",
    "RowNotFound",
    "ScaffoldError",
    "ScaffoldModel",
    "StorageError",
    "TableNotFound",
    "ValidationError",
    "create_row",
    "database_specs",
    "default_sessions_root",
    "delete_row",
    "get_row",
    "introspect_database",
    "list_databases",
    "list_rows",
    "table_schema",
    "update_row",
]
