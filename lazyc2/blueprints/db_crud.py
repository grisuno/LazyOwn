"""Scaffolded CRUD surfaces for every framework SQLite database.

This blueprint is the controller layer of the generic scaffold. It exposes
server-rendered HTML views under ``/db`` (database index, table rows, row
detail, create/edit forms and delete forms) plus the JSON CRUD API under
``/api/db``. All data access goes through the :class:`ScaffoldModel` model
facade in :mod:`modules.db_scaffold`.

Reads require the ``read`` RBAC permission, mutations require
``manage_database`` and the shared CSRF guard, every request is bound to
an operator session, and table/column identifiers come exclusively from
the live schema allowlist.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from flask import Blueprint, current_app, flash, jsonify, redirect, render_template, request, url_for

from lazyc2.blueprints.loop_security import perm
from lazyc2.blueprints.session_auth import require_operator_session
from lazyc2.security.csrf_flow import csrf_guard
from modules import db_scaffold
from modules.db_scaffold import (
    ConflictError,
    DatabaseNotFound,
    RowNotFound,
    ScaffoldError,
    ScaffoldModel,
    StorageError,
    TableNotFound,
    ValidationError,
)

db_crud_bp = Blueprint("db_crud", __name__)
require_operator_session(db_crud_bp)

_log = logging.getLogger("lazyc2.db_crud")
_AUDIT_KEY_LIMIT = 120
_TEXTAREA_HINTS = (
    "description",
    "summary",
    "notes",
    "note",
    "data",
    "content",
    "command",
    "body",
    "output",
    "detail",
    "reason",
    "message",
    "payload",
    "text",
    "vector",
)


def _sessions_root() -> str | None:
    """Return the optional sessions root configured for tests or tenants."""
    raw = current_app.config.get("DB_CRUD_SESSIONS_ROOT")
    return str(raw) if raw else None


def _model() -> ScaffoldModel:
    """Return a model facade bound to the configured sessions root."""
    return ScaffoldModel(_sessions_root())


def _principal() -> str:
    """Return the authenticated operator identity for audit records."""
    try:
        from flask_login import current_user

        if getattr(current_user, "is_authenticated", False):
            return str(getattr(current_user, "username", "") or "operator")
    except Exception as exc:
        _log.debug("db crud principal lookup failed: %s", exc)
    try:
        from flask import session

        value = session.get("user") or session.get("username")
        if value:
            return str(value)
    except Exception as exc:
        _log.debug("db crud session lookup failed: %s", exc)
    return "operator"


def _audit(action: str, db_name: str, table: str, key: Any = None, *, phase: str = "result") -> None:
    """Record one mutation phase in the hash-chained audit and RBAC trails.

    Args:
        action: Mutation verb (create, update, delete).
        db_name: Logical database name.
        table: Table name.
        key: Affected row key (result phase only; None on intent).
        phase: ``intent`` before the write or ``result`` after it.

    Raises:
        RuntimeError: The hash-chained audit could not persist the event.
    """
    from modules.loop_audit import LoopAudit

    actor = _principal()
    detail = f"phase={phase} database={db_name} table={table}"
    if key is not None:
        detail += f" key={str(key)[:_AUDIT_KEY_LIMIT]}"
    event = LoopAudit("db_crud").record(
        "db_crud",
        actor=actor[:80],
        action=f"db_crud.{action}",
        phase=phase,
        database=db_name,
        table=table,
        key="" if key is None else str(key)[:_AUDIT_KEY_LIMIT],
        detail=detail[:300],
    )
    if event is None:
        raise RuntimeError("audit unavailable")
    try:
        from modules.loop.rbac import record_audit

        record_audit(actor, f"db_crud.{action}", f"{db_name}.{table}", detail[:300])
    except Exception as exc:
        _log.debug("db crud rbac audit failed: %s", exc)


def _status_for(exc: Exception) -> int:
    """Map scaffold exceptions to HTTP status codes."""
    if isinstance(exc, (DatabaseNotFound, TableNotFound, RowNotFound)):
        return 404
    if isinstance(exc, ConflictError):
        return 409
    if isinstance(exc, ValidationError):
        return 400
    if isinstance(exc, PermissionError):
        return 403
    if isinstance(exc, StorageError):
        return 503
    return 500


_SAFE_ERROR_MESSAGES: tuple[tuple[type[BaseException], str], ...] = (
    (DatabaseNotFound, "database not found"),
    (TableNotFound, "table not found"),
    (RowNotFound, "row not found"),
    (ValidationError, "invalid request"),
    (ConflictError, "constraint violation"),
    (StorageError, "database unavailable"),
    (PermissionError, "permission denied"),
)


_STATIC_VALIDATION_MESSAGES: tuple[tuple[str, str], ...] = (
    ("body must be a non-empty JSON object", "body must be a non-empty JSON object"),
    ("filter must be a JSON object", "filter must be a JSON object"),
    ("limit must be an integer", "limit must be an integer"),
    ("offset must be a non-negative integer", "offset must be a non-negative integer"),
    ("order must be asc or desc", "order must be asc or desc"),
    ("primary key columns cannot be updated", "primary key columns cannot be updated"),
    ("table has no usable key", "table has no usable key"),
    ("table has no orderable key", "table has no orderable key"),
)


def _message_for(exc: Exception) -> str:
    """Return a fixed safe error message for an exception class."""
    for error_type, message in _SAFE_ERROR_MESSAGES:
        if isinstance(exc, error_type):
            if isinstance(exc, ValidationError):
                raw_message = str(exc)
                for expected, public in _STATIC_VALIDATION_MESSAGES:
                    if raw_message == expected:
                        return public
                return message
            return message
    return "internal server error"


def _fail(exc: Exception):
    """Map scaffold/validation failures to JSON responses without SQL details."""
    if not isinstance(exc, (ScaffoldError, PermissionError)):
        _log.exception("db crud unexpected failure")
    elif isinstance(exc, StorageError):
        _log.warning("db crud storage failure: %s", exc)
    message = _message_for(exc)
    return jsonify({"error": message}), _status_for(exc)


def _error_page(exc: Exception):
    """Render the HTML error view for a scaffold failure."""
    if not isinstance(exc, (ScaffoldError, PermissionError)):
        _log.exception("db crud unexpected failure")
    elif isinstance(exc, StorageError):
        _log.warning("db crud storage failure: %s", exc)
    status = _status_for(exc)
    message = _message_for(exc)
    titles = {400: "Invalid request", 403: "Forbidden", 404: "Not found", 409: "Conflict", 503: "Unavailable"}
    return (
        render_template(
            "db_crud_error.html",
            title=titles.get(status, "Internal error"),
            message=message,
            status=status,
        ),
        status,
    )


def _body() -> dict[str, Any]:
    """Parse and validate the JSON change set."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValidationError("request body must be a JSON object")
    return data


