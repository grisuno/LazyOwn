"""Global pytest isolation hooks.

Resets module-level singleton state that otherwise leaks between tests and
causes order-dependent failures (the world-model singleton cached by
``modules.world_model.get_world_model``). Each test starts from a clean
singleton so a test can never observe engagement state written by an
earlier test.
"""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def _isolated_logging_state():
    """Restore root logging handlers, level and disable threshold per test."""
    import logging

    root = logging.getLogger()
    handlers = list(root.handlers)
    level = root.level
    disabled = logging.root.manager.disable
    try:
        yield
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)
        logging.disable(disabled)


@pytest.fixture(autouse=True)
def _isolated_llm_health(tmp_path, monkeypatch):
    """Isolate the persisted LLM breaker and its shared registry per test.

    ``llm_pool`` is importable both as ``modules.llm_pool`` and as a
    top-level ``llm_pool`` (tests that add ``modules/`` to ``sys.path``);
    both module objects must point at the isolated path or breaker state
    leaks between tests through the real ``sessions/lazy`` file.
    """
    import importlib
    import sys
    from pathlib import Path as _Path

    modules_dir = str(_Path(__file__).resolve().parent.parent / "modules")
    if modules_dir not in sys.path:
        sys.path.insert(0, modules_dir)

    def _isolated_path():
        return tmp_path / "llm_health.json"

    for module_name in ("modules.llm_pool", "llm_pool"):
        try:
            module = importlib.import_module(module_name)
        except Exception:
            continue
        monkeypatch.setattr(module, "_health_path", _isolated_path, raising=False)
        if hasattr(module, "_SHARED_HEALTH"):
            monkeypatch.setattr(module, "_SHARED_HEALTH", None)


@pytest.fixture(autouse=True)
def _fast_llm_connect_backoff(monkeypatch):
    """Keep the pool's connect-retry backoff out of test wall-clock.

    The retry itself is exercised by unit tests that stub ``sleep``;
    everywhere else the offline backend fails fast, so the real backoff
    would only add seconds per pool call across the suite.
    """
    try:
        import modules.lazy_loop as loop_module

        monkeypatch.setattr(loop_module, "LLM_CONNECT_BACKOFF_SEC", 0.0)
    except Exception:
        return


@pytest.fixture(autouse=True)
def _isolated_config_caches() -> None:
    """Drop short-TTL config views between tests so payload overrides never leak."""
    try:
        from modules import orchestrator_config

        orchestrator_config.reload()
    except Exception:
        pass
    try:
        from modules import verb_catalog

        verb_catalog._CACHE.update({"at": 0.0, "path": None, "config_key": None, "entries": None})
    except Exception:
        pass
    yield


@pytest.fixture(autouse=True)
def _reset_world_model_singleton() -> None:
    """Drop the cached WorldModel before and after every test."""
    import modules.world_model as wm

    wm._default_wm = None
    yield
    wm._default_wm = None


@pytest.fixture(autouse=True)
def _isolated_findings_ledger(tmp_path, monkeypatch):
    """Point the durable findings ledger at a per-test directory.

    The findings sink resolves a repo-relative ``sessions/findings`` path,
    so a deterministically numbered task id (t0001) collides with a real
    engagement's rows and one test can observe, or poison, an earlier
    campaign's evidence (the terminal-fallback retest became unprovable
    after its own first run confirmed a row in ``t0001.jsonl``).
    """
    try:
        import modules.sinks.findings as findings_sink
    except Exception:
        yield
        return
    monkeypatch.setattr(findings_sink, "_BASE_DIR", tmp_path)
    yield


@pytest.fixture(autouse=True)
def _isolated_loop_state_db(tmp_path, monkeypatch):
    """Point the loop SQLite substrate at a per-test file.

    The lease store is a process-wide singleton over
    ``sessions/db/loop_state.db``; with deterministic task ids (t0001)
    two tests would otherwise collide on the same claim row and block
    each other. Each test gets its own database and a fresh singleton.
    """
    try:
        import modules.lazy_loop as loop
        from modules.loop import state_db
    except Exception:
        yield
        return
    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    monkeypatch.setattr(loop, "_TOKEN_POLICY", None)
    try:
        from modules.loop import event_store

        monkeypatch.setattr(event_store, "_shared", None)
        monkeypatch.setattr(event_store, "_schema_applied", set())
    except Exception:
        pass
    yield
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    monkeypatch.setattr(loop, "_TOKEN_POLICY", None)


