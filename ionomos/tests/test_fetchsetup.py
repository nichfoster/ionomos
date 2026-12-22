"""Automatic Windows Fetch setup, with local disks and a real FetchLoop (no Dropbox account)."""
from __future__ import annotations

import pytest
import yaml

from ionomos import atlas, config, configio, fetch, fetchsetup, health, names, service


@pytest.fixture
def pc(lab, monkeypatch):
    root = lab["root"] / "Dropbox (Team)"
    team = root / "Lab" / atlas.DATA_FOLDER
    team.mkdir(parents=True)
    monkeypatch.setattr(atlas, "dropbox_roots", lambda: [str(root)])
    monkeypatch.setattr(fetch, "_free_bytes", lambda _: 100 * 10**9)
    monkeypatch.setattr(fetchsetup, "archive_folders", lambda _: [])
    return lab["cfg_path"], team / names.FETCH_FOLDER


def test_setup_and_repair(pc, lab, monkeypatch):
    path, folder = pc
    before = path.read_bytes()
    live = config.LiveConfig(config.load(path))
    plan = fetchsetup.discover(path)
    assert plan.first and plan.folder == folder and not folder.exists()
    assert str(lab["general"]) in plan.permission()
    cfg = fetchsetup.configure(plan)
    assert cfg.fetch["min_free_gb"] == 40 and cfg.fetch["max_gb"] == 25
    assert cfg.fetch["sources"] == [str(lab["general"])]
    assert next((path.parent / configio.BACKUP_DIR).glob("*.yaml")).read_bytes() == before
    assert live.get().fetch == cfg.fetch
    loop = fetch.FetchLoop(live.get)
    monkeypatch.setattr(fetch, "STABLE_S", 0)
    monkeypatch.setattr(health, "is_locked", lambda _: True)
    monkeypatch.setattr(service, "install_task", lambda p: (p == path, "bad path"))
    monkeypatch.setattr(fetchsetup.time, "sleep", lambda _: loop.run_once())
    fetchsetup.activate(cfg)
    assert not list(fetch.copies_dir(folder).iterdir())
    assert "setup-" in (fetch.requests_dir(folder) / names.FETCH_STATUS_FILE).read_text(encoding="utf-8")
    fetch.copies_dir(folder).rmdir()
    again = fetchsetup.discover(path)
    assert not again.first
    saved = path.read_bytes()
    fetchsetup.configure(again)
    assert path.read_bytes() == saved and fetch.copies_dir(folder).is_dir()


def test_defaults_and_custom_settings(pc, lab):
    path, folder = pc
    data = configio.read_config(path)
    data["fetch"].update(sources=[str(lab["general"] / "Aman")], max_gb=3, min_free_gb=60)
    configio.write_config(path, data)
    data = configio.read_config(path)
    cfg = fetchsetup.configure(fetchsetup.discover(path))
    assert cfg.fetch["sources"] == data["fetch"]["sources"]
    assert cfg.fetch["max_gb"] == 3 and cfg.fetch["min_free_gb"] == 60
    assert cfg.fetch["folder"] == str(folder)
    assert configio.read_config(path)["methods"] == data["methods"]


def test_archive_folders(tmp_path, monkeypatch):
    (tmp_path / "other").mkdir()
    project = tmp_path / "runs"
    (project / "run").mkdir(parents=True)
    (project / "run" / "test.RAW").touch()
    assert fetchsetup.archive_folders(tmp_path) == [project]
    assert fetchsetup.archive_folders(tmp_path, 0) == []
    # Windows may return the same tick more than once. The deadline itself is already too late.
    ticks = iter([0, 1])
    monkeypatch.setattr(fetchsetup.time, "monotonic", lambda: next(ticks, 1))
    assert fetchsetup.archive_folders(tmp_path, 1) == []


