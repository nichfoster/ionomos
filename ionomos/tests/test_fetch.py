"""Fetch (fetch.py, D136): requests in a synced folder ask the PC to copy files there."""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
import yaml

from ionomos import configio, fetch, names
from ionomos.config import ConfigError, load


@pytest.fixture
def fx(lab):
    """The lab, a synced folder (with spaces, as Dropbox's are) and fetch on, reading users_root."""
    synced = lab["root"] / "Dropbox (Lab)" / "My data"
    synced.mkdir(parents=True)
    run = lab["general"] / "Sam" / "20261210_isoDTB_X"
    (run / "fragpipe").mkdir(parents=True)
    (run / "a_1.raw").write_bytes(b"A" * 1000)
    (run / "a_2.raw").write_bytes(b"B" * 2000)
    (run / "fragpipe" / "psm.tsv").write_text("x\ty\n")
    (lab["general"] / "Sam" / "QC").mkdir()
    for i in (1, 2):
        (lab["general"] / "Sam" / "QC" / f"hela_{i}.raw").write_bytes(bytes([i]) * 100)
    (lab["general"] / "Sam" / "QC" / "notes.txt").write_text("n")
    d = dict(lab["cfg_dict"], fetch={"enabled": True, "folder": str(synced), "min_free_gb": 0})
    lab["cfg_path"].write_text(yaml.safe_dump(d))
    cfg = load(lab["cfg_path"])
    return {**lab, "synced": synced, "run": run, "cfg": cfg, "s": fetch.settings(cfg),
            "rq": fetch.prepare(synced), "copies": synced / names.FETCH_COPIES_DIR}


def _drop(fx, name: str, text: str, age: float = 60) -> Path:
    p = fx["rq"] / name
    p.write_text(text, encoding="utf-8")
    t = time.time() - age
    os.utime(p, (t, t))
    return p


def _files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


# ------------------------------------------------------------------------------------------- settings --


def test_settings_default_off_and_checked():
    assert fetch.settings_from(None) == fetch.DEFAULTS | {"sources": []}
    assert fetch.settings_from({"enabled": True, "folder": "C:\\Users\\me\\Dropbox\\My data",
                                "sources": "D:\\"})["sources"] == ["D:\\"]
    for bad, msg in (({"enabled": "yes"}, "true or false"), ({"folder": "relative\\x"}, "full folder path"),
                     ({"sources": ["data"]}, "full folder paths"), ({"max_gb": 0}, "from 1"),
                     ({"poll_seconds": 600}, "from 5 to 60"), ({"delete": True}, "unknown setting"), ([], "mapping")):
        with pytest.raises(fetch.FetchError, match=msg):
            fetch.settings_from(bad)


def test_the_config_loads_and_writes_the_block(fx):
    assert fx["cfg"].fetch["enabled"] is True and fx["cfg"].fetch["folder"] == str(fx["synced"])
    text = configio.dump_config(configio.read_config(fx["cfg_path"]))
    assert "fetch:" in text and str(fx["synced"]) in text
    fx["cfg_path"].write_text(text)
    assert load(fx["cfg_path"]).fetch == fx["cfg"].fetch  # a Save keeps it
    d = yaml.safe_load(fx["cfg_path"].read_text())
    d["fetch"]["sources"] = ["not/absolute"]
    fx["cfg_path"].write_text(yaml.safe_dump(d))
    with pytest.raises(ConfigError, match="fetch.sources"):
        load(fx["cfg_path"])


def test_sources_default_to_users_root(fx):
    assert fetch.sources(fx["cfg"]) == [Path(fx["cfg"].users_root)]
    assert fetch.sources(fx["cfg"], dict(fx["s"], sources=["D:\\Data"])) == [Path("D:\\Data")]


# --------------------------------------------------------------------------------------- the requests --