@pytest.fixture(autouse=True)
def _isolated_sessions_root(tmp_path, monkeypatch):
    """Keep every sessions-root consumer inside the per-test temp tree."""
    root = tmp_path / "sessions"
    monkeypatch.setenv("LAZYOWN_SESSIONS_DIR", str(root))
    yield root


@pytest.fixture(autouse=True)
def _isolated_loop_audit(tmp_path, monkeypatch):
    """Keep loop audit timelines inside the test temp tree.

    Deterministic task ids (t0001...) otherwise append to the operator's real
    ``sessions/lazy/audit_t*.jsonl``; once those files grow, every model call
    reads the whole file during trim and the suite stalls for minutes.
    """
    try:
        import modules.loop_audit as loop_audit
    except Exception:
        yield
        return
    monkeypatch.setattr(loop_audit, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(loop_audit, "AUDIT_DIR", tmp_path / "lazy")
    yield


@pytest.fixture(autouse=True)
def _isolated_db_write_queue(tmp_path, monkeypatch):
    """Isolate the campaign database write queue per test.

    ``campaign_db`` is a default outcome sink, so any test firing the real
    bus would otherwise spawn the process-wide writer thread and write to
    the shared ``sessions/db/lazyown.db``. Each test gets a synchronous
    queue bound to a per-test database and the singleton is restored.
    """
    try:
        from modules import db_writer
        from modules.db import LazyOwnDB
    except Exception:
        yield
        return
    database = LazyOwnDB(str(tmp_path / "campaign.db"))
    queue = db_writer.DBWriteQueue(db_factory=lambda: database, synchronous=True)
    db_writer.set_write_queue(queue)
    yield
    db_writer.set_write_queue(None)


@pytest.fixture(autouse=True)
def _reset_guard_harness() -> None:
    """Give every test a fresh capacity ledger in the shared harness.

    The global harness is process-wide and its capacity envelope
    accumulates units across a long session; without a per-test reset a
    suite-wide run saturates the mission tier and unrelated guarded
    calls are refused (order-dependent failures).
    """
    try:
        from modules.guardrails.harness import reset_global_harness
    except Exception:
        yield
        return
    reset_global_harness()
    yield
    reset_global_harness()


@pytest.fixture(autouse=True)
def _offline_llm_for_loop_tests(request, monkeypatch):
    """Loop/lazy unit tests never reach live LLM backends.

    The loop's planner and goal decomposer call the configured chain;
    without this pin the suite would depend on whatever local ollama or
    gateway happens to answer, making tests slow and nondeterministic.
    Tests exercising the pool patch ``llm_factory.complete`` themselves.
    """
    raw = getattr(getattr(request.node, "module", None), "__name__", "") or ""
    name = raw.rsplit(".", 1)[-1]
    if not name.startswith(("test_loop", "test_lazy")):
        return
    try:
        import modules.llm_factory as factory
    except Exception:
        return

    def _offline(model, prompt, max_tokens=800):
        raise RuntimeError("llm backends disabled in unit tests")

    monkeypatch.setattr(factory, "complete", _offline)

    class _HealthyRegistry:
        """Health stub keeping every member available for the test."""

        def healthy(self, name: str) -> bool:
            return True

        def report_failure(self, name: str, reason: str = "") -> None:
            return None

        def report_success(self, name: str) -> None:
            return None

    try:
        import modules.llm_pool as pool_module

        monkeypatch.setattr(pool_module, "shared_registry", lambda: _HealthyRegistry())
    except Exception:
        pass

    try:
        import modules.lazy_loop as loop_module

        monkeypatch.setattr(loop_module, "COLD_BACKGROUND_ENABLED", False)
        monkeypatch.setattr(loop_module, "REPORTER_BACKGROUND_ENABLED", False)
    except Exception:
        pass

    try:
        import modules.lazy_agent as agent_module

        monkeypatch.setattr(agent_module, "resolve_agentic_model", lambda exclude=None: None)
    except Exception:
        pass

    try:
        import modules.loop_ai_bridge as bridge_module

        monkeypatch.setattr(bridge_module, "_stage", lambda name, default=True: False)
        monkeypatch.setattr(bridge_module, "_SINGLETONS", {})
    except Exception:
        pass

    try:
        import tempfile
        from pathlib import Path as _Path

        import modules.lazy_bridge as bridge

        sandbox = _Path(tempfile.mkdtemp(prefix="lazy-bridge-test-"))
        monkeypatch.setattr(bridge, "SESSIONS_DIR", sandbox)
        monkeypatch.setattr(bridge, "LAZY_DIR", sandbox)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _isolated_payload_scope(tmp_path, monkeypatch):
    """Keep ambient payload scope out of loop tests.

    ``LazyEngine.create_task`` seeds task scope from the operator payload;
    without isolation every engine-creating test inherits the checkout's
    real ``scope`` entries as assets and changes step composition. Tests
    that exercise the seeding patch ``core.config.load_payload`` themselves
    and win over this default.
    """
    try:
        import core.config as core_config
    except Exception:
        return
    real_load_payload = core_config.load_payload

    def _scoped_load_payload(*args, **kwargs):
        """Real payload only for explicit paths; empty for the ambient read.

        Tests that carry their own ``tmp_path`` file (core.config
        round-trips) must see their real content, while every ambient
        ``load_payload()`` consumer keeps the previous empty default so
        the operator checkout never leaks into loop tests.
        """
        if "path" in kwargs:
            return real_load_payload(**kwargs)
        if args:
            return real_load_payload(args[0], *args[1:])
        return {}

    monkeypatch.setattr(core_config, "load_payload", _scoped_load_payload)


@pytest.fixture(autouse=True)
def _no_browser_sync_wiring(monkeypatch):
    """Chain/loop tests never bind the recorder proxy or sync receiver.

    ``browser_sync.ensure_wiring`` is called from ``ChainRunner.run`` and
    the loop runner; it must stay inert under pytest, while tests that
    exercise the wiring patch ``modules.browser_sync.WIRING_ENABLED``
    themselves.
    """
    try:
        import modules.browser_sync as browser_sync
    except Exception:
        return
    monkeypatch.setattr(browser_sync, "WIRING_ENABLED", False)


@pytest.fixture(autouse=True)
def _isolated_cli_history(tmp_path, monkeypatch):
    """Never let a booted shell persist over the operator's cmd2 history.

    Every ``LazyOwnShell`` instance rewrites the shared persistent history
    file on exit; without isolation a test run would replace the
    operator's real history with the test's (near-empty) one.
    """
    monkeypatch.setenv("LZ_HISTORY_FILE", str(tmp_path / "LazyOwn_history.dat"))


_FD_SWEEP_THRESHOLD = 192


def _open_fd_count() -> int:
    """Return the number of open file descriptors, or 0 when unknown."""
    import os

    try:
        return len(os.listdir("/proc/self/fd"))
    except OSError:
        return 0


def _release_temporary_sqlite_handles(temp_root: str = "") -> int:
    """Close SQLite connections whose database files live under ``temp_root``.

    Args:
        temp_root: Directory that scopes the sweep; the process temporary
            directory is used when empty.

    Returns:
        Number of connections closed.
    """
    import gc
    import os
    import sqlite3
    import tempfile

    gc.collect()
    root = os.path.realpath(temp_root or tempfile.gettempdir())
    closed = 0
    for obj in gc.get_objects():
        try:
            if not isinstance(obj, sqlite3.Connection):
                continue
        except ReferenceError:
            continue
        try:
            rows = obj.execute("PRAGMA database_list").fetchall()
        except (sqlite3.Error, ReferenceError):
            continue
        files = [os.path.realpath(str(row[2])) for row in rows if row[2]]
        if not files or not all(path.startswith(root + os.sep) for path in files):
            continue
        try:
            obj.close()
            closed += 1
        except sqlite3.Error:
            continue
    return closed


def _pytest_temp_root(request) -> str:
    """Return the pytest temporary root for the current worker, if known."""
    try:
        return str(request.config._tmp_path_factory.getbasetemp())
    except Exception:
        return ""


@pytest.fixture(autouse=True)
def _bounded_sqlite_handles(request):
    """Bound descriptor growth from per-test SQLite stores.

    Every test gets a fresh ``tmp_path`` database and the thread-local
    connection caches of the loop, campaign and database stores keep each
    one open until garbage collection. Across ten thousand tests the
    process reaches the descriptor limit and pytest's own tmpdir cleanup
    then dies with ``EMFILE``. Once descriptors pass a small threshold,
    connections whose files live under pytest's temporary root are
    closed: their owning test already finished, so nothing live depends
    on them.

    Args:
        request: Pytest request handle used to locate the temporary root.
    """
    yield
    if _open_fd_count() >= _FD_SWEEP_THRESHOLD:
        _release_temporary_sqlite_handles(_pytest_temp_root(request))
