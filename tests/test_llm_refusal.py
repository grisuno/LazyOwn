"""Provider refusal handling on the completion path."""

from __future__ import annotations

from modules.ai_model import LlamaCppModel, is_refusal_stop


class _Response:
    status_code = 200

    def __init__(self, content: str, finish_reason: str = "stop") -> None:
        self._payload = {"choices": [{"message": {"content": content}, "finish_reason": finish_reason}]}

    def json(self) -> dict:
        return self._payload


def test_refusal_stop_classification():
    assert is_refusal_stop("refusal")
    assert is_refusal_stop("content_filter")
    assert is_refusal_stop("CONTENT_FILTER")
    assert not is_refusal_stop("stop")
    assert not is_refusal_stop("")


def test_llamacpp_complete_drops_a_refused_reply(monkeypatch):
    model = LlamaCppModel(model="local")
    monkeypatch.setattr(model, "_chat", lambda *args, **kwargs: _Response("partial", "content_filter"))
    assert model.complete("system", "user") == ""


def test_llamacpp_complete_keeps_a_normal_reply(monkeypatch):
    model = LlamaCppModel(model="local")
    monkeypatch.setattr(model, "_chat", lambda *args, **kwargs: _Response("real answer", "stop"))
    assert model.complete("system", "user") == "real answer"
