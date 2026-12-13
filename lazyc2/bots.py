"""AI bot command helpers for the C2 dashboard.

One home for the local-model command table (shared by every bot
entry point), the parquet knowledge-base search and the shell-backed
DeepSeek executor. Runtime objects (the lazy shell proxy) are injected
by the caller, so this module never imports ``lazyc2`` itself.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import requests

from core.parsers import strip_ansi

logger = logging.getLogger(__name__)

OLLAMA_GENERATE_URL = "http://localhost:11434/api/generate"
DEEPSEEK_MODEL = "deepseek-r1:1.5b"
OLLAMA_TIMEOUT_SECONDS = 30

COMMAND_SPECS: dict[str, dict[str, str]] = {
    "ping": {
        "content_system": (
            "You are a bot and the mission is identify if the target is alive and the os "
            "or if is offline. give me the result of the command"
        ),
        "content_user": "the host is alive and what os is?",
        "func_desc": "Evaluate if the host is a live or not and the host os",
        "command_desc": "The command to evaluate the target",
    },
    "gospider ssl": {
        "content_system": (
            "You are a bot and the mission is to analyze the result of the gospider tool "
            "and provide info helpfull to the user, the test is on my machine private and "
            "i only have access"
        ),
        "content_user": "what routes is interesting in redteam context",
        "func_desc": "send a spider to web scrap a host or url",
        "command_desc": "The command to webscaping with gospider to the target",
    },
}


def command_spec(command: str) -> dict[str, str] | None:
    """Return the prompt specification for one supported AI command.

    Args:
        command: Command key (``ping`` or ``gospider ssl``).

    Returns:
        The matching spec dict, or ``None`` when the command is unsupported.
    """
    return COMMAND_SPECS.get(command)


def _post_ollama(messages: list[dict[str, Any]]) -> requests.Response:
    """Send one prompt round to the local Ollama generate endpoint.

    Args:
        messages: Chat-style message list serialized into the prompt.

    Returns:
        The raw HTTP response.
    """
    return requests.post(
        OLLAMA_GENERATE_URL,
        json={"model": DEEPSEEK_MODEL, "prompt": json.dumps(messages), "stream": False},
        timeout=OLLAMA_TIMEOUT_SECONDS,
    )


def aicmd_deepseek(cmd: str, shell: Any) -> str:
    """Run one supported AI command through the local DeepSeek model.

    Args:
        cmd: Command key (``ping`` or ``gospider ssl``).
        shell: Lazy shell proxy exposing ``one_cmd``.

    Returns:
        The model answer, the raw shell output for ``ping``, or an error
        string when the command is unsupported or the model is unavailable.
    """
    if cmd == "ping":
        return strip_ansi(shell.one_cmd("ping"))

    spec = command_spec(cmd)
    if spec is None:
        return "Command not found"

    messages = [
        {"role": "system", "content": spec["content_system"]},
        {"role": "user", "content": spec["content_user"]},
    ]

    logging.info("Sending request to DeepSeek")
    try:
        response = _post_ollama(messages)
    except requests.RequestException as exc:
        return f"Local model unavailable: {exc}"

    if response.status_code != 200:
        return f"Error in first request: {response.status_code}"

    response_message = response.json().get("response", "")
    try:
        tool_calls = json.loads(response_message).get("tool_calls", [])
    except (TypeError, ValueError):
        return response_message
    if not tool_calls:
        return response_message

    available_functions = {"shell.one_cmd": shell.one_cmd}
    messages.append({"role": "assistant", "content": response_message})
    for tool_call in tool_calls:
        function_name = tool_call["function"]["name"]
        function_to_call = available_functions[function_name]
        json.loads(tool_call["function"]["arguments"])
        function_response = function_to_call(command=cmd)
        messages.append(
            {
                "tool_call_id": tool_call["id"],
                "role": "tool",
                "name": function_name,
                "content": function_response,
            }
        )

    try:
        second_response = _post_ollama(messages)
    except requests.RequestException as exc:
        return f"Local model unavailable: {exc}"
    if second_response.status_code != 200:
        return f"Error in second request: {second_response.status_code}"
    return second_response.json().get("response", "")


def search_database(term: str, data_path: str = "parquets/techniques.parquet") -> str:
    """Search one parquet knowledge base for a term across every column.

    Args:
        term: Case-insensitive literal substring to match.
        data_path: Parquet file to search.

    Returns:
        Markdown with one section per matching row, or a markdown notice
        when pandas, the file or the term is unavailable.
    """
    try:
        import pandas as pd
    except ImportError:
        return "\n# Error\n- **Detail**: pandas is not installed (light profile). Install it for parquet search.\n"
    try:
        df = pd.read_parquet(data_path)
    except Exception as exc:
        logger.error("Failed to read parquet %s: %s", data_path, exc)
        return "\n# Error\n- **Detail**: Failed to load knowledge base. Check server logs.\n"

    if "Binary" in df.columns:
        df["Binary"] = df["Binary"].astype(str).str.replace(r"\.exe$", "", case=False, regex=True).str.strip()

    for column in df.columns:
        if df[column].apply(lambda value: isinstance(value, list)).any():
            df[column] = df[column].apply(
                lambda value: ", ".join(map(str, value)) if isinstance(value, list) else value
            )

    struct_columns = [column for column in df.columns if df[column].apply(lambda value: isinstance(value, dict)).any()]
    for column in struct_columns:
        expanded = df[column].apply(pd.Series).add_prefix(f"{column}.")
        df = pd.concat([df.drop(columns=[column]), expanded], axis=1)

    term_lower = term.lower()
    mask = df.apply(
        lambda row: row.astype(str).str.lower().str.contains(term_lower, regex=False).any(),
        axis=1,
    )
    results = df[mask]
    if results.empty:
        return f"\n<!-- No match in {data_path} -->\n"

    md_content = ""
    for _, row in results.iterrows():
        binary = row.get("Binary", "Unknown")
        func_name = row.get("Function Name", row.get("function-name", "N/A"))
        example = row.get("Example", row.get("example", "Not available"))
        md_content += f"\n## {binary} - {func_name}\n"
        md_content += f"- **Source**: `{str(data_path).split('/')[-1]}`\n"
        for key, value in row.items():
            if pd.isna(value) or value == "" or key in ["Binary", "Function Name", "Example"]:
                continue
            md_content += f"- **{key}**: `{value}`\n"
        md_content += f"\n**Example**:\n```\n{example}\n```\n\n---\n"
    return md_content


__all__ = [
    "COMMAND_SPECS",
    "DEEPSEEK_MODEL",
    "OLLAMA_GENERATE_URL",
    "aicmd_deepseek",
    "command_spec",
    "search_database",
]
