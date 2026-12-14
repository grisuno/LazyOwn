"""AI bot and knowledge-search blueprint for the C2 dashboard.

Owns the operator-facing bot endpoints (chat, vulnerability analysis,
task, search, script, red-op, adversary, general, lazybot, report and
phishing-template generation), the parquet knowledge-base search and
the ELO bump route. Runtime state (the LLM client, the lazy shell proxy,
the target host and the ELO writer) is injected through the Flask app
config by the host application, so the blueprint never imports
``lazyc2`` itself.
"""

from __future__ import annotations

import csv
import html
import logging
import os
import time
from pathlib import Path

import markdown
from flask import Blueprint, Response, current_app, jsonify, render_template, request
from flask_login import login_required
from werkzeug.utils import secure_filename

from lazyc2.bots import aicmd_deepseek, search_database
from lazyc2.extensions.decoy import decoy_response
from lazyc2.security.auth import requires_auth_or_session
from lazyc2.security.validators import validate_file_path_within_base
from modules.llm_adapter import (
    process_prompt,
    process_prompt_adversary,
    process_prompt_general,
    process_prompt_local,
    process_prompt_local_yaml,
    process_prompt_localreport,
    process_prompt_redop,
    process_prompt_script,
    process_prompt_search,
    process_prompt_task,
    process_prompt_vuln,
)

bots_bp = Blueprint("bots", __name__)

logger = logging.getLogger(__name__)

_SEARCH_DATA_PATHS = (
    "parquets/techniques.parquet",
    "parquets/detalles.parquet",
    "parquets/binarios.parquet",
    "parquets/lolbas_index.parquet",
    "parquets/lolbas_details.parquet",
)

_AI_COMMAND_ARGS = {"1": "ping", "2": "gospider ssl"}


def _llm_client():
    """Return the injected Groq-style chat client, if any."""
    return current_app.config.get("LAZYOWN_BOTS_LLM_CLIENT")


def _shell():
    """Return the injected lazy shell proxy, if any."""
    return current_app.config.get("LAZYOWN_BOTS_SHELL")


def _sessions_dir() -> str:
    """Return the resolved sessions directory."""
    return str(current_app.config.get("SESSIONS_DIR", "sessions"))


def _templates_dir() -> str:
    """Return the resolved templates directory."""
    return str(current_app.config.get("TEMPLATES_DIR", "templates"))


def _rhost() -> str:
    """Return the configured target host."""
    return str(current_app.config.get("LAZYOWN_BOTS_RHOST", ""))


def _load_event_config() -> dict:
    """Return the event configuration through the injected loader."""
    loader = current_app.config.get("LAZYOWN_BOTS_LOAD_EVENT_CONFIG")
    if callable(loader):
        return loader()
    from lazyc2.extensions.storage import load_event_config

    return load_event_config()


def _increase_elo():
    """Return the injected ELO writer, if any."""
    return current_app.config.get("LAZYOWN_BOTS_AUMENTAR_ELO")


def _write_session_file(name: str, content: str) -> None:
    """Persist one text artefact inside the sessions directory.

    Args:
        name: Basename of the artefact.
        content: Text payload.
    """
    path = os.path.join(_sessions_dir(), name)
    try:
        with open(path, "w", encoding="utf-8") as artefact:
            artefact.write(content)
    except OSError as exc:
        logger.warning("bots: could not persist %s: %s", name, exc)


def _prompt_payload() -> tuple[str | None, bool] | None:
    """Extract ``prompt``/``debug`` from the JSON body.

    Returns:
        ``(prompt, debug)`` or ``None`` when the body is not a JSON object.
    """
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return None
    prompt = data.get("prompt")
    debug = bool(data.get("debug", False))
    return (str(prompt) if prompt else None), debug


@bots_bp.route("/chatbot", methods=["POST"])
@login_required
def chatbot():
    """Generate a single shell command from an operator prompt."""
    decoy = decoy_response()
    if decoy:
        return decoy
    payload = _prompt_payload()
    if payload is None or not payload[0]:
        return jsonify({"error": "Insert Prompt"}), 400
    prompt, debug = payload
    return jsonify({"response": process_prompt(_llm_client(), prompt, debug)})