@pytest.mark.parametrize("text, copy, lst, to", [
    ("copy:\n  - D:\\Sam\\x\n  - 'D:\\Sam\\y z'\nto: dec\n", ["D:\\Sam\\x", "D:\\Sam\\y z"], [], "dec"),
    ("copy D:\\Sam\\x\nD:\\Sam\\y\nlist D:\\Sam\n", ["D:\\Sam\\x", "D:\\Sam\\y"], ["D:\\Sam"], ""),
    ('\ufeff# a note\n"D:\\Sam\\with space\\a.raw"\n', ["D:\\Sam\\with space\\a.raw"], [], ""),  # Copy as path
    ("COPY: [D:\\a, D:\\b]   # two\n", ["D:\\a", "D:\\b"], [], ""),
    ("list:\n  - D:\\Sam\ndepth: 2\n", [], ["D:\\Sam"], ""),
    ("D:\\Sam\\x.raw\n", ["D:\\Sam\\x.raw"], [], ""),
])
def test_parse_both_forms(text, copy, lst, to):
    r = fetch.parse(text)
    assert (r.copy, r.list, r.to) == (copy, lst, to)


def test_parse_refuses_what_it_does_not_understand():
    with pytest.raises(fetch.RequestError, match="delete"):
        fetch.parse("copy D:\\a\ndelete: D:\\Sam\n")
    with pytest.raises(fetch.RequestError, match="names nothing"):
        fetch.parse("# nothing\n\n")
    with pytest.raises(fetch.RequestError, match="depth"):
        fetch.parse("list D:\\a\ndepth: 9\n")
    assert fetch.parse("list\n").list_roots


@pytest.mark.parametrize("name", ["..", "a/../b", "C:\\x", "a:b", "a|b", "x."])
def test_to_must_stay_under_the_copies_folder(name):
    with pytest.raises(fetch.RequestError):
        fetch.safe_subfolder(name)


def test_request_names():
    assert fetch.is_request("copy-raws.txt") and fetch.is_request("x.YAML")
    for n in ("STATUS.txt", "HOW-TO.txt", "x.txt.result.txt", "~x.txt", ".x.txt", "x.docx", "_x.txt"):
        assert not fetch.is_request(n), n
    assert fetch.default_subfolder("20261220-140312_copy raws.txt") == "copy raws"


# ------------------------------------------------------------------------------------------- the loop --


def test_a_request_copies_a_folder_and_a_pattern_verified(fx):
    general = fx["general"]
    _drop(fx, "copy-raws.txt", f"copy:\n  - {fx['run']}\n  - {general / 'Sam' / 'QC' / '*.raw'}\nto: december\n")
    (o,) = fetch.FetchLoop(lambda: fx["cfg"]).run_once()
    assert o.state == fetch.DONE, fetch.result_text(o)
    got = _files(fx["copies"] / "december")
    assert got == {"20261210_isoDTB_X/a_1.raw": b"A" * 1000, "20261210_isoDTB_X/a_2.raw": b"B" * 2000,
                   "20261210_isoDTB_X/fragpipe/psm.tsv": b"x\ty\n", "hela_1.raw": b"\x01" * 100,
                   "hela_2.raw": b"\x02" * 100}
    assert os.stat(fx["copies"] / "december" / "hela_1.raw").st_mtime_ns == \
        os.stat(general / "Sam" / "QC" / "hela_1.raw").st_mtime_ns
    done = sorted(p.name for p in (fx["rq"] / "done").iterdir())
    assert len(done) == 2 and done[0].endswith("_copy-raws.txt") and done[1] == done[0] + ".result.txt"
    result = (fx["rq"] / "done" / done[1]).read_text()
    assert result.startswith("Ionomos fetch: DONE\n") and "5 copied" in result
    assert not fetch.pending(fx["synced"]) and not list((fx["rq"] / "working").iterdir())
    assert (general / "Sam" / "QC" / "hela_1.raw").read_bytes() == b"\x01" * 100  # sources untouched
    assert (fx["rq"] / names.FETCH_STATUS_FILE).read_text().startswith("Ionomos on ")
    assert "copy" in (fx["rq"] / names.FETCH_HOWTO_FILE).read_text()


