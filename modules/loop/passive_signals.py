"""Deterministic zero-LLM vulnerability leads from recorded traffic.

Neighboring recorded HTTP exchanges are scanned locally for a small set of
high-signal misconfigurations and leaks (CORS reflection, weak cookie flags,
source maps, secret patterns, error disclosure, reflected parameters, directory
listings, source/discovery files). No request is sent, no LLM call is made and
raw secrets are redacted before any lead reaches a prompt or API response.

The planner sees only new or severity-escalated high/medium leads per round so
the same finding is not repeated every wake; the full filtered list stays
available to operator surfaces.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from modules.loop import paths

MAX_SIGNALS = 100
PLANNER_CAP = 10
MAX_BODY_SCAN = 131072
MAX_SCAN_ROWS = 1000
MAX_DETAIL = 180
MAX_TEMPLATE = 160
_SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2, "info": 3}

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("stripe_key", re.compile(r"\b(?:sk|pk|rk)_(?:live|test)_[0-9A-Za-z_-]{12,}\b")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("gitlab_token", re.compile(r"\bglpat-[A-Za-z0-9_-]{12,}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*\b")),
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
)
_REDACTIONS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\b(?:sk|pk|rk)_(?:live|test)_[0-9A-Za-z_-]{12,}\b|\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\bglpat-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*\b"),
    re.compile(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)\b(password|passwd|pwd|secret|api_?key|access_?key|auth_?token|refresh_?token|token)=([^\s&;|,\"')]+)"),
)
_ERROR_MARKERS = (
    "traceback (most recent call last)",
    "panic:",
    "goroutine 1 [running]",
    "stack trace:",
    "sql syntax",
    "exception in thread",
    "fatal error:",
    "warning: mysqli",
    "uncaught exception",
)
_DIRECTORY_MARKERS = ("index of /", "directory listing for", "parent directory</a>")


@dataclass(frozen=True)
class PassiveSignal:
    """One deduplicated passive lead derived from recorded traffic."""

    key: str
    host: str
    severity: str
    kind: str
    method: str
    template: str
    param: str = ""
    context: str = ""
    detail: str = ""
    count: int = 1
    sample_id: str = ""

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-safe mapping with redacted detail/template."""
        data = asdict(self)
        data["detail"] = redact_text(self.detail)[:MAX_DETAIL]
        data["template"] = clean_line(self.template, MAX_TEMPLATE)
        return data


@dataclass(frozen=True)
class TrafficExchange:
    """Minimal normalized view of one recorded HTTP exchange."""

    method: str
    url: str
    status: int = 0
    host: str = ""
    template: str = ""
    content_type: str = ""
    req_headers: dict[str, Any] | None = None
    resp_headers: dict[str, Any] | None = None
    req_body: str = ""
    resp_body: str = ""
    sample_id: str = ""


def clean_line(value: object, max_len: int = MAX_DETAIL) -> str:
    """Flatten control/newline characters and bound UTF-8-safe length."""
    text = " ".join(str(value or "").split())
    return text[: max(1, int(max_len or MAX_DETAIL))]


def redact_text(value: object) -> str:
    """Redact credential-shaped tokens and key=value secrets from text."""
    text = str(value or "")
    for pattern in _REDACTIONS[:-1]:
        text = pattern.sub("[REDACTED]", text)
    return _REDACTIONS[-1].sub(lambda match: f"{match.group(1)}=[REDACTED]", text)


