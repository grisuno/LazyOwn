"""C2 bots: shared AI command table, parquet search and blueprint routes."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "modules"))

from flask import Flask  # noqa: E402
from flask_login import LoginManager, UserMixin  # noqa: E402

from lazyc2 import bots  # noqa: E402
from lazyc2.blueprints.bots import bots_bp  # noqa: E402


class _FakeUser(UserMixin):
    """Authenticated stand-in for the operator."""

    id = "tester"


class _FakeShell:
    """Record shell calls and return a configurable payload."""

    def __init__(self, output: str = "shell-output") -> None:
        self.output = output
        self.calls: list[tuple[str, dict]] = []

    def one_cmd(self, command: str, **kwargs) -> str:
        self.calls.append((command, kwargs))
        return self.output

    def onecmd(self, line: str) -> None:
        self.calls.append((line, {"onecmd": True}))


class _FakeResponse:
    """Minimal requests.Response stand-in."""

    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict:
        return self._payload


@pytest.fixture()
def app(tmp_path: Path) -> Flask:
    """Blueprint app with the injected runtime state the host provides."""
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    templates = tmp_path / "templates"
    templates.mkdir()
    created = Flask(__name__, template_folder=str(_ROOT / "templates"))
    created.secret_key = "bots-test"
    login_manager = LoginManager()
    login_manager.init_app(created)

    @login_manager.user_loader
    def _load_user(_user_id: str) -> _FakeUser:
        return _FakeUser()

    created.config.update(
        {
            "SESSIONS_DIR": str(sessions),
            "TEMPLATES_DIR": str(templates),
            "LAZYOWN_BOTS_LLM_CLIENT": object(),
            "LAZYOWN_BOTS_SHELL": _FakeShell(),
            "LAZYOWN_BOTS_RHOST": "10.0.0.5",
            "LAZYOWN_BOTS_LOAD_EVENT_CONFIG": lambda: {"events": []},
            "LAZYOWN_BOTS_AUMENTAR_ELO": lambda user_id, amount: None,
            "lhost": "127.0.0.1",
        }
    )
    created.register_blueprint(bots_bp)
    return created


@pytest.fixture()
def client(app: Flask):
    """Logged-in test client."""
    test_client = app.test_client()
    with test_client.session_transaction() as session:
        session["_user_id"] = "tester"
        session["_fresh"] = True
    return test_client


def test_command_spec_is_single_source() -> None:
    """Every supported command resolves through the shared table."""
    assert bots.command_spec("ping") is bots.COMMAND_SPECS["ping"]
    assert bots.command_spec("gospider ssl") is bots.COMMAND_SPECS["gospider ssl"]
    assert bots.command_spec("nope") is None


def test_aicmd_deepseek_ping_strips_ansi() -> None:
    """Ping runs the shell directly and strips terminal colors."""
    shell = _FakeShell("\x1b[32mPONG\x1b[0m")
    assert bots.aicmd_deepseek("ping", shell) == "PONG"
    assert shell.calls == [("ping", {})]


def test_aicmd_deepseek_unknown_command() -> None:
    """Unsupported commands never reach the model."""
    assert bots.aicmd_deepseek("nope", _FakeShell()) == "Command not found"


def test_aicmd_deepseek_tool_call_round(monkeypatch) -> None:
    """A tool call executes the shell and feeds the result back to the model."""

    class _FakeShellKw(_FakeShell):
        def one_cmd(self, command: str, **kwargs) -> str:
            self.calls.append((command, kwargs))
            return "tool-result"

    shell = _FakeShellKw()
    first = json.dumps({"tool_calls": [{"id": "1", "function": {"name": "shell.one_cmd", "arguments": "{}"}}]})
    responses = iter([_FakeResponse({"response": first}), _FakeResponse({"response": "final-answer"})])
    monkeypatch.setattr(bots, "_post_ollama", lambda messages: next(responses))

    assert bots.aicmd_deepseek("gospider ssl", shell) == "final-answer"
    assert shell.calls == [("gospider ssl", {})]


def test_aicmd_deepseek_handles_unavailable_model(monkeypatch) -> None:
    """Transport errors degrade to a readable message, never a traceback."""
    import requests

    def _boom(_messages):
        raise requests.RequestException("connection refused")

    monkeypatch.setattr(bots, "_post_ollama", _boom)
    assert "unavailable" in bots.aicmd_deepseek("gospider ssl", _FakeShell())


def test_search_database_matches_across_columns(tmp_path: Path) -> None:
    """Rows match on any column and render as markdown sections."""
    import pandas as pd

    parquet = tmp_path / "kb.parquet"
    pd.DataFrame(
        {
            "Binary": ["whoami.exe", "net.exe"],
            "Function Name": ["GetUser", "Share"],
            "Example": ["whoami /all", "net share"],
        }
    ).to_parquet(parquet)

    result = bots.search_database("whoami", str(parquet))

    assert "## whoami - GetUser" in result
    assert "whoami /all" in result
    assert "net.exe" not in result


def test_search_database_treats_term_as_literal(tmp_path: Path) -> None:
    """Regex metacharacters in the term never raise."""
    import pandas as pd

    parquet = tmp_path / "kb.parquet"
    pd.DataFrame({"Binary": ["a(b)"], "Function Name": ["f"], "Example": ["x"]}).to_parquet(parquet)

    assert "a(b)" in bots.search_database("(", str(parquet))


def test_search_database_missing_file_is_markdown_error() -> None:
    """A missing parquet degrades to a markdown error block."""
    assert "# Error" in bots.search_database("x", "does/not/exist.parquet")


def test_routes_require_login(app: Flask) -> None:
    """Anonymous callers are bounced before any bot runs."""
    anonymous = app.test_client()
    assert anonymous.post("/chatbot", json={"prompt": "x"}).status_code in (302, 401)


def test_chatbot_returns_prompt_error(client) -> None:
    """An empty prompt is a 400, not a model call."""
    assert client.post("/chatbot", json={}).status_code == 400


def test_chatbot_delegates_to_llm_adapter(client, monkeypatch) -> None:
    """The route returns the adapter answer as JSON."""
    import lazyc2.blueprints.bots as bp

    monkeypatch.setattr(bp, "process_prompt", lambda llm, prompt, debug: f"cmd:{prompt}")
    response = client.post("/chatbot", json={"prompt": "scan me"})
    assert response.status_code == 200
    assert response.get_json() == {"response": "cmd:scan me"}


def test_vuln_handles_empty_event_config(client, app: Flask, monkeypatch) -> None:
    """No event match never raises and the plan is persisted."""
    import lazyc2.blueprints.bots as bp

    monkeypatch.setattr(bp, "process_prompt_vuln", lambda llm, path, debug, event: "plan-body")
    response = client.post("/vuln", json={"event_view": "missing-event"})
    assert response.status_code == 200
    assert (Path(app.config["SESSIONS_DIR"]) / "plan.txt").read_text(encoding="utf-8") == "plan-body"


def test_csv_to_html_renders_table(client, app: Flask) -> None:
    """A CSV inside the sessions directory renders an escaped table."""
    csv_path = Path(app.config["SESSIONS_DIR"]) / "report.csv"
    csv_path.write_text("host,port\n10.0.0.1,22\n", encoding="utf-8")

    response = client.post("/csv_to_html", json={"file_path": "report.csv"})

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "<th>host</th>" in body and "<td>10.0.0.1</td>" in body


def test_csv_to_html_rejects_empty_path_fragment(client) -> None:
    """A path that sanitizes to nothing is rejected before any file access."""
    response = client.post("/csv_to_html", json={"file_path": ".."})
    assert response.status_code == 403


def test_aicmd_rejects_unknown_arg(client) -> None:
    """Only the allowlisted dashboard args map to commands."""
    assert client.get("/aicmd?arg=9").status_code == 400


def test_aicmd_runs_allowlisted_command(client, app: Flask) -> None:
    """arg=1 maps to ping through the injected shell."""
    app.config["LAZYOWN_BOTS_SHELL"] = _FakeShell("PONG")
    response = client.get("/aicmd?arg=1")
    assert response.status_code == 200
    assert response.get_json() == "PONG"


def test_aumentar_elo_validates_amount(client) -> None:
    """Non-positive or non-numeric amounts are rejected."""
    assert client.post("/aumentar_elo/1", json={"cantidad": 0}).status_code == 400
    assert client.post("/aumentar_elo/1", json={"cantidad": "x"}).status_code == 400


def test_aumentar_elo_calls_writer(client, app: Flask) -> None:
    """A positive amount reaches the injected writer once."""
    calls: list[tuple[int, int]] = []
    app.config["LAZYOWN_BOTS_AUMENTAR_ELO"] = lambda user_id, amount: calls.append((user_id, amount))
    response = client.post("/aumentar_elo/7", json={"cantidad": 25})
    assert response.status_code == 200
    assert calls == [(7, 25)]


def test_search_results_renders_matches(client, monkeypatch) -> None:
    """Knowledge-base hits are converted to HTML."""
    import lazyc2.blueprints.bots as bp

    monkeypatch.setattr(bp, "search_database", lambda term, path: f"\n## hit - {term}\n")
    response = client.post("/search_results", data={"input": "mimikatz"})
    assert response.status_code == 200
    assert "mimikatz" in response.get_data(as_text=True)