def test_nothing_is_overwritten_and_a_second_drop_copies_only_what_is_missing(fx):
    dest = fx["copies"] / "again" / "20261210_isoDTB_X"
    dest.mkdir(parents=True)
    (dest / "a_1.raw").write_bytes(b"A" * 1000)            # the same: kept
    (dest / "a_2.raw").write_bytes(b"someone else's")     # different: left, named
    before = os.stat(dest / "a_2.raw").st_mtime_ns
    _drop(fx, "again.txt", f"copy {fx['run']}\n")
    (o,) = fetch.FetchLoop(lambda: fx["cfg"]).run_once()
    assert o.state == fetch.DONE_WITH_PROBLEMS
    assert [i.dst.name for i in o.same] == ["a_1.raw"] and [i.dst.name for i in o.differ] == ["a_2.raw"]
    assert [i.dst.name for i, _ in o.copied] == ["psm.tsv"]
    assert (dest / "a_2.raw").read_bytes() == b"someone else's" and os.stat(dest / "a_2.raw").st_mtime_ns == before
    assert "NOT COPIED" in fetch.result_text(o)
    assert not list(dest.rglob("*.partial"))


def test_paths_outside_the_sources_are_refused_and_nothing_is_copied(fx):
    outside = fx["root"] / "elsewhere"
    outside.mkdir()
    (outside / "secret.txt").write_text("s")
    _drop(fx, "bad.txt", f"copy {fx['run']}\ncopy {outside / 'secret.txt'}\ncopy {fx['general'] / '..' / 'elsewhere'}\n")
    (o,) = fetch.FetchLoop(lambda: fx["cfg"]).run_once()
    assert o.state == fetch.NOT_DONE and len(o.problems) == 2
    assert not fx["copies"].exists() or not _files(fx["copies"])
    (res,) = (fx["rq"] / "not-done").glob("*.result.txt")
    assert "Nothing was copied" in res.read_text() and "not inside the folders" in res.read_text()


def test_the_synced_folder_and_links_are_left_out(fx):
    s = dict(fx["s"], sources=[str(fx["root"])])  # a source that holds the synced folder itself
    p = fetch.plan(fetch.parse(f"copy {fx['root']}\n"), "all.txt", fx["synced"], [fx["root"]], s)
    assert not p.problems
    assert not [i for i in p.items if "Dropbox (Lab)" in str(i.src)]
    assert any("synced folder itself" in x for x in p.skipped)
    if hasattr(os, "symlink"):
        try:
            os.symlink(fx["root"] / "Dropbox (Lab)", fx["run"] / "link")
        except OSError:
            return
        p = fetch.plan(fetch.parse(f"copy {fx['run']}\n"), "r.txt", fx["synced"], [fx["general"]], fx["s"])
        assert any("a link" in x for x in p.skipped) and not [i for i in p.items if "link" in i.src.parts]


def test_limits(fx):
    p = fetch.plan(fetch.parse(f"copy {fx['run']}\n"), "r.txt", fx["synced"], [fx["general"]],
                   dict(fx["s"], max_gb=1e-9))
    assert any("at most" in x for x in p.problems)
    p = fetch.plan(fetch.parse(f"copy {fx['run']}\n"), "r.txt", fx["synced"], [fx["general"]],
                   dict(fx["s"], min_free_gb=10 ** 7))
    assert any("free" in x for x in p.problems)
    p = fetch.plan(fetch.parse(f"copy {fx['general'] / 'Sam' / '*' / 'a_1.raw'}\ncopy {fx['run'] / 'a_1.raw'}\n"),
                   "r.txt", fx["synced"], [fx["general"]], fx["s"])
    assert not p.problems  # the same file twice is one copy
    (fx["general"] / "Sam" / "QC" / "a_1.raw").write_bytes(b"other")
    p = fetch.plan(fetch.parse(f"copy {fx['general'] / 'Sam' / '*' / 'a_1.raw'}\n"), "r.txt", fx["synced"],
                   [fx["general"]], fx["s"])
    assert any("would both be copied" in x for x in p.problems)


