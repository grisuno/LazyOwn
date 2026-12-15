"""Tests for the shared throttled model-delta sink."""

from __future__ import annotations

from modules.loop.model_stream import ModelDeltaSink
from modules.loop.state import WAKE_SUPPRESSED_KINDS


class _Clock:
    """Controllable monotonic clock for the throttle window."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def test_first_fragment_is_immediate_then_the_window_buffers():
    chunks: list[str] = []
    clock = _Clock()
    sink = ModelDeltaSink(chunks.append, interval_sec=1.0, clock=clock)

    sink("hello ")
    assert chunks == ["hello "]
    sink("world")
    assert chunks == ["hello "]
    assert sink.pending == "world"

    clock.now += 1.0
    sink("!")
    assert chunks == ["hello ", "world!"]
    assert sink.pending == ""


def test_flush_forwards_the_tail():
    chunks: list[str] = []
    sink = ModelDeltaSink(chunks.append, interval_sec=60.0, clock=_Clock())

    sink("head")
    sink(" partial answer")
    assert chunks == ["head"]
    sink.flush()
    assert chunks == ["head", " partial answer"]
    assert sink.pending == ""


def test_oversized_buffer_splits_into_capped_records():
    chunks: list[str] = []
    sink = ModelDeltaSink(chunks.append, interval_sec=60.0, max_chars=10, clock=_Clock())

    sink("x" * 25)
    assert chunks == ["x" * 10, "x" * 10, "x" * 5]


def test_empty_fragments_are_ignored():
    chunks: list[str] = []
    sink = ModelDeltaSink(chunks.append, interval_sec=0.0, clock=_Clock())

    sink("")
    sink(None)  # type: ignore[arg-type]
    sink.flush()
    assert chunks == []


def test_stream_records_never_wake_the_task():
    for kind in ("stream", "model", "reply"):
        assert kind in WAKE_SUPPRESSED_KINDS


def test_agent_router_streams_fragments_and_traces_events():
    from modules.loop.model_stream import AgentEventRouter

    texts: list[tuple[str, str]] = []
    events: list[tuple[str, str, str]] = []
    router = AgentEventRouter(lambda kind, text: texts.append((kind, text)), lambda *e: events.append(e))

    router("delta", "m1", "answer ")
    router("think", "m1", "reasoning ")
    router("tool", "nmap", "output")
    router("delta", "m1", "tail")
    router.flush()

    assert events == [("tool", "nmap", "output")]
    joined = {kind: "".join(text for k, text in texts if k == kind) for kind in ("stream", "think")}
    assert joined == {"stream": "answer tail", "think": "reasoning "}


def test_sink_records_land_in_the_activity_log(tmp_path, monkeypatch):
    import modules.loop.paths as paths
    from modules.lazy_loop import ActivityLog

    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    log = ActivityLog("t0001")
    sink = ModelDeltaSink(lambda text: log.emit("worker", "stream", text), interval_sec=0.0, clock=_Clock())
    sink("hello ")
    sink("world")
    rows = [row for row in log.read(20) if row.get("kind") == "stream"]
    assert "".join(str(row.get("text", "")) for row in rows) == "hello world"
