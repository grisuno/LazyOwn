import json

from modules.loop import prior_overlay


class FakeTrainer:
    def __init__(self):
        self.cells = {}

    def encode_state(self, task_type, phase, recent_reward_ema=0.0):
        return f"{task_type}:{phase}"

    def seed_prior(self, state, action, value, source="prior"):
        if (state, action) in self.cells:
            return False
        self.cells[(state, action)] = (value, source)
        return True


def _write(root, name, data):
    path = root / "derived" / "priors" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_no_root_is_noop(monkeypatch):
    monkeypatch.setattr("modules.reference_corpus.reference_root", lambda: None)
    assert prior_overlay.load_tool_class_priors() == {}
    assert prior_overlay.load_crown_jewels() == {}
    assert prior_overlay.crown_jewels_context() == ""


def test_load_priors_and_seed(tmp_path):
    _write(tmp_path, "tool_class_yields.json", {"classes": {"recon": 1.0, "exploit": 0.0, "bad": "x"}})
    priors = prior_overlay.load_tool_class_priors(tmp_path)
    assert priors == {"recon": 1.0, "exploit": 0.0}
    trainer = FakeTrainer()
    assert prior_overlay.seed_qvalues(trainer, priors, weight=0.3) == 2
    assert prior_overlay.seed_qvalues(trainer, priors, weight=0.3) == 0
    state = "decision_quality:engage"
    assert trainer.cells[(state, "recon")] == (1.3, "prior")
    assert trainer.cells[(state, "exploit")] == (0.7, "prior")


def test_seed_never_overwrites_existing():
    class Existing(FakeTrainer):
        def seed_prior(self, state, action, value, source="prior"):
            return False

    assert prior_overlay.seed_qvalues(Existing(), {"recon": 1.0}) == 0


def test_qvalue_store_seed_provenance(tmp_path):
    from modules.rl_trainer import QValueStore

    store = QValueStore(path=tmp_path / "q.json")
    assert store.seed("s", "a", 1.2) is True
    assert store.seed("s", "a", 9.9) is False
    assert store.get("s", "a") == 1.2
    assert store.seeds()["s"]["a"] == "prior"
    store.set("s", "a", 2.0)
    assert "a" not in store.seeds().get("s", {})


def test_qvalue_env_override(monkeypatch, tmp_path):
    from modules.rl_trainer import qvalues_path

    monkeypatch.setenv("LAZYOWN_RL_QVALUES", str(tmp_path / "bench_q.json"))
    assert qvalues_path() == tmp_path / "bench_q.json"


def test_crown_jewels_writer_and_reader_agree_on_host_prefix(tmp_path):
    from modules import reference_graph

    ranking = [{"node": "host:10.0.0.10", "centrality": 0.75, "out_degree": 2, "in_degree": 1}]
    reference_graph.write_crown_jewels(ranking, tmp_path / "derived" / "priors" / "crown_jewels.json")
    scores = prior_overlay.load_crown_jewels(tmp_path)
    assert prior_overlay.crown_jewel_bonus("10.0.0.10", scores) == 0.75
    assert prior_overlay.crown_jewel_bonus("host:10.0.0.10", scores) == 0.75
    context = prior_overlay.crown_jewels_context(priors=scores)
    assert "10.0.0.10(0.75)" in context
    assert "host:10.0.0.10" not in context


def test_crown_jewels_and_ranking(tmp_path):
    _write(
        tmp_path,
        "crown_jewels.json",
        {"hosts": {"idp01": {"score": 0.9}, "fs01": 0.2}},
    )
    scores = prior_overlay.load_crown_jewels(tmp_path)
    assert scores == {"idp01": 0.9, "fs01": 0.2}
    assert prior_overlay.crown_jewel_bonus("idp01", scores) == 0.9
    assert prior_overlay.crown_jewel_bonus("unknown", scores) == 0.0
    ranked = prior_overlay.rank_pivots(
        [
            {"node": "fs01", "centrality": 0.5},
            {"node": "idp01", "centrality": 0.1},
        ],
        scores,
    )
    assert ranked[0]["node"] == "idp01"
    assert ranked[0]["prior_bonus"] == 0.9
    context = prior_overlay.crown_jewels_context(priors=scores)
    assert "idp01(0.90)" in context


def test_crown_jewels_ignore_non_finite_and_invalid_scores(tmp_path):
    _write(
        tmp_path,
        "crown_jewels.json",
        {"hosts": {"host:bad": float("nan"), "host:ok": 0.4, "host:text": "abc"}},
    )
    scores = prior_overlay.load_crown_jewels(tmp_path)
    assert "host:bad" not in scores
    assert "host:text" not in scores
    assert prior_overlay.crown_jewel_bonus("bad", scores) == 0.0
    assert prior_overlay.crown_jewel_bonus("ok", scores) == 0.4
    assert prior_overlay.crown_jewels_context(priors={"host:nan": float("nan"), "host:ok": 0.4}) == (
        "Crown jewels (prior): ok(0.40)"
    )
    assert prior_overlay.crown_jewels_context(priors={"host:nan": float("nan")}) == ""


def test_crown_jewel_bonus_takes_best_variant_over_negative():
    priors = {"host:x": 0.8, "x": -1.0}
    assert prior_overlay.crown_jewel_bonus("x", priors) == 0.8


def test_invalid_crown_jewel_entries_are_logged(tmp_path, caplog):
    import logging

    _write(tmp_path, "crown_jewels.json", {"hosts": {"host:bad": float("nan"), "host:text": "abc", "host:ok": 0.4}})
    with caplog.at_level(logging.WARNING, logger="modules.loop.prior_overlay"):
        scores = prior_overlay.load_crown_jewels(tmp_path)
    assert scores == {"host:ok": 0.4}
    assert "not finite" in caplog.text
    assert "not numeric" in caplog.text