@pytest.mark.parametrize("fault", ["space", "queued", "working", "changed", "missing", "backup", "corrupt"])
def test_failure_preserves_config(pc, fault, monkeypatch):
    path, folder = pc
    plan = fetchsetup.discover(path)
    if fault == "space":
        monkeypatch.setattr(fetch, "_free_bytes", lambda _: 1)
    if fault in ("queued", "working"):
        d = fetch.prepare(folder)
        if fault == "working":
            d = d / names.FETCH_WORKING_DIR
        (d / "waiting.txt").write_text("list")
    if fault == "changed":
        path.write_text("# another save\n" + path.read_text())
    if fault == "missing":
        folder.parent.rmdir()
    if fault == "backup":
        monkeypatch.setattr(configio, "backup_config", lambda _: None)
    if fault == "corrupt":
        path.write_text("paths: [")
    before = path.read_bytes()
    with pytest.raises((fetchsetup.SetupError, config.ConfigError)):
        fetchsetup.configure(fetchsetup.discover(path) if fault == "corrupt" else plan)
    assert before == path.read_bytes()


def test_ambiguous_or_missing_dropbox(pc, monkeypatch):
    path, folder = pc
    (folder.parents[2] / atlas.DATA_FOLDER).mkdir()
    with pytest.raises(fetchsetup.SetupError, match="Several"):
        fetchsetup.discover(path)
    monkeypatch.setattr(atlas, "dropbox_roots", lambda: [])
    with pytest.raises(fetchsetup.SetupError, match="sign in"):
        fetchsetup.discover(path)


def test_no_stale_success(pc, monkeypatch):
    path, folder = pc
    cfg = fetchsetup.configure(fetchsetup.discover(path))
    (fetch.requests_dir(folder) / names.FETCH_STATUS_FILE).write_text("old")
    stamps = iter([0, 1, 200])
    monkeypatch.setattr(fetchsetup.time, "monotonic", lambda: next(stamps))
    with pytest.raises(TimeoutError, match="did not answer"):
        fetchsetup.verify(cfg)


def test_task_failure(pc, monkeypatch):
    cfg = fetchsetup.configure(fetchsetup.discover(pc[0]))
    monkeypatch.setattr(service, "install_task", lambda _: (False, "denied"))
    with pytest.raises(fetchsetup.SetupError, match="denied"):
        fetchsetup.activate(cfg)
    monkeypatch.setattr(health, "is_locked", lambda _: False)
    monkeypatch.setattr(service, "run_task", lambda: (False, "cannot run"))
    with pytest.raises(fetchsetup.SetupError, match="cannot run"):
        fetchsetup._start(cfg.log_dir)


def test_preserve_yaml():
    for text in ["a: 1\nfetch: {}\nb: true\n", "a: 1\n...\n", "# test\na: 1\r\nfetch:\r\n  enabled: false\r\n"]:
        new = fetchsetup._updated(text, {"enabled": True})
        assert yaml.safe_load(new) == {**yaml.safe_load(text), "fetch": {"enabled": True}}


def test_raw_copies_only(pc, lab):
    path, folder = pc
    cfg = fetchsetup.configure(fetchsetup.discover(path))
    configio.write_config(path, configio.read_config(path))
    assert config.load(path).fetch["raw_only"]
    root = lab["general"]
    raw = root / "accepted.RAW"
    other = root / "notes.txt"
    raw.touch()
    other.touch()
    for name in (str(root), str(root / "*"), str(raw)):
        plan = fetch.plan(fetch.parse(f"copy {name}"), "test", folder, [root], cfg.fetch, now=10**10)
        assert not plan.problems and [i.src for i in plan.items] == [raw]
    plan = fetch.plan(fetch.parse(f"copy {other}"), "test", folder, [root], cfg.fetch, now=10**10)
    assert plan.problems and not plan.items


def test_first_install(pc, lab, monkeypatch):
    from ionomos import fragpipe

    path = lab["auto"] / "new.yaml"
    defaults = configio.defaults(str(lab["auto"]), str(lab["general"]))
    monkeypatch.setattr(configio, "defaults", lambda: defaults)
    monkeypatch.setattr(service, "DATA_CONFIG", str(path))
    monkeypatch.setattr(fragpipe, "detect_launcher", lambda: None)
    cfg = fetchsetup.configure(fetchsetup.discover(path))
    assert cfg.fetch["enabled"] and cfg.fetch["raw_only"]
