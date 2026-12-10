from modules import apt_playbooks, external_assets, verb_catalog, verb_manifest


def _addon(path, name):
    path.write_text(
        f"name: {name}\ndescription: external addon\nenabled: true\ncategory: 03. Exploitation\n",
        encoding="utf-8",
    )


def test_addon_dirs_primary_first(monkeypatch, tmp_path):
    extra = tmp_path / "addons"
    extra.mkdir()
    monkeypatch.setenv("LAZYOWN_ADDON_DIRS", str(extra))
    monkeypatch.setattr(
        "modules.orchestrator_config.overlay_config",
        lambda: {"addon_dirs": [], "playbook_dirs": [], "verb_manifest_files": []},
    )
    monkeypatch.setattr(external_assets, "corpus_campaign_dirs", lambda child: [])
    dirs = external_assets.addon_dirs()
    assert dirs[0] == external_assets._PRIMARY_ADDONS
    assert extra in dirs
    assert len(dirs) == 2


def test_corpus_campaign_dirs(monkeypatch, tmp_path):
    root = tmp_path / "corpus"
    campaign = root / "derived" / "campaigns" / "c1"
    (campaign / "lazyaddons").mkdir(parents=True)
    monkeypatch.setattr("modules.reference_corpus.reference_root", lambda: root)
    assert external_assets.corpus_campaign_dirs("lazyaddons") == [campaign / "lazyaddons"]
    assert external_assets.corpus_campaign_dirs("playbooks") == []


def test_addon_dirs_deduplicate(monkeypatch, tmp_path):
    extra = tmp_path / "addons"
    extra.mkdir()
    monkeypatch.setenv("LAZYOWN_ADDON_DIRS", f"{extra}:{extra}")
    monkeypatch.setattr(
        "modules.orchestrator_config.overlay_config",
        lambda: {"addon_dirs": [str(extra)], "playbook_dirs": [], "verb_manifest_files": []},
    )
    dirs = external_assets.addon_dirs()
    assert dirs.count(extra) == 1


def test_verb_catalog_sees_external_addon(monkeypatch, tmp_path):
    extra = tmp_path / "addons"
    extra.mkdir()
    _addon(extra / "ext.yaml", "ext_addon")
    monkeypatch.setenv("LAZYOWN_ADDON_DIRS", str(extra))
    monkeypatch.setattr(
        "modules.orchestrator_config.overlay_config",
        lambda: {"addon_dirs": [], "playbook_dirs": [], "verb_manifest_files": []},
    )
    config = verb_catalog._default_config()
    assert extra in config.extra_addons_dirs
    discoveries = verb_catalog._addon_discoveries(config)
    assert "addon:ext_addon" in discoveries


def test_verb_manifest_merges_external(monkeypatch, tmp_path):
    extra = tmp_path / "extra_manifest.yaml"
    extra.write_text(
        "version: 1\nmanifests:\n  ext_verb:\n    version: 1\n    title: External\n"
        "    phase: recon\n    description: external verb\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("LAZYOWN_VERB_MANIFESTS", str(extra))
    monkeypatch.setattr(
        "modules.orchestrator_config.overlay_config",
        lambda: {"addon_dirs": [], "playbook_dirs": [], "verb_manifest_files": []},
    )
    verb_manifest._CACHE.update({"at": 0.0, "path": None, "manifests": None})
    loaded = verb_manifest.manifests()
    assert "ext_verb" in loaded
    assert "lazynmap" in loaded


def test_apt_playbook_engine_loads_external(monkeypatch, tmp_path):
    extra = tmp_path / "playbooks"
    extra.mkdir()
    (extra / "apt_ext.yaml").write_text(
        "apt_name: ext\nphases:\n  - name: recon\n    technique_id: T1046\n", encoding="utf-8"
    )
    monkeypatch.setenv("LAZYOWN_PLAYBOOK_DIRS", str(extra))
    monkeypatch.setattr(
        "modules.orchestrator_config.overlay_config",
        lambda: {"addon_dirs": [], "playbook_dirs": [], "verb_manifest_files": []},
    )
    engine = apt_playbooks.AptPlaybookEngine()
    assert engine.get("ext") is not None