@bots_bp.route("/vuln", methods=["POST"])
@login_required
def vuln():
    """Analyze the latest Nmap scan and persist the proposed plan."""
    decoy = decoy_response()
    if decoy:
        return decoy
    data = request.get_json(silent=True) or {}
    debug = bool(data.get("debug", True))
    event_view = str(data.get("event_view", "") or "")
    scan_path = os.path.join(_sessions_dir(), f"vulns_{_rhost()}.nmap")
    if event_view:
        events = _load_event_config().get("events", [])
        matched = next((event for event in events if event.get("name") == event_view), None)
        logger.info("vuln: event_view=%s matched=%s", event_view, bool(matched))
    response = process_prompt_vuln(_llm_client(), scan_path, debug, event_view)
    _write_session_file("plan.txt", response)
    shell = _shell()
    if shell is not None:
        shell.onecmd("create_session_json")
    return jsonify({"response": response})


@bots_bp.route("/taskbot", methods=["POST"])
@login_required
def taskbot():
    """Analyze the task-assessment JSON for completion status."""
    decoy = decoy_response()
    if decoy:
        return decoy
    data = request.get_json(silent=True) or {}
    debug = bool(data.get("debug", True))
    task_path = os.path.join(_sessions_dir(), "tasks.json")
    return jsonify({"response": process_prompt_task(_llm_client(), task_path, debug)})


@bots_bp.route("/search", methods=["POST"])
@login_required
def search():
    """Run one research and threat-intelligence prompt."""
    decoy = decoy_response()
    if decoy:
        return decoy
    payload = _prompt_payload()
    if payload is None or not payload[0]:
        return jsonify({"error": "Insert Prompt"}), 400
    prompt, debug = payload
    return jsonify({"response": process_prompt_search(_llm_client(), prompt, debug)})


@bots_bp.route("/script", methods=["POST"])
@login_required
def script():
    """Generate a full script from an operator prompt."""
    decoy = decoy_response()
    if decoy:
        return decoy
    payload = _prompt_payload()
    if payload is None or not payload[0]:
        return jsonify({"error": "Insert Prompt"}), 400
    prompt, debug = payload
    return jsonify({"response": process_prompt_script(_llm_client(), prompt, debug)})


@bots_bp.route("/redop", methods=["POST"])
@login_required
def redop():
    """Evaluate the red-team operation status and persist it."""
    decoy = decoy_response()
    if decoy:
        return decoy
    data = request.get_json(silent=True) or {}
    debug = bool(data.get("debug", True))
    session_path = os.path.join(_sessions_dir(), "sessionLazyOwn.json")
    response = process_prompt_redop(_llm_client(), session_path, debug)
    _write_session_file("status_redop.txt", response)
    shell = _shell()
    if shell is not None:
        shell.onecmd("create_session_json")
    return jsonify({"response": response})


@bots_bp.route("/adversary", methods=["POST"])
@login_required
def adversary():
    """Answer a MITRE ATT&CK / Atomic Red Team question."""
    decoy = decoy_response()
    if decoy:
        return decoy
    payload = _prompt_payload()
    if payload is None or not payload[0]:
        return jsonify({"error": "Insert Prompt"}), 400
    prompt, debug = payload
    return jsonify({"response": process_prompt_adversary(_llm_client(), prompt, debug)})


@bots_bp.route("/generalbot", methods=["POST"])
@login_required
def generalbot():
    """Answer as a general red-team assistant."""
    decoy = decoy_response()
    if decoy:
        return decoy
    payload = _prompt_payload()
    if payload is None or not payload[0]:
        return jsonify({"error": "Insert Prompt"}), 400
    prompt, debug = payload
    return jsonify({"response": process_prompt_general(_llm_client(), prompt, debug)})