def _int_arg(name: str, default: int) -> int:
    """Parse one integer query argument."""
    raw = request.args.get(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{name} must be an integer") from exc


def _filters() -> dict[str, Any] | None:
    """Parse the optional JSON filter query argument."""
    raw = request.args.get("filter")
    if raw is None or raw == "":
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValidationError("filter must be valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ValidationError("filter must be a JSON object")
    return parsed


def _db_label(db_name: str) -> str:
    """Return the human-readable label for one registry database."""
    spec = db_scaffold.database_specs().get(db_name)
    return spec.label if spec else db_name


def _can_write() -> bool:
    """Return whether the current principal may mutate databases."""
    try:
        from lazyc2.blueprints.loop_security import _identity
        from modules.loop import rbac

        _, role = _identity()
        return rbac.role_allows(role, "manage_database")
    except Exception:
        return False


def _display_columns(schema: dict[str, Any]) -> list[dict[str, Any]]:
    """Return selectable columns, including the pseudo rowid key when used."""
    columns = [dict(column) for column in schema["columns"]]
    if schema["key_kind"] == "rowid":
        alias = schema["key_columns"][0]
        if alias.lower() not in {str(column["name"]).lower() for column in columns}:
            columns.insert(
                0,
                {
                    "name": alias,
                    "type": "INTEGER",
                    "notnull": True,
                    "default": None,
                    "primary_key": 0,
                    "generated": False,
                    "writable": False,
                    "sensitive": False,
                },
            )
    return columns


def _key_path(schema: dict[str, Any], values: Any) -> str:
    """Serialize key values for a path-converter URL."""
    if isinstance(values, str):
        return values
    if not isinstance(values, list):
        values = [values]
    if len(schema["key_columns"]) == 1:
        value = values[0]
        return "" if value is None else str(value)
    return json.dumps(values, separators=(",", ":"))


def _row_key(schema: dict[str, Any], row: dict[str, Any]) -> str:
    """Extract the row's URL key from its column values."""
    values = [row.get(name) for name in schema["key_columns"]]
    if len(values) == 1:
        value = values[0]
        return "" if value is None else str(value)
    return json.dumps(values, separators=(",", ":"))


def _rows_with_keys(schema: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach a precomputed URL key to each row for template links."""
    prepared: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["_scaffold_key"] = _row_key(schema, item)
        prepared.append(item)
    return prepared


def _is_blob_column(column: dict[str, Any]) -> bool:
    """Return whether a column has BLOB affinity."""
    declared = str(column.get("type", "") or "").upper()
    return "BLOB" in declared or "BINARY" in declared


def _is_numeric_column(column: dict[str, Any]) -> bool:
    """Return whether a column has numeric affinity."""
    declared = str(column.get("type", "") or "").upper()
    return any(token in declared for token in ("INT", "REAL", "FLOA", "DOUB", "NUM", "DEC"))


def _is_long_text_column(column: dict[str, Any]) -> bool:
    """Return whether a column should render as a textarea."""
    name = str(column.get("name", "") or "").lower()
    return any(hint in name for hint in _TEXTAREA_HINTS) and not _is_blob_column(column)


def _row_form_values(schema: dict[str, Any], row: dict[str, Any]) -> dict[str, str]:
    """Project a row into safe form defaults with secrets left blank."""
    values: dict[str, str] = {}
    for column in schema["columns"]:
        name = column["name"]
        value = row.get(name)
        if column["sensitive"]:
            values[name] = ""
        elif isinstance(value, dict) and "__blob__" in value:
            values[name] = str(value.get("__blob__", ""))
        elif value is None:
            values[name] = ""
        else:
            values[name] = str(value)
    return values


def _submitted_values(schema: dict[str, Any], form: Any) -> dict[str, str]:
    """Collect submitted form values for re-rendering after an error."""
    values: dict[str, str] = {}
    for column in schema["columns"]:
        name = column["name"]
        if name in form:
            values[name] = "" if column["sensitive"] else str(form.get(name, ""))
    return values


def _payload_from_form(schema: dict[str, Any], form: Any, *, partial: bool) -> dict[str, Any]:
    """Build a scaffold write payload from an HTML form submission."""
    key_columns = set(schema["key_columns"])
    payload: dict[str, Any] = {}
    for column in schema["columns"]:
        name = column["name"]
        if not column["writable"]:
            continue
        if partial and name in key_columns:
            continue
        if name not in form:
            continue
        raw = str(form.get(name, "") or "")
        if column["sensitive"] and raw == "":
            continue
        if _is_blob_column(column):
            if raw.strip() == "":
                continue
            payload[name] = {"__blob__": raw.strip()}
            continue
        if raw == "":
            if (
                partial
                and not column.get("notnull", True)
                and column.get("default") is None
            ):
                payload[name] = None
            continue
        payload[name] = raw
    return payload


def _form_context(
    db_name: str,
    table_name: str,
    schema: dict[str, Any],
    *,
    mode: str,
    values: dict[str, str],
    key_value: str = "",
    error: str = "",
) -> dict[str, Any]:
    """Build the template context for create/edit forms."""
    columns = [column for column in schema["columns"] if column["writable"] and not column["generated"]]
    if mode == "edit":
        key_columns = set(schema["key_columns"])
        columns = [column for column in columns if column["name"] not in key_columns]
    return {
        "db_name": db_name,
        "db_label": _db_label(db_name),
        "table_name": table_name,
        "schema": schema,
        "mode": mode,
        "columns": columns,
        "values": values,
        "key_value": key_value,
        "error": error,
        "is_blob": _is_blob_column,
        "is_long_text": _is_long_text_column,
    }


# --------------------------------------------------------------------------
# HTML views and form controllers
# --------------------------------------------------------------------------


@db_crud_bp.route("/db", methods=["GET"])
@perm("read")
def database_index():
    """Render the CRUD index listing every registered database."""
    try:
        databases = _model().databases()
    except Exception as exc:
        return _error_page(exc)
    return render_template("db_crud_index.html", databases=databases)


@db_crud_bp.route("/db/<db_name>", methods=["GET"])
@perm("read")
def database_tables(db_name: str):
    """Render the table catalogue for one database."""
    try:
        info = _model().introspect(db_name)
    except Exception as exc:
        return _error_page(exc)
    return render_template("db_crud_database.html", database=info)


@db_crud_bp.route("/db/<db_name>/<table_name>", methods=["GET"])
@perm("read")
def table_rows(db_name: str, table_name: str):
    """Render one table's rows with pagination and CRUD actions."""
    model = _model()
    try:
        schema = model.table_schema(db_name, table_name)
        limit = _int_arg("limit", db_scaffold.DEFAULT_PAGE_LIMIT)
        offset = _int_arg("offset", 0)
        result = model.rows(db_name, table_name, limit=limit, offset=offset)
    except Exception as exc:
        return _error_page(exc)
    rows = _rows_with_keys(schema, result["rows"])
    next_offset = result["offset"] + result["limit"] if result["offset"] + result["limit"] < result["total"] else None
    prev_offset = max(0, result["offset"] - result["limit"]) if result["offset"] > 0 else None
    return render_template(
        "db_crud_table.html",
        db_name=db_name,
        db_label=_db_label(db_name),
        table_name=table_name,
        schema=schema,
        columns=_display_columns(schema),
        rows=rows,
        total=result["total"],
        limit=result["limit"],
        offset=result["offset"],
        prev_offset=prev_offset,
        next_offset=next_offset,
        can_write=_can_write(),
    )


@db_crud_bp.route("/db/<db_name>/<table_name>/new", methods=["GET"])
@perm("manage_database")
def row_create_form(db_name: str, table_name: str):
    """Render the create form for one table."""
    try:
        schema = _model().table_schema(db_name, table_name)
    except Exception as exc:
        return _error_page(exc)
    context = _form_context(db_name, table_name, schema, mode="create", values={})
    return render_template("db_crud_form.html", **context)


@db_crud_bp.route("/db/<db_name>/<table_name>/new", methods=["POST"])
@csrf_guard
@perm("manage_database")
def row_create(db_name: str, table_name: str):
    """Handle the create form submission and redirect to the new row."""
    model = _model()
    try:
        schema = model.table_schema(db_name, table_name)
    except Exception as exc:
        return _error_page(exc)
    try:
        payload = _payload_from_form(schema, request.form, partial=False)
        _audit("create", db_name, table_name, None, phase="intent")
        result = model.create(db_name, table_name, payload)
        _audit("create", db_name, table_name, result.get("key"), phase="result")
    except Exception as exc:
        status = _status_for(exc)
        if status in (400, 409) and isinstance(exc, (ValidationError, ConflictError)):
            values = _submitted_values(schema, request.form)
            context = _form_context(
                db_name,
                table_name,
                schema,
                mode="create",
                values=values,
                error=_message_for(exc),
            )
            return render_template("db_crud_form.html", **context), status
        return _error_page(exc)
    flash("Row created.", "success")
    if result.get("key") is not None:
        key_value = _key_path(schema, result["key"])
        return redirect(url_for("db_crud.row_detail", db_name=db_name, table_name=table_name, key=key_value), code=303)
    return redirect(url_for("db_crud.table_rows", db_name=db_name, table_name=table_name), code=303)


@db_crud_bp.route("/db/<db_name>/<table_name>/<path:key>", methods=["GET"])
@perm("read")
def row_detail(db_name: str, table_name: str, key: str):
    """Render one row's detail view."""
    model = _model()
    try:
        schema = model.table_schema(db_name, table_name)
        result = model.get(db_name, table_name, key)
    except Exception as exc:
        return _error_page(exc)
    row = dict(result["row"] or {})
    row["_scaffold_key"] = _key_path(schema, result["key"])
    return render_template(
        "db_crud_row.html",
        db_name=db_name,
        db_label=_db_label(db_name),
        table_name=table_name,
        schema=schema,
        columns=_display_columns(schema),
        row=row,
        key_value=row["_scaffold_key"],
        can_write=_can_write(),
    )


@db_crud_bp.route("/db/<db_name>/<table_name>/<path:key>/edit", methods=["GET"])
@perm("manage_database")
def row_edit_form(db_name: str, table_name: str, key: str):
    """Render the edit form for one row."""
    model = _model()
    try:
        schema = model.table_schema(db_name, table_name)
        result = model.get(db_name, table_name, key)
    except Exception as exc:
        return _error_page(exc)
    values = _row_form_values(schema, result["row"] or {})
    key_value = _key_path(schema, result["key"])
    context = _form_context(
        db_name,
        table_name,
        schema,
        mode="edit",
        values=values,
        key_value=key_value,
    )
    return render_template("db_crud_form.html", **context)


@db_crud_bp.route("/db/<db_name>/<table_name>/<path:key>/edit", methods=["POST"])
@csrf_guard
@perm("manage_database")
def row_update(db_name: str, table_name: str, key: str):
    """Handle the edit form submission and redirect to the row detail."""
    model = _model()
    try:
        schema = model.table_schema(db_name, table_name)
        result = model.get(db_name, table_name, key)
    except Exception as exc:
        return _error_page(exc)
    key_value = _key_path(schema, result["key"])
    try:
        payload = _payload_from_form(schema, request.form, partial=True)
        _audit("update", db_name, table_name, key_value, phase="intent")
        updated = model.update(db_name, table_name, key_value, payload)
        _audit("update", db_name, table_name, updated.get("key"), phase="result")
    except Exception as exc:
        status = _status_for(exc)
        if status in (400, 409) and isinstance(exc, (ValidationError, ConflictError)):
            values = _row_form_values(schema, result["row"] or {})
            values.update(_submitted_values(schema, request.form))
            context = _form_context(
                db_name,
                table_name,
                schema,
                mode="edit",
                values=values,
                key_value=key_value,
                error=_message_for(exc),
            )
            return render_template("db_crud_form.html", **context), status
        return _error_page(exc)
    flash("Row updated.", "success")
    return redirect(
        url_for(
            "db_crud.row_detail",
            db_name=db_name,
            table_name=table_name,
            key=_key_path(schema, updated["key"]),
        ),
        code=303,
    )


@db_crud_bp.route("/db/<db_name>/<table_name>/<path:key>/delete", methods=["POST"])
@csrf_guard
@perm("manage_database")
def row_delete(db_name: str, table_name: str, key: str):
    """Handle the delete form submission and redirect to the table list."""
    model = _model()
    try:
        _audit("delete", db_name, table_name, key, phase="intent")
        result = model.delete(db_name, table_name, key)
        _audit("delete", db_name, table_name, result.get("key", key), phase="result")
    except Exception as exc:
        return _error_page(exc)
    flash("Row deleted.", "success")
    return redirect(url_for("db_crud.table_rows", db_name=db_name, table_name=table_name), code=303)


# --------------------------------------------------------------------------
# JSON API
# --------------------------------------------------------------------------


@db_crud_bp.route("/api/db", methods=["GET"])
@perm("read")
def list_databases():
    """List every known framework database and its availability."""
    try:
        return jsonify({"databases": _model().databases()}), 200
    except Exception as exc:
        return _fail(exc)


@db_crud_bp.route("/api/db/<db_name>", methods=["GET"])
@perm("read")
def inspect_database(db_name: str):
    """Describe the tables, columns and keys of one database."""
    try:
        return jsonify(_model().introspect(db_name)), 200
    except Exception as exc:
        return _fail(exc)


@db_crud_bp.route("/api/db/<db_name>/<table>", methods=["GET"])
@perm("read")
def list_rows(db_name: str, table: str):
    """List table rows with bounded pagination, ordering and safe filters.

    Query args: ``limit`` (1-200), ``offset``, ``order_by``, ``order``
    (``asc``/``desc``) and ``filter`` (JSON object of column conditions).
    """
    try:
        result = _model().rows(
            db_name,
            table,
            limit=_int_arg("limit", db_scaffold.DEFAULT_PAGE_LIMIT),
            offset=_int_arg("offset", 0),
            order_by=request.args.get("order_by"),
            order_dir=request.args.get("order", "asc"),
            filters=_filters(),
        )
        return jsonify(result), 200
    except Exception as exc:
        return _fail(exc)


@db_crud_bp.route("/api/db/<db_name>/<table>", methods=["POST"])
@csrf_guard
@perm("manage_database")
def create_row(db_name: str, table: str):
    """Insert one row from a JSON object of validated columns."""
    try:
        _audit("create", db_name, table, None, phase="intent")
        result = _model().create(db_name, table, _body())
        _audit("create", db_name, table, result.get("key"), phase="result")
        return jsonify(result), 201
    except Exception as exc:
        return _fail(exc)


@db_crud_bp.route("/api/db/<db_name>/<table>/<path:key>", methods=["GET"])
@perm("read")
def get_row(db_name: str, table: str, key: str):
    """Fetch one row by scalar primary key/rowid or composite JSON key."""
    try:
        return jsonify(_model().get(db_name, table, key)), 200
    except Exception as exc:
        return _fail(exc)


@db_crud_bp.route("/api/db/<db_name>/<table>/<path:key>", methods=["PUT", "PATCH"])
@csrf_guard
@perm("manage_database")
def update_row(db_name: str, table: str, key: str):
    """Update one keyed row from a JSON object of writable columns."""
    try:
        _audit("update", db_name, table, key, phase="intent")
        result = _model().update(db_name, table, key, _body())
        _audit("update", db_name, table, result.get("key"), phase="result")
        return jsonify(result), 200
    except Exception as exc:
        return _fail(exc)


@db_crud_bp.route("/api/db/<db_name>/<table>/<path:key>", methods=["DELETE"])
@csrf_guard
@perm("manage_database")
def delete_row(db_name: str, table: str, key: str):
    """Delete one keyed row."""
    try:
        _audit("delete", db_name, table, key, phase="intent")
        result = _model().delete(db_name, table, key)
        _audit("delete", db_name, table, result.get("key", key), phase="result")
        return jsonify(result), 200
    except Exception as exc:
        return _fail(exc)


__all__ = ["db_crud_bp"]
