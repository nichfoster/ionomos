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
    (run / "fragpipe" / "psm.tsv").write_bytes(b"x\ty\n")
    (lab["general"] / "Sam" / "QC").mkdir()
    for i in (1, 2):
        (lab["general"] / "Sam" / "QC" / f"hela_{i}.raw").write_bytes(bytes([i]) * 100)
    (lab["general"] / "Sam" / "QC" / "notes.txt").write_text("n")
    _age(lab["general"] / "Sam", 3600)  # finished runs: not changed for an hour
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


def _age(root: Path, secs: float) -> None:
    t = time.time() - secs
    for p in [root, *root.rglob("*")]:
        os.utime(p, (t, t))


def _files(root: Path, sums: bool = False) -> dict[str, bytes]:
    """The files under root; the SHA256SUMS_ lists only when asked."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and (sums or not p.name.startswith("SHA256SUMS_"))}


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


# ------------------------------------------------------------------------ narrowing, find, cancel, sums --


def test_parse_the_new_words():
    r = fetch.parse("copy D:\\Sam\nonly: [*.raw, *.tsv]\nskip:\n  - fragpipe\n  - '*.mzBIN'\nsince: 3 days\n")
    assert (r.only, r.skip, r.since_text) == (["*.raw", "*.tsv"], ["fragpipe", "*.mzBIN"], "3 days")
    assert abs(r.since - (time.time() - 3 * 86400)) < 5
    r = fetch.parse("find isoDTB\nfind: [*_QC_*.raw]\nsince yesterday\n")
    assert r.find == ["isoDTB", "*_QC_*.raw"] and not r.copy
    assert fetch.parse("copy \u201cD:\\Sam\\with space\u201d\n").copy == ["D:\\Sam\\with space"]  # a phone's quotes
    for text, msg in (("copy D:\\a\nonly D:\\a\\*.raw\n", "is a path"), ("only *.raw\nfind x\n", "narrow a copy"),
                      ("list D:\\a\nsince 2 days\n", "neither"), ("copy D:\\a\nsince: soon\n", "isn't a time"),
                      ("copy D:\\a\nsince:\n  - today\n", "one time")):
        with pytest.raises(fetch.RequestError, match=msg):
            fetch.parse(text)


@pytest.mark.parametrize("text, back_s", [("12 hours", 12 * 3600), ("2 weeks", 14 * 86400), ("1 day ago", 86400),
                                          ("3d", 3 * 86400)])
def test_since_relative(text, back_s):
    now = fetch.datetime(2026, 12, 20, 15, 0)
    assert fetch.parse_since(text, now) == now.timestamp() - back_s


def test_since_dates_and_days():
    now = fetch.datetime(2026, 12, 20, 15, 0)
    assert fetch.parse_since("today", now) == fetch.datetime(2026, 12, 20).timestamp()
    assert fetch.parse_since("Yesterday", now) == fetch.datetime(2026, 12, 19).timestamp()
    assert fetch.parse_since("2026-12-01", now) == fetch.datetime(2026, 12, 1).timestamp()
    assert fetch.parse_since("2026-12-01 14:30", now) == fetch.datetime(2026, 12, 1, 14, 30).timestamp()


def test_only_skip_and_since_narrow_a_copy(fx):
    run = fx["run"]
    _drop(fx, "raws.txt", f"copy {run}\nonly *.RAW\n")              # names are matched without case
    (o,) = fetch.FetchLoop(lambda: fx["cfg"]).run_once()
    assert o.state == fetch.DONE and sorted(_files(fx["copies"] / "raws")) == \
        ["20261210_isoDTB_X/a_1.raw", "20261210_isoDTB_X/a_2.raw"]
    assert o.filtered == 1 and "only *.RAW" in fetch.result_text(o)
    _drop(fx, "nofp.txt", f"copy {run}\nskip fragpipe\n")           # a folder named in skip is not gone into
    (o,) = fetch.FetchLoop(lambda: fx["cfg"]).run_once()
    assert sorted(_files(fx["copies"] / "nofp")) == ["20261210_isoDTB_X/a_1.raw", "20261210_isoDTB_X/a_2.raw"]
    old = time.time() - 10 * 86400
    os.utime(run / "a_1.raw", (old, old))
    _drop(fx, "recent.txt", f"copy {run}\nsince 2 days\n")
    (o,) = fetch.FetchLoop(lambda: fx["cfg"]).run_once()
    assert sorted(_files(fx["copies"] / "recent")) == ["20261210_isoDTB_X/a_2.raw", "20261210_isoDTB_X/fragpipe/psm.tsv"]
    # a pattern's matches are narrowed; a file named outright is copied as asked
    _drop(fx, "named.txt", f"copy {run / 'a_1.raw'}\ncopy {fx['general'] / 'Sam' / 'QC' / '*'}\nonly *.raw\n")
    (o,) = fetch.FetchLoop(lambda: fx["cfg"]).run_once()
    assert sorted(_files(fx["copies"] / "named")) == ["a_1.raw", "hela_1.raw", "hela_2.raw"]


def test_a_copy_that_finds_nothing_is_not_done(fx):
    _drop(fx, "none.txt", f"copy {fx['run']}\nonly *.d\n")
    (o,) = fetch.FetchLoop(lambda: fx["cfg"]).run_once()
    assert o.state == fetch.NOT_DONE and "found no file to copy (3 left out" in o.problems[0]


def test_a_file_still_being_written_is_not_copied_yet(fx):
    (fx["run"] / "a_2.raw").write_bytes(b"B" * 2500)  # the instrument still writing it
    _drop(fx, "live.txt", f"copy {fx['run']}\n")
    (o,) = fetch.FetchLoop(lambda: fx["cfg"]).run_once()
    assert o.state == fetch.DONE_WITH_PROBLEMS and [i.src.name for i in o.waiting] == ["a_2.raw"]
    assert "a_2.raw" not in str(_files(fx["copies"] / "live"))
    assert "NOT YET" in fetch.result_text(o) and "1 not yet" in fetch.result_text(o)
    _age(fx["run"], 3600)  # acquired; dropped again, only it is copied
    _drop(fx, "live.txt", f"copy {fx['run']}\n")
    (o,) = fetch.FetchLoop(lambda: fx["cfg"]).run_once()
    assert o.state == fetch.DONE and [i.dst.name for i, _ in o.copied] == ["a_2.raw"] and len(o.same) == 2


def test_deleting_the_request_from_working_cancels_it(fx):
    _drop(fx, "oops.txt", f"copy {fx['run']}\n")
    w = fetch.claim(fx["rq"] / "oops.txt")

    def delete_it(_msg):
        if w.exists():
            w.unlink()  # the person deletes it from working\ at home; the sync app deletes it on the PC

    o = fetch.handle(w, fx["cfg"], on_progress=delete_it)
    assert o.state == fetch.CANCELLED and len(o.copied) == 1 and o.left == 2
    (res,) = (fx["rq"] / "done").glob("*.result.txt")
    assert res.read_text().startswith("Ionomos fetch: CANCELLED") and "2 file(s)" in res.read_text()
    assert not list((fx["rq"] / "working").iterdir())


def test_the_checksum_list_checks_every_copy(fx):
    import hashlib

    _drop(fx, "sums.txt", f"copy {fx['run']}\nto: a b\n")
    (o,) = fetch.FetchLoop(lambda: fx["cfg"]).run_once()
    dest = fx["copies"] / "a b"
    assert o.sums is not None and o.sums.parent == dest and o.sums.name.startswith("SHA256SUMS_")
    lines = o.sums.read_text().splitlines()
    assert len(lines) == 3
    for line in lines:  # shasum -a 256 -c reads: <sha>  <path from this folder, with />
        sha, rel = line.split("  ", 1)
        assert hashlib.sha256((dest / rel).read_bytes()).hexdigest() == sha and "\\" not in rel
    assert "shasum -a 256 -c" in fetch.result_text(o)
    _drop(fx, "sums.txt", f"copy {fx['run']}\nto: a b\n")  # again: all already there, a second list
    (o2,) = fetch.FetchLoop(lambda: fx["cfg"]).run_once()
    assert len(o2.same) == 3 and o2.sums.read_text() == o.sums.read_text()  # the same list, kept


def test_find_by_name_across_the_sources(fx):
    (fx["synced"] / "hela_copy.raw").write_bytes(b"x")  # in the synced folder: never found
    s = dict(fx["s"], sources=[str(fx["root"])])
    cfg = fx["cfg"]
    cfg.fetch["sources"] = [str(fx["root"])]
    _drop(fx, "where.txt", "find hela\nfind *.tsv\n")
    (o,) = fetch.FetchLoop(lambda: cfg).run_once()
    assert o.state == fetch.DONE and not o.copied
    text = "\n".join(o.found)
    assert "hela_1.raw" in text and "hela_2.raw" in text and "psm.tsv" in text and "hela_copy" not in text
    assert o.found[0].endswith("3 found")
    found = fetch.find(["isodtb"], [fx["general"]], fx["synced"])  # a folder, without case
    assert found[0].endswith("1 found") and found[1].endswith("20261210_isoDTB_X" + os.sep)
    assert fetch.find(["hela"], [fx["general"]], fx["synced"], since=time.time())[0].endswith("0 found")
    assert s["sources"]


def test_find_stops_at_its_limits(fx, monkeypatch):
    monkeypatch.setattr(fetch, "FIND_MAX_RESULTS", 1)
    out = fetch.find(["*.raw"], [fx["general"]], fx["synced"])
    assert out[0].endswith("1 found") and "stopped at 1 matches" in out[-1]
    monkeypatch.setattr(fetch, "FIND_MAX_RESULTS", 500)
    ticks = iter(range(0, 10_000, 1000))
    out = fetch.find(["*.raw"], [fx["general"]], fx["synced"], clock=lambda: next(ticks))
    assert "stopped after" in out[-1]


def test_try_shows_what_is_narrowed_and_not_yet(fx, capsys):
    from ionomos.cli import main

    (fx["run"] / "a_2.raw").write_bytes(b"B")
    req = fx["root"] / "r.txt"
    req.write_text(f"copy {fx['run']}\nskip *.tsv\nfind hela\n")
    assert main(["--config", str(fx["cfg_path"]), "fetch", "try", str(req)]) == 0
    out = capsys.readouterr().out
    assert "would copy 1 file(s)" in out and "skip *.tsv: 1 left out" in out
    assert "not yet" in out and "hela_1.raw" in out
    assert not fx["copies"].exists() or not _files(fx["copies"], sums=True)


# --------------------------------------------------------------------- names with #, locks, room, status --


@pytest.mark.parametrize("line, path", [
    ("copy D:\\Sam\\run #2", "D:\\Sam\\run #2"),                # cut at the #, this would copy another folder
    ("- D:\\Sam\\run #2", "D:\\Sam\\run #2"),
    ("D:\\Sam\\run #2", "D:\\Sam\\run #2"),
    ('copy "D:\\Sam\\run # 2"', "D:\\Sam\\run # 2"),
    ('copy "D:\\Sam\\run # 2"  # the second', "D:\\Sam\\run # 2"),
    ("copy D:\\Sam\\run  # the first", "D:\\Sam\\run"),
    ("D:\\Sam\\run  # the first", "D:\\Sam\\run"),
])
def test_a_hash_in_a_name_is_not_a_note(line, path):
    assert fetch.parse(line).copy == [path]


def test_a_note_alone_after_a_keyword():
    assert fetch.parse("copy: # these\n  - D:\\Sam\\x\nto: a # here\n") == fetch.Request(copy=["D:\\Sam\\x"], to="a")


def _loop(fx):
    return fetch.FetchLoop(lambda: fx["cfg"])


def test_one_request_that_cannot_be_finished_does_not_strand_the_others(fx, monkeypatch):
    for n in ("a", "b", "c"):
        _drop(fx, f"{n}.txt", f"copy {fx['run']}\nto: {n}\n")
    real, calls = fetch._finish, []

    def once_broken(*a):
        calls.append(1)
        if len(calls) == 1:
            raise OSError(5, "the drive went away")
        return real(*a)

    monkeypatch.setattr(fetch, "_finish", once_broken)
    loop = _loop(fx)
    assert [o.state for o in loop.run_once()] == [fetch.DONE, fetch.DONE]
    assert [p.name[16:] for p in fetch.unfinished(fx["synced"])] == ["a.txt"]
    status = fx["rq"] / names.FETCH_STATUS_FILE
    assert "a.txt: [Errno 5] the drive went away; tried again 1 min after" in status.read_text(encoding="utf-8")
    assert loop.run_once() == []  # not at once: its copies would be read again every pass
    w, (_at, wait) = next(iter(loop._again.items()))
    assert wait == fetch.RETRY_FIRST_S
    loop._again[w] = (float("-inf"), wait)
    (o,) = loop.run_once()
    assert o.state == fetch.DONE and len(o.same) == 3 and not o.copied
    assert not fetch.unfinished(fx["synced"]) and not loop._again
    assert "not finished" not in status.read_text(encoding="utf-8")


def test_a_request_held_open_is_taken_on_a_later_pass(fx, monkeypatch):
    for n in ("a", "b"):
        _drop(fx, f"{n}.txt", f"copy {fx['run']}\nto: {n}\n")
    real = fetch.claim

    def held(p, now=None):
        if p.name == "a.txt":
            raise PermissionError(13, "in use")
        return real(p, now)

    loop = _loop(fx)
    monkeypatch.setattr(fetch, "claim", held)
    assert [o.request[16:] for o in loop.run_once()] == ["b.txt"]
    monkeypatch.setattr(fetch, "claim", real)
    assert [o.request[16:] for o in loop.run_once()] == ["a.txt"]


def test_a_result_the_sync_app_holds_open_still_lands_beside_its_request(fx, monkeypatch):
    monkeypatch.setattr(fetch, "LOCKED_WAITS_S", (0.0, 0.0))
    real, tries = fetch._move_new, []

    def held(src, dst):
        if src.name.endswith(fetch.RESULT_SUFFIX):
            tries.append(1)
            raise PermissionError(13, "in use")
        return real(src, dst)

    monkeypatch.setattr(fetch, "_move_new", held)
    _drop(fx, "a.txt", f"copy {fx['run']}\n")
    (o,) = _loop(fx).run_once()
    done = fx["rq"] / names.FETCH_DONE_DIR
    assert o.state == fetch.DONE and len(tries) == 3
    assert (done / (o.request + fetch.RESULT_SUFFIX)).read_text(encoding="utf-8").startswith("Ionomos fetch: DONE")


def test_a_changed_folder_has_its_unfinished_requests_done(fx):
    loop = _loop(fx)
    assert loop.run_once() == []
    other = fx["root"] / "Other sync"
    fetch.prepare(other)
    left = fetch.requests_dir(other) / names.FETCH_WORKING_DIR / "20261210-120000_a.txt"
    left.write_text(f"copy {fx['run']}\n", encoding="utf-8")
    fx["cfg"].fetch["folder"] = str(other)
    assert [o.state for o in loop.run_once()] == [fetch.DONE]


def test_room_is_only_needed_for_what_is_not_there_yet(fx, monkeypatch):
    s = dict(fx["s"], min_free_gb=1)
    req = fetch.parse(f"copy {fx['run']}\nto: a")
    monkeypatch.setattr(fetch, "_free_bytes", lambda p: int(1e9) + 1500)  # room for 1500 bytes; the run has 3004
    args = (req, "a.txt", fx["synced"], [fx["general"]], s)
    assert "would leave less than 1 GB" in fetch.plan(*args).problems[0]
    big = fx["copies"] / "a" / fx["run"].name / "a_2.raw"
    big.parent.mkdir(parents=True)
    big.write_bytes(b"B" * 2000)
    assert not fetch.plan(*args).problems


def test_status_is_kept_fresh_during_a_long_copy(fx, monkeypatch):
    monkeypatch.setattr(fetch, "STATUS_EVERY_S", 0.0)
    seen, real = [], fetch.copy_item

    def spy(it):
        seen.append((fx["rq"] / names.FETCH_STATUS_FILE).read_text(encoding="utf-8"))
        return real(it)

    monkeypatch.setattr(fetch, "copy_item", spy)
    _drop(fx, "a.txt", f"copy {fx['run']}\n")
    _loop(fx).run_once()
    assert "1 of 3 files" in seen[1] and "2 of 3 files" in seen[2]