@bots_bp.route("/csv_to_html", methods=["POST"])
@login_required
def csv_to_html():
    """Render one CSV file from the sessions directory as an HTML table."""
    decoy = decoy_response()
    if decoy:
        return decoy
    data = request.get_json(silent=True) or {}
    raw_path = data.get("file_path")
    if not raw_path:
        return jsonify({"error": "No file path provided"}), 400
    sessions_dir = os.path.realpath(_sessions_dir())
    safe_name = secure_filename(str(raw_path))
    if not safe_name:
        return jsonify({"error": "Invalid file path"}), 403
    full_path = os.path.join(sessions_dir, safe_name)
    contained, _error = validate_file_path_within_base(Path(full_path), Path(sessions_dir))
    if not contained:
        return jsonify({"error": "Invalid file path"}), 403
    try:
        with open(full_path, encoding="utf-8", errors="replace", newline="") as csv_file:
            reader = csv.reader(csv_file)
            headers = next(reader, [])
            rows = list(reader)
    except OSError:
        return jsonify({"error": "Failed to parse CSV file"}), 500
    table = ['<table border="1"><tr>']
    table.append("".join(f"<th>{html.escape(header)}</th>" for header in headers))
    table.append("</tr>")
    for row in rows:
        table.append("<tr>")
        table.append("".join(f"<td>{html.escape(cell)}</td>" for cell in row))
        table.append("</tr>")
    table.append("</table>")
    return "".join(table)


@bots_bp.route("/search_results", methods=["POST"])
@login_required
def search_results():
    """Search every parquet knowledge base and render the results page."""
    decoy = decoy_response()
    if decoy:
        return decoy
    term = request.form.get("input")
    if not term:
        return Response(
            render_template("header2.html")
            + "# Error\n- **Please enter a search term.**\n"
            + render_template("footer.html"),
            mimetype="text/html",
        )
    combined_md_content = ""
    for data_path in _SEARCH_DATA_PATHS:
        try:
            result_md = search_database(term, data_path)
        except Exception as exc:
            logger.warning("search_results: %s failed: %s", data_path, exc)
            continue
        if "No match in" not in result_md and "# Error" not in result_md:
            combined_md_content += result_md
    if not combined_md_content.strip():
        combined_md_content = f"No Results found for: '{html.escape(term)}'\n"
    html_content = markdown.markdown(combined_md_content)
    return Response(
        render_template("header2.html") + html_content + render_template("footer.html"),
        mimetype="text/html",
    )


@bots_bp.route("/aicmd", methods=["GET"])
@login_required
def aicmd_view():
    """Run one allowlisted AI command through the local model."""
    decoy = decoy_response()
    if decoy:
        return decoy
    command = _AI_COMMAND_ARGS.get(str(request.args.get("arg", "")))
    if command is None:
        return jsonify({"error": "Arg not allowed"}), 400
    shell = _shell()
    if shell is None:
        return jsonify({"error": "Shell unavailable"}), 503
    return jsonify(aicmd_deepseek(command, shell))


@bots_bp.route("/aumentar_elo/<int:user_id>", methods=["POST"])
@login_required
def aumentar_elo_route(user_id: int):
    """Increase one operator's ELO by a positive amount."""
    decoy = decoy_response()
    if decoy:
        return decoy
    data = request.get_json(silent=True) or {}
    try:
        cantidad = int(data.get("cantidad", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "Error elo must be abs."}), 400
    if cantidad <= 0:
        return jsonify({"error": "Error elo must be abs."}), 400
    increase = _increase_elo()
    if not callable(increase):
        return jsonify({"error": "ELO writer unavailable"}), 503
    increase(user_id, cantidad)
    return jsonify({"message": f"The Elo {user_id} increased in {cantidad} points."}), 200


@bots_bp.route("/lazybot", methods=["POST"])
@login_required
def lazybot():
    """Answer one free-form prompt with the local LazyOwn assistant."""
    payload = _prompt_payload()
    if payload is None or not payload[0]:
        return jsonify({"error": "Insert Prompt"}), 400
    return process_prompt_local(payload[0], False, "web")


@bots_bp.route("/lazyreport", methods=["POST"])
@login_required
def lazyreport():
    """Generate one report from a JSON prompt body."""
    if not request.is_json:
        return jsonify({"error": "Content-Type must be application/json"}), 400
    payload = _prompt_payload()
    if payload is None or not payload[0]:
        return jsonify({"error": "Insert Prompt"}), 400
    return process_prompt_localreport(payload[0], False, "web")


@bots_bp.route("/lazyphishingai", methods=["POST"])
@requires_auth_or_session
def lazyphishingai():
    """Generate one phishing template YAML from an operator prompt."""
    payload = _prompt_payload()
    if payload is None or not payload[0]:
        return jsonify({"error": "Insert Prompt"}), 400
    output_file = os.path.join(_templates_dir(), f"ai_template_{time.time()}.yaml")
    return process_prompt_local_yaml(payload[0], False, "web", output_file)


__all__ = ["bots_bp"]