def _headers(raw: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            if isinstance(value, (list, tuple)):
                value = ", ".join(str(item) for item in value)
            out[str(key).strip().lower()] = str(value)
    elif isinstance(raw, (list, tuple)):
        for pair in raw:
            if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                key, value = str(pair[0]), str(pair[1])
                out[key.strip().lower()] = value
    return out


def _template_for(url: str) -> str:
    parts = urlsplit(str(url or ""))
    path = parts.path or "/"
    path = re.sub(r"/[0-9a-fA-F]{8,}(?=/|$)", "/{id}", path)
    path = re.sub(r"/\d+(?=/|$)", "/{id}", path)
    return path[:MAX_TEMPLATE]


def _query_pairs(url: str) -> list[tuple[str, str]]:
    return parse_qsl(urlsplit(str(url or "")).query, keep_blank_values=True)


def _signal(
    *,
    host: str,
    severity: str,
    kind: str,
    method: str,
    template: str,
    param: str = "",
    context: str = "",
    detail: str = "",
    sample_id: str = "",
) -> PassiveSignal:
    method = method.upper()[:16] or "GET"
    template = clean_line(template or "/", MAX_TEMPLATE)
    param = clean_line(param, 64)
    context = clean_line(context, 48)
    detail = redact_text(clean_line(detail, MAX_DETAIL))
    host = clean_line(host, 128).lower()
    key = "|".join((kind, host, method, template, param, context))
    return PassiveSignal(
        key=key,
        host=host,
        severity=severity if severity in _SEVERITY_RANK else "info",
        kind=kind,
        method=method,
        template=template,
        param=param,
        context=context,
        detail=detail,
        count=1,
        sample_id=clean_line(sample_id, 64),
    )


def signals_from_exchange(exchange: TrafficExchange) -> list[PassiveSignal]:
    """Run every deterministic detector over one recorded exchange."""
    parts = urlsplit(str(exchange.url or ""))
    host = str(exchange.host or parts.hostname or "").lower()
    method = str(exchange.method or "GET").upper()
    template = clean_line(exchange.template or _template_for(exchange.url), MAX_TEMPLATE)
    resp_headers = _headers(exchange.resp_headers)
    req_headers = _headers(exchange.req_headers)
    resp_body = str(exchange.resp_body or "")[:MAX_BODY_SCAN]
    req_body = str(exchange.req_body or "")[:MAX_BODY_SCAN]
    content_type = str(exchange.content_type or resp_headers.get("content-type", "")).lower()
    sample = str(exchange.sample_id or "")
    out: list[PassiveSignal] = []

    origin = req_headers.get("origin", "").strip()
    allow_origin = resp_headers.get("access-control-allow-origin", "").strip()
    if allow_origin and origin and (allow_origin == origin or allow_origin == "*"):
        credentials = resp_headers.get("access-control-allow-credentials", "").strip().lower() == "true"
        if credentials and allow_origin == origin:
            out.append(
                _signal(
                    host=host,
                    severity="high",
                    kind="cors_misconfig",
                    method=method,
                    template=template,
                    param="Access-Control-Allow-Origin",
                    context="reflected_origin_with_credentials",
                    detail="arbitrary Origin reflected with allow-credentials=true",
                    sample_id=sample,
                )
            )
        else:
            out.append(
                _signal(
                    host=host,
                    severity="medium",
                    kind="cors_misconfig",
                    method=method,
                    template=template,
                    param="Access-Control-Allow-Origin",
                    context="origin_reflected",
                    detail=f"Origin reflected (credentials={str(credentials).lower()})",
                    sample_id=sample,
                )
            )

    for cookie in _cookie_headers(exchange.resp_headers, resp_headers):
        name = cookie.split("=", 1)[0].strip()[:64]
        lowered = cookie.lower()
        missing = [flag for flag in ("httponly", "secure", "samesite") if flag not in lowered]
        if missing:
            out.append(
                _signal(
                    host=host,
                    severity="low",
                    kind="cookie_flags",
                    method=method,
                    template=template,
                    param=name,
                    context="missing_" + "_".join(missing),
                    detail="cookie missing " + ", ".join(missing),
                    sample_id=sample,
                )
            )

    if "sourcemappingurl" in resp_body.lower() or (
        "application/json" in content_type and '"mappings"' in resp_body[:400] and '"sources"' in resp_body[:400]
    ):
        out.append(
            _signal(
                host=host,
                severity="medium",
                kind="source_map",
                method=method,
                template=template,
                param="sourceMappingURL",
                context="source_map_exposed",
                detail="source map reference or map document is reachable",
                sample_id=sample,
            )
        )

    haystack = f"{req_body}\n{resp_body}"
    for name, pattern in _SECRET_PATTERNS:
        if pattern.search(haystack):
            out.append(
                _signal(
                    host=host,
                    severity="high",
                    kind="secret_leak",
                    method=method,
                    template=template,
                    param=name,
                    context="response_body" if pattern.search(resp_body) else "request_body",
                    detail=f"response contains {name} shaped token",
                    sample_id=sample,
                )
            )

    error_hit = next((marker for marker in _ERROR_MARKERS if marker in resp_body.lower()), "")
    if error_hit and int(exchange.status or 0) >= 400:
        out.append(
            _signal(
                host=host,
                severity="medium",
                kind="error_disclosure",
                method=method,
                template=template,
                param="error_body",
                context="stack_trace" if "traceback" in error_hit or "panic" in error_hit else "error_detail",
                detail=f"HTTP {int(exchange.status or 0)} response includes {error_hit}",
                sample_id=sample,
            )
        )

    for param, value in _query_pairs(exchange.url):
        if len(value) < 6:
            continue
        if value in resp_body:
            out.append(
                _signal(
                    host=host,
                    severity="medium",
                    kind="reflected_param",
                    method=method,
                    template=template,
                    param=param,
                    context="html_body" if "html" in content_type else "response_body",
                    detail="query value reflected in response body",
                    sample_id=sample,
                )
            )
        elif value in " ".join(resp_headers.values()):
            out.append(
                _signal(
                    host=host,
                    severity="medium",
                    kind="reflected_param",
                    method=method,
                    template=template,
                    param=param,
                    context="response_header",
                    detail="query value reflected in a response header",
                    sample_id=sample,
                )
            )

    path_lower = (parts.path or "").lower()
    if path_lower.endswith(("/.git/head", "/.env", "/.git/config")) and int(exchange.status or 0) == 200:
        out.append(
            _signal(
                host=host,
                severity="high",
                kind="source_disclosure",
                method=method,
                template=template,
                param="path",
                context="exposed_file",
                detail=f"{path_lower} returned HTTP 200",
                sample_id=sample,
            )
        )

    if any(marker in resp_body.lower() for marker in _DIRECTORY_MARKERS):
        out.append(
            _signal(
                host=host,
                severity="medium",
                kind="directory_listing",
                method=method,
                template=template,
                param="path",
                context="index_page",
                detail="directory index page exposed",
                sample_id=sample,
            )
        )

    location = resp_headers.get("location", "")
    if 300 <= int(exchange.status or 0) < 400 and location:
        for _param, value in _query_pairs(exchange.url):
            if len(value) >= 4 and value in location:
                out.append(
                    _signal(
                        host=host,
                        severity="medium",
                        kind="open_redirect",
                        method=method,
                        template=template,
                        param=_param,
                        context="location_header",
                        detail="request parameter reflected into Location header",
                        sample_id=sample,
                    )
                )
                break
    return out


def _cookie_headers(raw_headers: Any, normalized: dict[str, str]) -> list[str]:
    cookies: list[str] = []
    if isinstance(raw_headers, dict):
        for key, value in raw_headers.items():
            if str(key).lower() == "set-cookie":
                if isinstance(value, (list, tuple)):
                    cookies.extend(str(item) for item in value)
                else:
                    cookies.append(str(value))
    elif isinstance(raw_headers, (list, tuple)):
        for pair in raw_headers:
            if isinstance(pair, (list, tuple)) and len(pair) >= 2 and str(pair[0]).lower() == "set-cookie":
                cookies.append(str(pair[1]))
    if not cookies and normalized.get("set-cookie"):
        cookies.append(normalized["set-cookie"])
    return cookies


def _merge(signals: Iterable[PassiveSignal]) -> list[PassiveSignal]:
    by_key: dict[str, PassiveSignal] = {}
    for signal in signals:
        prev = by_key.get(signal.key)
        if prev is None:
            by_key[signal.key] = signal
            continue
        severity = signal.severity
        detail = signal.detail
        sample = signal.sample_id
        if _SEVERITY_RANK[prev.severity] < _SEVERITY_RANK[severity]:
            severity, detail, sample = prev.severity, prev.detail, prev.sample_id
        by_key[signal.key] = PassiveSignal(
            key=prev.key,
            host=prev.host,
            severity=severity,
            kind=prev.kind,
            method=prev.method,
            template=prev.template,
            param=prev.param,
            context=prev.context,
            detail=detail,
            count=prev.count + 1,
            sample_id=sample,
        )
    return sorted(
        by_key.values(),
        key=lambda item: (
            _SEVERITY_RANK.get(item.severity, 3),
            -item.count,
            item.host,
            item.kind,
            item.template,
            item.param,
            item.context,
        ),
    )


def _exchange_from_record(record: dict[str, Any]) -> TrafficExchange:
    meta = record.get("meta") if isinstance(record.get("meta"), dict) else {}
    command = str(record.get("command", "") or "")
    pieces = command.split(" ", 1)
    method = pieces[0].upper() if pieces and pieces[0].upper() in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"} else "GET"
    url = pieces[1] if len(pieces) > 1 and method != "GET" else command
    if not url.startswith(("http://", "https://")):
        url = f"http://{meta.get('host', '')}/{url.lstrip('/')}" if meta.get("host") else url
    output = str(record.get("output", "") or "")
    status = int(meta.get("status", 0) or 0)
    if not status:
        match = re.search(r"HTTP\s+(\d{3})", output)
        status = int(match.group(1)) if match else 0
    host = str(meta.get("host", "") or "")
    return TrafficExchange(
        method=method,
        url=url,
        status=status,
        host=host,
        template=str(record.get("template", "") or ""),
        req_body=command,
        resp_body=output,
        sample_id=str(record.get("digest", "") or meta.get("exchange_id", "")),
    )


def _exchanges_from_recorder(task_id: str, host: str = "", limit: int = MAX_SCAN_ROWS) -> list[TrafficExchange]:
    try:
        from modules import lazy_proxy

        recorder = lazy_proxy.shared_recorder()
    except Exception:
        return []
    if recorder is None:
        return []
    try:
        rows = recorder.query(host=host, limit=max(1, min(MAX_SCAN_ROWS, int(limit or MAX_SCAN_ROWS))))
    except Exception:
        return []
    wanted_ids: set[str] = set()
    try:
        from modules.lazy_loop import TrafficLog

        for record in TrafficLog(task_id).read(2000):
            meta = record.get("meta") if isinstance(record.get("meta"), dict) else {}
            exchange_id = str(meta.get("exchange_id", "") or "")
            if exchange_id:
                wanted_ids.add(exchange_id)
    except Exception:
        wanted_ids = set()
    exchanges: list[TrafficExchange] = []
    for row in rows:
        exchange_id = str(row.get("id", "") or "")
        if wanted_ids and exchange_id not in wanted_ids:
            continue
        if task_id and not wanted_ids and str(row.get("task", "") or "") not in ("", task_id):
            continue
        try:
            body = recorder.get_body(exchange_id)
        except Exception:
            body = {}
        exchanges.append(
            TrafficExchange(
                method=str(row.get("method", "GET")),
                url=str(row.get("url", "")),
                status=int(row.get("status", 0) or 0),
                host=str(row.get("host", "")),
                template=str(row.get("url_template", "") or ""),
                content_type=str(row.get("content_type", "")),
                req_headers=body.get("req_headers") if isinstance(body, dict) else None,
                resp_headers=body.get("resp_headers") if isinstance(body, dict) else None,
                req_body=str(body.get("req_body", "") or "")[:MAX_BODY_SCAN] if isinstance(body, dict) else "",
                resp_body=str(body.get("resp_body", "") or "")[:MAX_BODY_SCAN] if isinstance(body, dict) else "",
                sample_id=exchange_id,
            )
        )
    return exchanges


def collect(task_id: str, host: str = "", limit: int = MAX_SIGNALS) -> list[PassiveSignal]:
    """Collect deduplicated passive signals for one task or host filter."""
    exchanges = _exchanges_from_recorder(task_id, host=host)
    if not exchanges:
        try:
            from modules.lazy_loop import TrafficLog

            exchanges = [_exchange_from_record(record) for record in TrafficLog(task_id).read(2000)]
        except Exception:
            exchanges = []
    if host:
        wanted = host.strip().lower()
        exchanges = [item for item in exchanges if str(item.host or "").lower() == wanted or wanted in str(item.url).lower()]
    signals: list[PassiveSignal] = []
    for exchange in exchanges:
        signals.extend(signals_from_exchange(exchange))
    return _merge(signals)[: max(1, min(MAX_SIGNALS, int(limit or MAX_SIGNALS)))]


def render_lines(signals: Iterable[PassiveSignal], limit: int = PLANNER_CAP) -> tuple[list[str], int]:
    """Render bounded high/medium lines plus omitted count."""
    lines: list[str] = []
    omitted = 0
    for signal in signals:
        if signal.severity not in ("high", "medium"):
            continue
        if len(lines) >= max(1, int(limit or PLANNER_CAP)):
            omitted += 1
            continue
        parts = [f"- [{signal.severity}] {signal.kind}"]
        if signal.host or signal.template:
            parts.append(f"{signal.method} {signal.host}{signal.template}".strip())
        if signal.param:
            parts.append(f"param={signal.param}")
        if signal.context:
            parts.append(f"ctx={signal.context}")
        if signal.detail:
            parts.append(redact_text(clean_line(signal.detail, MAX_DETAIL)))
        if signal.count > 1:
            parts.append(f"x{signal.count}")
        if signal.sample_id:
            parts.append(f"exchange={signal.sample_id}")
        lines.append(" | ".join(parts))
    return lines, omitted


def render_block(signals: Iterable[PassiveSignal], limit: int = PLANNER_CAP) -> str:
    """Render planner prompt block inside the untrusted data envelope."""
    lines, omitted = render_lines(signals, limit=limit)
    if not lines:
        return ""
    try:
        from modules.loop.boundary import fence

        body = fence("passive_traffic_signals", "\n".join(lines))
    except Exception:
        body = "\n".join(lines)
    text = (
        "Passive traffic signals on declared scope hosts (new zero-token leads from recorded traffic; "
        "verify before reporting, inspect via traffic_signals):\n" + body
    )
    if omitted:
        text += f"\n({omitted} more high/medium passive signal(s) omitted; call traffic_signals for the full list.)"
    return text


def _state_path(task_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(task_id or "global"))[:80]
    return paths.store_path(f"passive_signals_{safe}.json")


def _load_seen(task_id: str) -> dict[str, int]:
    try:
        path = _state_path(task_id)
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        return {str(key): int(value) for key, value in (data or {}).items()} if isinstance(data, dict) else {}
    except Exception:
        return {}


def fresh_signals(task_id: str, signals: Iterable[PassiveSignal]) -> list[PassiveSignal]:
    """Return new or severity-escalated leads not yet shown to the planner."""
    seen = _load_seen(task_id)
    fresh: list[PassiveSignal] = []
    for signal in signals:
        if signal.severity not in ("high", "medium"):
            continue
        rank = _SEVERITY_RANK[signal.severity]
        previous = seen.get(signal.key)
        if previous is not None and int(previous) <= rank:
            continue
        fresh.append(signal)
    return fresh


def mark_seen(task_id: str, signals: Iterable[PassiveSignal]) -> int:
    """Record the leads a completed planner round showed."""
    seen = _load_seen(task_id)
    changed = 0
    for signal in signals:
        rank = _SEVERITY_RANK.get(signal.severity, 3)
        if seen.get(signal.key) != rank:
            seen[signal.key] = rank
            changed += 1
    if changed:
        try:
            path = _state_path(task_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(seen, sort_keys=True), encoding="utf-8")
            paths.restrict_file(path)
        except Exception:
            pass
    return changed


def planner_block(task_id: str, signals: list[PassiveSignal] | None = None, mark: bool = True) -> str:
    """Return the new or severity-escalated high/medium block for a planner round."""
    all_signals = list(signals) if signals is not None else collect(task_id)
    fresh = fresh_signals(task_id, all_signals)
    if not fresh:
        return ""
    block = render_block(fresh[:PLANNER_CAP])
    if mark:
        mark_seen(task_id, fresh[:PLANNER_CAP])
    return block


def scenario_prior_block(task_id: str, limit: int = 4) -> str:
    """Return the fenced scenario-experience prior block for the planner.

    Bridges :mod:`modules.apt_distil` scenario priors back into the planner
    prompt after the old ``apt_distil.planner_block`` was removed.

    Args:
        task_id: Owning task id.
        limit: Maximum proven/avoided actions.

    Returns:
        Fenced block, or an empty string when no scenario history exists.
    """
    try:
        from modules.apt_distil import prompt as apt_prompt

        text = apt_prompt.scenario_block(task_id, limit=max(1, int(limit or 4)))
    except Exception:
        return ""
    if not text:
        return ""
    try:
        from modules.loop.boundary import fence

        return fence("apt_distil_scenario_priors", text)
    except Exception:
        return text


def query_task(task_id: str, host: str = "", limit: int = 30) -> dict[str, Any]:
    """Return the operator-facing passive signal projection for one task."""
    signals = collect(task_id, host=host, limit=limit)
    rows = [signal.as_dict() for signal in signals[: max(1, min(MAX_SIGNALS, int(limit or 30)))]]
    return {
        "task_id": str(task_id),
        "host": str(host or ""),
        "count": len(rows),
        "signals": rows,
        "rendered": render_block(signals[:PLANNER_CAP]),
    }


__all__ = [
    "MAX_SIGNALS",
    "PLANNER_CAP",
    "PassiveSignal",
    "TrafficExchange",
    "clean_line",
    "collect",
    "fresh_signals",
    "mark_seen",
    "planner_block",
    "query_task",
    "redact_text",
    "render_block",
    "scenario_prior_block",
    "render_lines",
    "signals_from_exchange",
]