def test_a_listing_is_written_into_the_result(fx):
    _drop(fx, "what.txt", f"list {fx['general'] / 'Sam'}\ndepth 2\n")
    (o,) = fetch.FetchLoop(lambda: fx["cfg"]).run_once()
    assert o.state == fetch.DONE
    text = fetch.result_text(o)
    assert "20261210_isoDTB_X" + os.sep in text and "hela_1.raw" in text and "a_1.raw" in text
    _drop(fx, "roots.txt", "list\n")
    (o,) = fetch.FetchLoop(lambda: fx["cfg"]).run_once()
    assert str(fx["general"]) in o.listing[0]


def test_a_request_just_written_waits_and_a_working_one_is_resumed(fx):
    p = _drop(fx, "new.txt", f"copy {fx['run']}\n", age=0)
    loop = fetch.FetchLoop(lambda: fx["cfg"])
    assert loop.run_once() == [] and p.exists()
    assert fetch.ready(p, loop._seen, now=time.time() + fetch.STABLE_S + 1)
    # a request left in working\ by an Ionomos that stopped part way, with a .partial of its own
    w = fx["rq"] / "working" / "20261220-100000_half.txt"
    w.write_text(f"copy {fx['run'] / 'a_1.raw'}\n")
    (fx["copies"] / "half").mkdir(parents=True)
    (fx["copies"] / "half" / "a_1.raw.partial").write_bytes(b"A" * 10)
    outs = fetch.FetchLoop(lambda: fx["cfg"]).run_once()
    assert [o.state for o in outs] == [fetch.DONE]
    assert _files(fx["copies"] / "half") == {"a_1.raw": b"A" * 1000}


def test_a_stop_leaves_the_request_in_working(fx):
    import threading

    _drop(fx, "big.txt", f"copy {fx['run']}\n")
    stop = threading.Event()
    stop.set()
    loop = fetch.FetchLoop(lambda: fx["cfg"])
    w = fetch.claim(fx["rq"] / "big.txt")
    o = fetch.handle(w, fx["cfg"], stop=stop)
    assert o.state == fetch.IN_PROGRESS and w.exists() and "stopped" in fetch.result_text(o)
    assert loop.run_once()[0].state == fetch.DONE  # picked up again at the next start


def test_off_or_no_folder_does_nothing(fx):
    _drop(fx, "x.txt", f"copy {fx['run']}\n")
    off = load(fx["cfg_path"])
    off.fetch["enabled"] = False
    assert fetch.FetchLoop(lambda: off).run_once() == []
    assert (fx["rq"] / "x.txt").exists()


# ------------------------------------------------------------------------------------------ commands --


def test_the_commands(fx, capsys):
    from ionomos.cli import main

    cfg = ["--config", str(fx["cfg_path"])]
    assert main([*cfg, "fetch", "check"]) == 0
    assert "may read" in capsys.readouterr().out
    req = fx["root"] / "r.txt"
    req.write_text(f"copy {fx['run']}\n")
    assert main([*cfg, "fetch", "try", str(req)]) == 0
    assert "would copy 3 file(s)" in capsys.readouterr().out
    assert not fx["copies"].exists() or not _files(fx["copies"])  # try copies nothing
    req.write_text("copy C:\\not\\here\n")
    assert main([*cfg, "fetch", "try", str(req)]) == 1
    assert main([*cfg, "fetch", "try", str(fx["root"] / "missing.txt")]) == 2
    _drop(fx, "now.txt", f"copy {fx['run']}\n")
    assert main([*cfg, "fetch", "once"]) == 0
    assert "now.txt: DONE" in capsys.readouterr().out
    assert len(_files(fx["copies"] / "now")) == 3
    d = yaml.safe_load(fx["cfg_path"].read_text())
    d["fetch"]["enabled"] = False
    fx["cfg_path"].write_text(yaml.safe_dump(d))
    assert main([*cfg, "fetch", "once"]) == 2
    assert main([*cfg, "fetch", "check"]) == 0


def test_the_drive_sweep_never_searches_the_synced_folder(fx):
    from ionomos import atlas, atlassweep

    ex = atlassweep.exclusions(atlas.settings(fx["cfg"]), env={}, cfg=fx["cfg"])
    assert str(fx["synced"]) in ex
