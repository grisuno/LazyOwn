"""Security and CRUD tests for the generic SQLite scaffold and Flask surface."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from flask import Blueprint, Flask

from lazyc2.blueprints.db_crud import db_crud_bp
from modules import db_scaffold
from modules.db_scaffold import (
    MAX_PAGE_LIMIT,
    REDACTED,
    ConflictError,
    DatabaseNotFound,
    RowNotFound,
    TableNotFound,
    ValidationError,
)

_SCHEMA = """
CREATE TABLE people (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    secret TEXT,
    score INTEGER DEFAULT 0
);
CREATE TABLE tags (
    name TEXT PRIMARY KEY,
    color TEXT
);
CREATE TABLE pairs (
    a TEXT NOT NULL,
    b TEXT NOT NULL,
    value TEXT,
    PRIMARY KEY (a, b)
) WITHOUT ROWID;
CREATE TABLE notes (
    message TEXT
);
CREATE TABLE generated (
    id INTEGER PRIMARY KEY,
    a INTEGER,
    b INTEGER GENERATED ALWAYS AS (a * 2) VIRTUAL
);
CREATE TABLE blobs (
    id INTEGER PRIMARY KEY,
    payload BLOB
);
CREATE TABLE "weird""name" (
    id INTEGER PRIMARY KEY
);
CREATE VIRTUAL TABLE people_fts USING fts5(name, content='people', content_rowid='id');
"""


def _make_sessions_root(base: Path) -> Path:
    root = base / "sessions"
    db_path = root / "db" / "lazyown.db"
    db_path.parent.mkdir(parents=True)
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(_SCHEMA)
        conn.execute("INSERT INTO people (name, secret, score) VALUES (?, ?, ?)", ("alice", "top-secret", 5))
        conn.execute("INSERT INTO people (name, secret, score) VALUES (?, ?, ?)", ("bob", "other", 7))
        conn.execute("INSERT INTO tags (name, color) VALUES (?, ?)", ("blue", "blue"))
        conn.execute("INSERT INTO pairs (a, b, value) VALUES (?, ?, ?)", ("1", "2", "first"))
        conn.execute("INSERT INTO notes (message) VALUES (?)", ("hello",))
        conn.execute("INSERT INTO blobs (id, payload) VALUES (?, ?)", (1, b"\x00\x01\x02"))
        conn.commit()
    return root


@pytest.fixture()
def sessions_root(tmp_path: Path) -> Path:
    return _make_sessions_root(tmp_path)


@pytest.fixture()
def client(sessions_root: Path, monkeypatch):
    from lazyc2.blueprints import session_auth

    monkeypatch.setattr(session_auth, "current_user", SimpleNamespace(is_authenticated=True, username="operator"))
    root = Path(__file__).resolve().parent.parent
    app = Flask(
        __name__,
        template_folder=str(root / "templates"),
        static_folder=str(root / "static"),
    )
    app.config["TESTING"] = True
    app.secret_key = "test-secret"
    app.config["DB_CRUD_SESSIONS_ROOT"] = str(sessions_root)
    from lazyc2.security.csrf import CSRFPolicy

    app.config["LAZYOWN_CSRF_POLICY"] = CSRFPolicy()
    app.config["LAZYOWN_CSRF_ENABLED_FN"] = lambda: False

    @app.route("/")
    def index():
        return "index"

    auth = Blueprint("auth", __name__)

    @auth.route("/login")
    def login():
        return "login"

    @auth.route("/register")
    def register():
        return "register"

    app.register_blueprint(auth)
    app.register_blueprint(db_crud_bp)
    app.jinja_env.globals["current_user"] = SimpleNamespace(is_authenticated=False)
    return app.test_client()


def _encoded(value: object) -> str:
    return quote(str(value), safe="")


def test_registry_lists_all_known_databases_without_paths(sessions_root: Path) -> None:
    rows = db_scaffold.list_databases(sessions_root)
    by_name = {row["name"]: row for row in rows}
    assert {
        "lazyown",
        "campaign",
        "loop_state",
        "hebb",
        "memory",
        "apt_distil",
        "cve_snapshot",
        "cve_service_context",
        "traffic",
        "hive",
        "phishing",
        "c2",
    } <= set(by_name)
    assert by_name["lazyown"]["available"] is True
    assert by_name["campaign"]["available"] is False
    assert all("path" not in row for row in rows)


def test_blueprint_routes_require_operator_session(monkeypatch) -> None:
    from lazyc2.blueprints import session_auth

    monkeypatch.setattr(session_auth, "current_user", SimpleNamespace(is_authenticated=False))
    app = Flask(__name__)
    app.secret_key = "test-secret"
    auth = Blueprint("auth", __name__)

    @auth.route("/login")
    def login():
        return "login"

    app.register_blueprint(auth)
    app.register_blueprint(db_crud_bp)
    response = app.test_client().get("/api/db")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_blueprint_rejects_mutations_without_csrf(client) -> None:
    from lazyc2.security.csrf import CSRFPolicy

    app = client.application
    app.config["LAZYOWN_CSRF_POLICY"] = CSRFPolicy()
    app.config["LAZYOWN_CSRF_ENABLED_FN"] = lambda: True
    response = client.post("/api/db/lazyown/tags", json={"name": "green", "color": "green"})
    assert response.status_code == 403


def test_viewer_reads_but_cannot_mutate(client) -> None:
    from modules.loop import rbac

    rbac.register_account("operator", "viewer")
    assert client.get("/api/db/lazyown/people").status_code == 200
    denied = client.post("/api/db/lazyown/tags", json={"name": "green", "color": "green"})
    assert denied.status_code == 403
    assert client.delete("/api/db/lazyown/tags/blue").status_code == 403


def test_introspection_hides_internal_and_shadow_tables(client) -> None:
    response = client.get("/api/db/lazyown")
    assert response.status_code == 200
    body = response.get_json()
    table_names = {table["name"] for table in body["tables"]}
    assert {"people", "tags", "pairs", "notes", "generated", "blobs", 'weird"name'} <= table_names
    assert "people_fts" not in table_names
    assert not any("people_fts" in name for name in table_names)
    assert "sqlite_sequence" not in table_names
    people = next(table for table in body["tables"] if table["name"] == "people")
    assert people["key_columns"] == ["id"]
    secret = next(column for column in people["columns"] if column["name"] == "secret")
    assert secret["sensitive"] is True
    generated = next(table for table in body["tables"] if table["name"] == "generated")
    computed = next(column for column in generated["columns"] if column["name"] == "b")
    assert computed["generated"] is True and computed["writable"] is False


def test_crud_round_trip_with_redaction_and_blob_encoding(client) -> None:
    listed = client.get("/api/db/lazyown/people?order_by=name&order=desc&limit=1&offset=1")
    assert listed.status_code == 200
    body = listed.get_json()
    assert body["total"] == 2
    assert body["rows"][0]["name"] == "alice"
    assert body["rows"][0]["secret"] == REDACTED

    created = client.post("/api/db/lazyown/people", json={"name": "carol", "secret": "hidden", "score": 9})
    assert created.status_code == 201
    created_body = created.get_json()
    new_id = created_body["key"][0]
    assert created_body["row"]["name"] == "carol"
    assert created_body["row"]["secret"] == REDACTED

    fetched = client.get(f"/api/db/lazyown/people/{new_id}")
    assert fetched.status_code == 200
    assert fetched.get_json()["row"]["secret"] == REDACTED

    updated = client.patch(f"/api/db/lazyown/people/{new_id}", json={"score": 10})
    assert updated.status_code == 200
    assert updated.get_json()["row"]["score"] == 10

    assert client.patch(f"/api/db/lazyown/people/{new_id}", json={"id": 999}).status_code == 400
    deleted = client.delete(f"/api/db/lazyown/people/{new_id}")
    assert deleted.status_code == 200
    assert deleted.get_json()["deleted"] is True
    assert client.get(f"/api/db/lazyown/people/{new_id}").status_code == 404
    assert client.delete(f"/api/db/lazyown/people/{new_id}").status_code == 404

    blob = client.get("/api/db/lazyown/blobs/1")
    assert blob.status_code == 200
    assert blob.get_json()["row"]["payload"]["__blob__"] == "AAEC"
    blob_create = client.post("/api/db/lazyown/blobs", json={"id": 2, "payload": {"__blob__": "AQID"}})
    assert blob_create.status_code == 201
    assert blob_create.get_json()["row"]["payload"]["__blob__"] == "AQID"
    assert client.post("/api/db/lazyown/blobs", json={"payload": {"__blob__": "***"}}).status_code == 400


def test_text_composite_rowid_and_generated_keys(client) -> None:
    tag = client.post("/api/db/lazyown/tags", json={"name": "red", "color": "crimson"})
    assert tag.status_code == 201 and tag.get_json()["key"] == ["red"]
    assert client.patch("/api/db/lazyown/tags/red", json={"color": "red"}).status_code == 200
    assert client.delete("/api/db/lazyown/tags/red").status_code == 200

    pair = client.post("/api/db/lazyown/pairs", json={"a": "3", "b": "4", "value": "v"})
    assert pair.status_code == 201 and pair.get_json()["key"] == ["3", "4"]
    key_path = _encoded(json.dumps(["3", "4"]))
    assert client.get(f"/api/db/lazyown/pairs/{key_path}").status_code == 200
    assert client.delete(f"/api/db/lazyown/pairs/{key_path}").status_code == 200
    assert client.get("/api/db/lazyown/pairs/not-json").status_code == 400

    note = client.post("/api/db/lazyown/notes", json={"message": "rowid row"})
    assert note.status_code == 201
    note_key = note.get_json()["key"][0]
    fetched_note = client.get(f"/api/db/lazyown/notes/{note_key}")
    assert fetched_note.status_code == 200
    assert fetched_note.get_json()["row"]["message"] == "rowid row"

    generated = client.post("/api/db/lazyown/generated", json={"a": 3})
    assert generated.status_code == 201
    assert generated.get_json()["row"]["b"] == 6
    rejected = client.post("/api/db/lazyown/generated", json={"a": 3, "b": 6})
    assert rejected.status_code == 400


def test_sql_injection_attempts_are_rejected_or_parameterized(client, sessions_root: Path) -> None:
    injected_table = _encoded("people; DROP TABLE people--")
    assert client.get(f"/api/db/lazyown/{injected_table}").status_code == 404
    assert client.get("/api/db/lazyown/people?order_by=id;%20DROP%20TABLE%20people").status_code == 400
    assert client.get("/api/db/lazyown/people?order=asc;%20DROP%20TABLE%20people").status_code == 400
    bad_filter = _encoded(json.dumps({"id; DROP TABLE people": 1}))
    assert client.get(f"/api/db/lazyown/people?filter={bad_filter}").status_code == 400
    bad_body = client.post("/api/db/lazyown/people", json={"name": "x", "id=1; DROP TABLE people--": "x"})
    assert bad_body.status_code == 400
    text_key = _encoded("' OR '1'='1")
    assert client.get(f"/api/db/lazyown/tags/{text_key}").status_code == 404
    assert client.get("/api/db/lazyown/people/1%20OR%201=1").status_code == 400
    still_ok = client.get("/api/db/lazyown/people")
    assert still_ok.status_code == 200 and still_ok.get_json()["total"] == 2
    assert (sessions_root / "db" / "lazyown.db").is_file()


def test_sensitive_columns_cannot_be_filtered_or_ordered(client) -> None:
    condition = _encoded(json.dumps({"secret": {"gte": "a"}}))
    assert client.get(f"/api/db/lazyown/people?filter={condition}").status_code == 400
    contains = _encoded(json.dumps({"secret": {"like": "top"}}))
    assert client.get(f"/api/db/lazyown/people?filter={contains}").status_code == 400
    assert client.get("/api/db/lazyown/people?order_by=secret").status_code == 400


def test_like_wildcards_are_literal_and_filters_validate(client) -> None:
    condition = _encoded(json.dumps({"name": {"like": "%"}}))
    no_wildcard = client.get(f"/api/db/lazyown/people?filter={condition}")
    assert no_wildcard.status_code == 200 and no_wildcard.get_json()["total"] == 0
    substring = _encoded(json.dumps({"name": {"like": "ali"}}))
    assert client.get(f"/api/db/lazyown/people?filter={substring}").get_json()["total"] == 1
    bad_op = _encoded(json.dumps({"name": {"regex": ".*"}}))
    assert client.get(f"/api/db/lazyown/people?filter={bad_op}").status_code == 400
    in_values = _encoded(json.dumps({"id": {"in": [1, 2]}}))
    assert client.get(f"/api/db/lazyown/people?filter={in_values}").get_json()["total"] == 2
    assert client.get("/api/db/lazyown/people?limit=0").status_code == 400
    assert client.get(f"/api/db/lazyown/people?limit={MAX_PAGE_LIMIT + 1}").status_code == 400
    assert client.get("/api/db/lazyown/people?limit=abc").status_code == 400
    assert client.get("/api/db/lazyown/people?offset=-1").status_code == 400
    assert client.get("/api/db/lazyown/people?filter=not-json").status_code == 400
    assert client.post("/api/db/lazyown/people", json=["not", "an", "object"]).status_code == 400


def test_missing_database_is_not_created_and_errors_are_generic(client, sessions_root: Path) -> None:
    assert client.get("/api/db/campaign").status_code == 404
    assert client.post("/api/db/campaign/campaign_events", json={"x": 1}).status_code == 404
    assert not (sessions_root / "db" / "campaign.db").exists()
    assert client.get("/api/db/unknown").status_code == 404
    assert client.get("/api/db/lazyown/sqlite_sequence").status_code == 404
    assert client.get("/api/db/lazyown/people_fts").status_code == 404


def test_conflicts_and_key_validation(client, sessions_root: Path) -> None:
    duplicate = client.post("/api/db/lazyown/tags", json={"name": "blue", "color": "dup"})
    assert duplicate.status_code == 409
    assert client.patch("/api/db/lazyown/people/999", json={"name": "x"}).status_code == 404
    assert client.get(f"/api/db/lazyown/people/{_encoded('not-an-int')}").status_code == 400
    with pytest.raises(ConflictError):
        db_scaffold.create_row("lazyown", "tags", {"name": "blue"}, sessions_root=sessions_root)
    with pytest.raises(TableNotFound):
        db_scaffold.list_rows("lazyown", "missing", sessions_root=sessions_root)
    with pytest.raises(DatabaseNotFound):
        db_scaffold.list_rows("missing", "people", sessions_root=sessions_root)
    with pytest.raises(RowNotFound):
        db_scaffold.get_row("lazyown", "people", 999, sessions_root=sessions_root)
    with pytest.raises(ValidationError):
        db_scaffold.update_row("lazyown", "people", 1, {"unknown": 1}, sessions_root=sessions_root)


def test_mutations_are_audited(client) -> None:
    from modules.loop import rbac

    created = client.post("/api/db/lazyown/tags", json={"name": "audit", "color": "gold"})
    assert created.status_code == 201
    rows = rbac.audit_rows(20)
    assert any(row["action"] == "db_crud.create" and row["subject"] == "lazyown.tags" for row in rows)


def test_ui_index_database_and_table_views_render(client) -> None:
    index = client.get("/db")
    assert index.status_code == 200
    assert b"Databases" in index.data
    assert b"lazyown" in index.data

    database = client.get("/db/lazyown")
    assert database.status_code == 200
    assert b"people" in database.data
    assert b"Open rows" in database.data

    table = client.get("/db/lazyown/people")
    assert table.status_code == 200
    assert b"alice" in table.data
    assert REDACTED.encode() in table.data
    assert b"New row" in table.data
    assert b"View" in table.data and b"Edit" in table.data and b"Delete" in table.data
    assert client.get("/db/lazyown/pairs").status_code == 200
    assert client.get("/db/lazyown/notes").status_code == 200


def test_ui_create_read_update_delete_flow(client) -> None:
    form = client.get("/db/lazyown/tags/new")
    assert form.status_code == 200
    assert b'name="xsrf_token"' in form.data
    assert b'name="name"' in form.data and b'name="color"' in form.data

    created = client.post("/db/lazyown/tags/new", data={"name": "green", "color": "lime"})
    assert created.status_code == 303
    location = created.headers["Location"]
    assert location.endswith("/db/lazyown/tags/green")

    detail = client.get(location)
    assert detail.status_code == 200
    assert b"green" in detail.data and b"lime" in detail.data

    edit = client.get(location + "/edit")
    assert edit.status_code == 200
    assert b'value="lime"' in edit.data

    updated = client.post(location + "/edit", data={"color": "emerald"})
    assert updated.status_code == 303
    detail_after = client.get(updated.headers["Location"])
    assert b"emerald" in detail_after.data

    deleted = client.post(location + "/delete")
    assert deleted.status_code == 303
    assert deleted.headers["Location"].endswith("/db/lazyown/tags")
    gone = client.get(location)
    assert gone.status_code == 404
    assert b"Not found" in gone.data


def test_ui_composite_and_rowid_keys_and_secret_edit(client) -> None:
    pair_path = "/db/lazyown/pairs/" + _encoded(json.dumps(["1", "2"]))
    pair = client.get(pair_path)
    assert pair.status_code == 200 and b"first" in pair.data
    assert client.get("/db/lazyown/notes/1").status_code == 200

    edit = client.get("/db/lazyown/people/1/edit")
    assert edit.status_code == 200
    assert b'type="password"' in edit.data
    assert b"top-secret" not in edit.data
    updated = client.post("/db/lazyown/people/1/edit", data={"name": "alice", "secret": "", "score": "5"})
    assert updated.status_code == 303
    check = client.get("/api/db/lazyown/people/1")
    assert check.get_json()["row"]["secret"] == REDACTED
    with sqlite3.connect(str(client.application.config["DB_CRUD_SESSIONS_ROOT"]) + "/db/lazyown.db") as conn:
        stored = conn.execute("SELECT secret FROM people WHERE id = 1").fetchone()[0]
    assert stored == "top-secret"


def test_ui_escapes_cell_values_and_reports_form_errors(client) -> None:
    created = client.post(
        "/db/lazyown/tags/new",
        data={"name": "xss", "color": "<script>alert(1)</script>"},
    )
    assert created.status_code == 303
    detail = client.get(created.headers["Location"])
    assert b"&lt;script&gt;alert(1)&lt;/script&gt;" in detail.data
    assert b"<script>alert(1)</script>" not in detail.data

    duplicate = client.post("/db/lazyown/tags/new", data={"name": "blue", "color": "dup"})
    assert duplicate.status_code == 409
    assert b"constraint violation" in duplicate.data
    empty = client.post("/db/lazyown/people/new", data={"name": ""})
    assert empty.status_code == 400
    assert b"non-empty JSON object" in empty.data
    missing = client.get("/db/nope")
    assert missing.status_code == 404 and b"Not found" in missing.data


def test_ui_viewer_is_read_only_and_csrf_blocks_form_posts(client) -> None:
    from modules.loop import rbac

    rbac.register_account("operator", "viewer")
    assert client.get("/db/lazyown/tags").status_code == 200
    assert client.get("/db/lazyown/tags/new").status_code == 403
    assert client.post("/db/lazyown/tags/new", data={"name": "denied"}).status_code == 403

    rbac.register_account("operator", "admin")
    from lazyc2.security.csrf import CSRFPolicy

    client.application.config["LAZYOWN_CSRF_POLICY"] = CSRFPolicy()
    client.application.config["LAZYOWN_CSRF_ENABLED_FN"] = lambda: True
    blocked = client.post("/db/lazyown/tags/new", data={"name": "csrf"})
    assert blocked.status_code == 403
