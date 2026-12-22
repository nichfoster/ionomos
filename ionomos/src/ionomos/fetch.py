"""
Fetch: copy files from this PC into a synced folder (Dropbox, OneDrive ...) when asked from somewhere else (D136,
docs/FETCH.md).

Someone away from the PC writes a small text file, a *request*, and drops it into `ionomos-requests\\` inside the
synced folder named by `fetch.folder`. The synced folder brings it to the PC; Ionomos reads it, copies what it names
into `ionomos-copies\\<request name>\\` beside it, and leaves the request in `ionomos-requests\\done\\` (or
`not-done\\`) with a `.result.txt` that says what happened. The synced folder takes the copies and the result back.

A request is data, never a program: it can say `copy`, `list` and `to`, nothing else, and nothing in it is run.
Only folders in `fetch.sources` (default: `paths.users_root`) can be copied or listed, and nothing there is
changed: they are only read. At the destination nothing is overwritten: a file already there with the same
content is kept as it is, one with a different content is named in the result and left. Every copy goes through
`<name>.partial`, is read back and compared (SHA-256) and only then takes its name (atlas._copy_verified).

    copy:
      - D:\\Sam\\20261210_isoDTB_X          a folder: copied whole, as copy-raws\\20261210_isoDTB_X\\...
      - D:\\Sam\\QC\\*.raw                  a pattern: every match
    to: december-runs                     optional: the folder under ionomos-copies (default: the request's name)
    list: D:\\Sam                         what is in a folder (newest first), written into the result
    find: isoDTB                         files and folders by name, anywhere in the sources, newest first
    only: *.raw                          of a folder or pattern, only files with these names
    skip: [*.mzBIN, *.pepXML]            ... and not these (a folder name here is not gone into)
    since: 7 days                        ... and only files changed since then (or a date: 2026-12-01)

One line per path also works (`copy D:\\Sam\\x`, or the path alone), so a request can be typed on a phone.
A file changed in the last SETTLE_S seconds (an instrument still acquiring it) is not copied but named in the
result as not yet; a request deleted from working\\ while it is copied stops (CANCELLED); each request leaves a
SHA256SUMS_<request>.txt beside its copies (`shasum -a 256 -c` on a Mac, from inside that folder).
"""
from __future__ import annotations

import fnmatch
import glob
import logging
import ntpath
import os
import re
import socket
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from ionomos import __version__, names

log = logging.getLogger("ionomos.fetch")

DEFAULTS = {"enabled": False, "raw_only": False, "folder": "", "sources": [], "max_gb": 200, "min_free_gb": 20, "poll_seconds": 30}
REQUEST_EXTS = (".txt", ".yaml", ".yml")
RESULT_SUFFIX = ".result.txt"
STABLE_S = 10.0             # a request unchanged this long (or written this long ago) is read
STATUS_EVERY_S = 600.0      # STATUS.txt is rewritten at most this often while nothing changes
PROGRESS_EVERY_S = 60.0     # the result of a request being copied is rewritten at most this often
MAX_FILES = 100_000         # files in one request
MAX_LIST_LINES = 5_000      # lines of one listing
MAX_DEPTH = 3               # deepest `depth:` a listing takes
SETTLE_S = 120.0            # a file changed this recently may still be being written: not copied yet
LOCKED_WAITS_S = (0.2, 0.5, 1.0, 2.0)  # a file another program has open: the waits between tries
RETRY_FIRST_S, RETRY_MAX_S = 60.0, 3600.0  # a request that could not be finished: the wait doubles up to this
FIND_MAX_RESULTS = 500      # matches one `find` reports
FIND_MAX_ENTRIES = 2_000_000  # names one request's `find` looks at
FIND_MAX_S = 120.0          # seconds one request's `find` may take
KEYWORDS = ("copy", "list", "to", "depth", "find", "only", "skip", "since")
SINGLE = ("to", "depth", "since")  # keywords that take one value
_BAD_NAME = re.compile(r'[<>:"|?*\\/\x00-\x1f]')

# what the result's first line says
DONE, DONE_WITH_PROBLEMS, NOT_DONE, IN_PROGRESS = "DONE", "DONE WITH PROBLEMS", "NOT DONE", "IN PROGRESS"
CANCELLED = "CANCELLED"


class FetchError(ValueError):
    """The `fetch:` block of config.yaml is wrong."""


class RequestError(ValueError):
    """A request can't be done as written; nothing of it was done."""


# ------------------------------------------------------------------------------------------- settings --


def _absolute(p: str) -> bool:
    return ntpath.isabs(p) and bool(ntpath.splitdrive(p)[0]) or os.path.isabs(p)


def settings_from(raw) -> dict:
    """The `fetch:` block of config.yaml, checked; {} / None = the defaults (off). `folder` has no default: it is a
    person's synced folder, and such paths have spaces (FragPipe never sees it, so spaces are fine)."""
    out = dict(DEFAULTS, sources=[])
    if raw is None:
        return out
    if not isinstance(raw, dict):
        raise FetchError(f"must be a mapping ({', '.join(DEFAULTS)})")
    bad = sorted(set(map(str, raw)) - set(DEFAULTS))
    if bad:
        raise FetchError(f"{bad[0]}: unknown setting (known: {', '.join(DEFAULTS)})")
    v = raw.get("enabled")
    if v is not None:
        if not isinstance(v, bool):
            raise FetchError("enabled must be true or false (without quotes)")
        out["enabled"] = v
    if "raw_only" in raw:
        if not isinstance(raw["raw_only"], bool):
            raise FetchError("raw_only must be true or false")
        out["raw_only"] = raw["raw_only"]
    v = raw.get("folder")
    if v is not None:
        if not isinstance(v, str):
            raise FetchError("folder must be a folder path, e.g. your Dropbox folder, 'C:\\Users\\<you>\\Dropbox\\"
                             "<your folder>' (in quotes)")
        v = v.strip()
        if v and not _absolute(v):
            raise FetchError(f"folder must be a full folder path (C:\\... or \\\\server\\share\\...), not {v!r}")
        out["folder"] = v
    v = raw.get("sources")
    if v is not None:
        if isinstance(v, str):
            v = [v]
        if not isinstance(v, (list, tuple)) or not all(isinstance(x, str) and x.strip() for x in v):
            raise FetchError("sources must be a list of folders, e.g. ['D:\\'] (in quotes)")
        bad_p = [x for x in v if not _absolute(x.strip())]
        if bad_p:
            raise FetchError(f"sources must hold full folder paths (C:\\... or \\\\server\\share\\...), not {bad_p[0]!r}")
        out["sources"] = [x.strip() for x in v]
    for k, lo, hi in (("max_gb", 1, 100_000), ("min_free_gb", 0, 100_000), ("poll_seconds", 5, 60)):
        v = raw.get(k)
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise FetchError(f"{k} must be a number from {lo} to {hi}")
        out[k] = float(v)
    return out


def settings(cfg) -> dict:
    """The checked settings of a loaded Config (or of anything with a `fetch` dict); the defaults when absent."""
    raw = getattr(cfg, "fetch", None)
    try:
        return settings_from(raw or None)
    except FetchError:
        return settings_from(None)


def sources(cfg, s: dict | None = None) -> list[Path]:
    """The folders a request may copy or list from: fetch.sources, else paths.users_root."""
    s = s or settings(cfg)
    if s["sources"]:
        return [Path(x) for x in s["sources"]]
    root = getattr(cfg, "users_root", None)
    return [Path(root)] if root else []


def requests_dir(folder: Path) -> Path:
    return Path(folder) / names.FETCH_REQUESTS_DIR


def copies_dir(folder: Path) -> Path:
    return Path(folder) / names.FETCH_COPIES_DIR


# ------------------------------------------------------------------------------------------ a request --


@dataclass
class Request:
    copy: list[str] = field(default_factory=list)
    find: list[str] = field(default_factory=list)
    only: list[str] = field(default_factory=list)
    skip: list[str] = field(default_factory=list)
    list: list[str] = field(default_factory=list)  # last of the lists: below it `list` is this field
    list_roots: bool = False    # `list` with no folder: the source folders themselves
    to: str = ""
    depth: int = 1
    since: float | None = None  # a POSIX time: only files changed at or after it
    since_text: str = ""

    def wants(self, name: str, mtime: float) -> bool:
        """Whether a file found in a folder or by a pattern passes only / skip / since."""
        low = name.lower()
        if self.only and not any(fnmatch.fnmatchcase(low, p.lower()) for p in self.only):
            return False
        if any(fnmatch.fnmatchcase(low, p.lower()) for p in self.skip):
            return False
        return self.since is None or mtime >= self.since

    def skips_dir(self, name: str) -> bool:
        low = name.lower()
        return any(fnmatch.fnmatchcase(low, p.lower()) for p in self.skip)

    @property
    def filtered(self) -> bool:
        return bool(self.only or self.skip or self.since is not None)


_QUOTES = {"'": "'", '"': '"', "\u201c": "\u201d", "\u2018": "\u2019", "\u201d": "\u201d", "\u2019": "\u2019"}


def _unquote(v: str) -> str:
    """Quotes around a value go, also a phone's curly ones."""
    v = v.strip()
    if len(v) >= 2 and v[0] in _QUOTES and v[-1] == _QUOTES[v[0]]:
        v = v[1:-1].strip()
    return v


_SINCE_REL = re.compile(r"^(\d+)\s*(h|hrs?|hours?|d|days?|w|wks?|weeks?)(\s+ago)?$", re.I)


def parse_since(v: str, now: datetime | None = None) -> float:
    """`since:` -> a POSIX time. `today`, `yesterday`, `N hours|days|weeks` (back from now, on the PC's clock),
    or a date `2026-12-01` / `2026-12-01 14:30` (the PC's time). RequestError otherwise."""
    now = now or datetime.now()
    t = " ".join(v.strip().lower().split())
    midnight = datetime(now.year, now.month, now.day)
    if t == "today":
        return midnight.timestamp()
    if t == "yesterday":
        return (midnight - timedelta(days=1)).timestamp()
    m = _SINCE_REL.match(t)
    if m:
        unit = {"h": 3600, "d": 86400, "w": 7 * 86400}[m.group(2)[0]]
        return now.timestamp() - int(m.group(1)) * unit
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M", "%Y%m%d"):
        try:
            return datetime.strptime(v.strip(), fmt).timestamp()
        except ValueError:
            pass
    raise RequestError(f"since: {v!r} isn't a time; write a date (2026-12-01), today, yesterday, or e.g. 3 days")


def _without_note(v: str) -> str:
    """The value without a note after it (` # like this`). A # is a note only with a space on both sides and outside
    quotes: `run #2` is a folder's name, and cutting it would ask for another folder, `run`."""
    v = v.strip()
    if v[:1] in _QUOTES:
        end = v.find(_QUOTES[v[0]], 1)
        if end > 0 and re.fullmatch(r"\s*(#.*)?", v[end + 1:]):
            return v[: end + 1]
    return re.sub(r"(^|\s+)#(\s.*)?$", "", v).strip()


def _values(rest: str) -> list[str]:
    rest = _without_note(rest)
    if not rest:
        return []
    if rest.startswith("[") and rest.endswith("]"):
        return [x for x in (_unquote(p) for p in rest[1:-1].split(",")) if x]
    return [_unquote(rest)]


def parse(text: str) -> Request:
    """A request's text -> Request. Two ways to write one, mixed freely:

        copy:                  copy D:\\Sam\\x          D:\\Sam\\x          (a path alone is a copy)
          - D:\\Sam\\x          list D:\\Sam
        to: december-runs      to december-runs

    Lines starting with # are notes. RequestError for anything else that looks like an instruction (`delete:`,
    `move ...:`): a request either is understood whole or is not done at all."""
    req = Request()
    if text.strip() == "ping":  # setup round trip, no directory listing or copy
        return req
    current = "copy"
    for n, raw in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("- ") or line == "-":
            vals = _values(line[1:])
            if current in SINGLE:
                raise RequestError(f"line {n}: {current} takes one value, not a list")
            getattr(req, current).extend(vals)
            continue
        m = re.match(r"^([A-Za-z]+)\s*(:|\s)\s*(.*)$", line) or re.match(r"^([A-Za-z]+)\s*(:?)\s*$", line)
        word = m.group(1).lower() if m else ""
        if m and word in KEYWORDS:
            current = word
            vals = _values(m.group(3) if m.lastindex and m.lastindex >= 3 else "")
            if word == "to":
                if len(vals) > 1:
                    raise RequestError(f"line {n}: to takes one folder name")
                req.to = vals[0] if vals else ""
            elif word == "depth":
                try:
                    req.depth = int(vals[0]) if vals else 1
                except ValueError:
                    raise RequestError(f"line {n}: depth must be a whole number from 1 to {MAX_DEPTH}") from None
                if not 1 <= req.depth <= MAX_DEPTH:
                    raise RequestError(f"line {n}: depth must be a whole number from 1 to {MAX_DEPTH}")
            elif word == "since":
                if len(vals) != 1:
                    raise RequestError(f"line {n}: since takes one time, e.g. since: 2026-12-01 or since: 3 days")
                try:
                    req.since = parse_since(vals[0])
                except RequestError as exc:
                    raise RequestError(f"line {n}: {exc}") from None
                req.since_text = vals[0]
            else:
                getattr(req, word).extend(vals)
                if word == "list" and not vals:
                    req.list_roots = True
            continue
        if m and m.group(2) == ":" and not re.match(r"^[A-Za-z]:[\\/]", line):
            raise RequestError(f"line {n}: {word!r} is not something a request can ask; only "
                               f"{', '.join(KEYWORDS)} are understood (nothing is ever deleted, moved or run)")
        getattr(req, current if current in ("copy", "list", "find", "only", "skip") else "copy").append(
            _unquote(_without_note(line)))
    if req.list:
        req.list_roots = False
    for word in ("only", "skip", "find"):
        for pat in getattr(req, word):
            if re.search(r"[\\/]", pat) or pat in (".", ".."):
                raise RequestError(f"{word}: {pat!r} is a path; {word} takes names or patterns (*.raw, fragpipe)")
    if (req.only or req.skip) and not req.copy:
        raise RequestError("only and skip narrow a copy; the request copies nothing")
    if req.since is not None and not (req.copy or req.find):
        raise RequestError("since narrows a copy or a find; the request has neither")
    if not (req.copy or req.list or req.list_roots or req.find):
        raise RequestError("the request names nothing to copy, list or find")
    return req


def safe_subfolder(name: str) -> str:
    """`to:` (or the request's name) as a folder under ionomos-copies: parts separated by / or \\, none empty, `.`,
    `..` or with a character Windows refuses. RequestError otherwise."""
    parts = [p.strip() for p in re.split(r"[\\/]", name.strip()) if p.strip()]
    if not parts:
        raise RequestError("to: names no folder")
    for p in parts:
        if p in (".", "..") or _BAD_NAME.search(p) or p.endswith(".") or len(p) > 120:
            raise RequestError(f"to: {name!r} can't be a folder under {names.FETCH_COPIES_DIR} (a part is "
                               f"{p!r}; letters, digits, spaces, - _ . only, no ..)")
    return "/".join(parts)


def default_subfolder(request_name: str) -> str:
    stem = request_name
    for ext in REQUEST_EXTS:
        if stem.lower().endswith(ext):
            stem = stem[: -len(ext)]
            break
    stem = re.sub(r"^\d{8}-\d{6}_", "", stem)  # the time stamp the request got in working/
    stem = _BAD_NAME.sub("_", stem).strip(" .") or "request"
    return stem[:120]


# ------------------------------------------------------------------------------------------- the plan --


def _key(p: str | Path) -> str:
    return os.path.normcase(os.path.realpath(os.fspath(p)))


def _within(path: str | Path, root: str | Path) -> bool:
    a, b = _key(path), _key(root)
    try:
        return os.path.commonpath([a, b]) == b
    except ValueError:  # another drive
        return False


def _expand(path: str) -> list[str]:
    if "*" in path or "?" in path:
        pattern = path.replace("[", "[[]")
        return sorted(glob.glob(pattern, recursive="**" in path))
    return [path] if os.path.lexists(path) else []


@dataclass
class Item:
    src: Path
    dst: Path        # under ionomos-copies
    size: int


@dataclass
class Plan:
    items: list[Item] = field(default_factory=list)
    listings: list[Path] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)   # each one stops the request before anything is copied
    skipped: list[str] = field(default_factory=list)    # links and the synced folder itself, left out of a folder
    waiting: list[Item] = field(default_factory=list)   # changed in the last SETTLE_S: maybe still being written
    filtered: int = 0                                   # files left out by only / skip / since
    dest: Path | None = None

    @property
    def total(self) -> int:
        return sum(i.size for i in self.items)


def _allowed(path: str, roots: list[Path], folder: Path) -> str | None:
    """Why `path` can't be read for a request, or None."""
    if not _absolute(path):
        return f"{path}: not a full path (start with the drive, D:\\...)"
    if not any(_within(path, r) for r in roots):
        return (f"{path}: not inside the folders this PC lets requests read ({', '.join(map(str, roots)) or 'none'}; "
                "fetch.sources on the PC)")
    if _within(path, folder):
        return f"{path}: is inside the synced folder itself; nothing there is copied"
    return None


def _walk(top: Path, folder: Path, plan: Plan, req: Request | None = None) -> list[tuple[Path, os.stat_result]]:
    """Every file under top that the request wants (only / skip / since), without following links; the synced
    folder left out, and folders named in `skip` not gone into."""
    out: list[tuple[Path, os.stat_result]] = []
    fk = _key(folder)
    for dirpath, dirnames, filenames in os.walk(top, followlinks=False):
        keep = []
        for d in dirnames:
            full = os.path.join(dirpath, d)
            if os.path.islink(full) or _is_reparse(full):
                plan.skipped.append(f"{full}: a link, not followed")
            elif _key(full) == fk or _within(full, folder):
                plan.skipped.append(f"{full}: the synced folder itself")
            elif req is not None and req.skips_dir(d):
                plan.filtered += 1
            else:
                keep.append(d)
        dirnames[:] = sorted(keep)
        for f in sorted(filenames):
            full = os.path.join(dirpath, f)
            if os.path.islink(full):
                plan.skipped.append(f"{full}: a link, not followed")
                continue
            try:
                st = os.stat(full)
            except OSError as exc:
                plan.skipped.append(f"{full}: can't be read ({exc.strerror or exc})")
                continue
            if req is not None and not req.wants(f, st.st_mtime):
                plan.filtered += 1
                continue
            out.append((Path(full), st))
            if len(out) > MAX_FILES:
                return out
    return out


def _is_reparse(path: str) -> bool:
    try:
        return bool(getattr(os.lstat(path), "st_file_attributes", 0) & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
    except OSError:
        return False


def plan(req: Request, request_name: str, folder: Path, roots: list[Path], s: dict,
         now: float | None = None) -> Plan:
    """What the request will copy and list. Every problem is collected; any problem means nothing is copied.
    A file changed in the last SETTLE_S seconds goes to `waiting`, not `items`: it may still be being written."""
    now = time.time() if now is None else now
    p = Plan()

    def add(src: Path, dst: Path, st: os.stat_result) -> None:
        if s.get("raw_only") and (src.suffix.lower() != ".raw" or ":" in src.name or _is_reparse(str(src))):
            p.filtered += 1
            return
        (p.waiting if now - st.st_mtime < SETTLE_S else p.items).append(Item(src, dst, st.st_size))

    try:
        sub = safe_subfolder(req.to) if req.to else default_subfolder(request_name)
    except RequestError as exc:
        p.problems.append(str(exc))
        return p
    p.dest = copies_dir(folder).joinpath(*sub.split("/"))
    if not roots:
        p.problems.append("this PC has no folders requests may read (fetch.sources, or paths.users_root)")
        return p
    for path in req.copy:
        why = _allowed(path, roots, folder)
        if why:
            p.problems.append(why)
            continue
        found = _expand(path)
        if not found:
            p.problems.append(f"{path}: not found on this PC")
            continue
        for m in found:
            why = _allowed(m, roots, folder)
            if why:
                p.problems.append(why)
            elif os.path.islink(m):
                p.skipped.append(f"{m}: a link, not followed")
            elif os.path.isdir(m):
                base = Path(m)
                for f, st in _walk(base, folder, p, req):
                    add(f, p.dest / base.name / f.relative_to(base), st)
            else:
                st = os.stat(m)
                if m != path and not req.wants(os.path.basename(m), st.st_mtime):
                    p.filtered += 1  # a pattern's match; a file named outright is copied as asked
                    continue
                add(Path(m), p.dest / Path(m).name, st)
    for path in req.list:
        why = _allowed(path, roots, folder)
        if why:
            p.problems.append(why)
        elif not os.path.isdir(path):
            p.problems.append(f"{path}: not a folder on this PC")
        else:
            p.listings.append(Path(path))
    if req.list_roots:
        p.listings.extend(roots)
    if req.copy and not p.problems and not (p.items or p.waiting):
        p.problems.append("found no eligible .raw files (fetch.raw_only)" if s.get("raw_only") else "found no file to copy" + (f" ({p.filtered:,} left out by only / skip / since)"
                                                     if req.filtered else " (the folders are empty)"))
    if len(p.items) + len(p.waiting) > MAX_FILES:
        p.problems.append(f"more than {MAX_FILES:,} files; ask for fewer folders at a time")
    seen: dict[str, Path] = {}
    for it in p.items + p.waiting:  # two sources that would land on one name (a pattern over several folders)
        k = os.path.normcase(str(it.dst))
        if k in seen and seen[k] != it.src:
            p.problems.append(f"{seen[k]} and {it.src} would both be copied to {it.dst.relative_to(p.dest)}; "
                              "ask for them in two requests with different `to:`")
        seen[k] = it.src
    if p.total > s["max_gb"] * 1e9:
        p.problems.append(f"{_size(p.total)} asked for; one request copies at most {s['max_gb']:g} GB "
                          "(fetch.max_gb on the PC)")
    # a name already taken there is never written (the same file is kept, a different one left), so it needs no room:
    # a request dropped again after a full drive must not be refused for what it copied the first time
    need = sum(it.size for it in p.items if not _exists(it.dst))
    if need and not p.problems:
        free = _free_bytes(folder)
        if free is None and s.get("raw_only"):
            p.problems.append("cannot check space on the synced drive; check the drive and retry")
        if free is not None and free - need < s["min_free_gb"] * 1e9:
            p.problems.append(f"the synced folder's drive has {_size(free)} free; copying {_size(need)} would "
                              f"leave less than {s['min_free_gb']:g} GB (fetch.min_free_gb)")
    return p


def _exists(path: Path) -> bool:
    from ionomos.atlas import _fs

    return os.path.lexists(_fs(path))


def _free_bytes(path: Path) -> int | None:
    import shutil

    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def _size(n: float) -> str:
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} TB"


# -------------------------------------------------------------------------------------------- copying --


@dataclass
class Outcome:
    state: str = IN_PROGRESS
    request: str = ""
    started: datetime = field(default_factory=datetime.now)
    ended: datetime | None = None
    dest: Path | None = None
    copied: list[tuple[Item, str]] = field(default_factory=list)    # (item, sha256)
    same: list[Item] = field(default_factory=list)
    differ: list[Item] = field(default_factory=list)
    failed: list[tuple[Item, str]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    listing: list[str] = field(default_factory=list)
    found: list[str] = field(default_factory=list)
    waiting: list[Item] = field(default_factory=list)
    filtered: int = 0
    left: int = 0                  # files not reached because the request was cancelled
    sums: Path | None = None       # SHA256SUMS_<request>.txt beside the copies
    hashes: list[tuple[Item, str]] = field(default_factory=list)   # every file copied or already there, its SHA-256
    narrowed: str = ""             # only / skip / since, as the request said them
    total: int = 0

    @property
    def ok(self) -> bool:
        return self.state == DONE


def _sha256(path: Path) -> str:
    from ionomos.atlas import _sha256 as sha

    return sha(path)


def copy_item(it: Item) -> tuple[str, str]:
    """('copied', sha) | ('same', sha) | ('differ', '') | ('failed', why). Never replaces a file at the
    destination."""
    from ionomos.atlas import _copy_verified, _fs

    try:
        if os.path.lexists(_fs(it.dst)):
            st = os.stat(_fs(it.dst))
            if st.st_size == os.stat(_fs(it.src)).st_size:
                sha = _sha256(it.dst)
                if sha == _sha256(it.src):
                    return "same", sha
            return "differ", ""
        os.makedirs(_fs(it.dst.parent), exist_ok=True)
        return "copied", _copy_verified(it.src, it.dst)
    except FileExistsError:
        return "differ", ""
    except OSError as exc:
        return "failed", str(exc)


def listing(folder: Path, depth: int, sync_folder: Path) -> list[str]:
    """What is in a folder, newest first, `depth` levels: a line per entry (date, size or 'folder', name)."""
    out: list[str] = [f"{folder}"]

    def walk(d: Path, level: int, indent: str) -> None:
        try:
            entries = list(os.scandir(d))
        except OSError as exc:
            out.append(f"{indent}(can't be read: {exc.strerror or exc})")
            return
        rows = []
        for e in entries:
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            rows.append((st.st_mtime, e, st))
        for mtime, e, st in sorted(rows, key=lambda r: (-r[0], r[1].name.lower())):
            if len(out) >= MAX_LIST_LINES:
                out.append(f"{indent}... (stopped at {MAX_LIST_LINES:,} lines)")
                return
            when = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
            is_dir = e.is_dir(follow_symlinks=False)
            if is_dir and _within(e.path, sync_folder):
                continue
            what = "folder" if is_dir else _size(st.st_size)
            out.append(f"{indent}{when}  {what:>10}  {e.name}{os.sep if is_dir else ''}")
            if is_dir and level < depth and not _is_reparse(e.path):
                walk(Path(e.path), level + 1, indent + "    ")

    walk(folder, 1, "  ")
    return out


def find(patterns: list[str], roots: list[Path], sync_folder: Path, since: float | None = None,
         clock=time.monotonic) -> list[str]:
    """Files and folders under the roots whose name matches a pattern (no * or ?: the name contains it), newest
    first, a line each (date, size or 'folder', full path). Links are not followed, the synced folder is left out,
    and it stops at FIND_MAX_RESULTS matches, FIND_MAX_ENTRIES names or FIND_MAX_S seconds, saying so."""
    pats = [p.lower() if any(c in p for c in "*?[") else f"*{p.lower()}*" for p in patterns]
    hits: dict[str, tuple[float, str]] = {}
    looked, t0, stopped = 0, clock(), ""
    # links are not followed, so a folder reached by walking is where its plain path says: compare those (realpath
    # on every folder of a whole drive would spend the time limit)
    sync = {os.path.normcase(os.path.abspath(x)) for x in (sync_folder, os.path.realpath(sync_folder))}

    def keep(d: str) -> bool:
        full = os.path.normcase(os.path.abspath(d))
        if full in sync or any(full.startswith(k.rstrip(os.sep) + os.sep) for k in sync):
            return False
        return not (os.path.islink(d) or _is_reparse(d))

    for root in roots:
        if stopped:
            break
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if keep(os.path.join(dirpath, d)))
            for name, is_dir in [(d, True) for d in dirnames] + [(f, False) for f in sorted(filenames)]:
                looked += 1
                low = name.lower()
                if not any(fnmatch.fnmatchcase(low, p) for p in pats):
                    continue
                full = os.path.join(dirpath, name)
                try:
                    st = os.lstat(full)
                except OSError:
                    continue
                if since is not None and st.st_mtime < since:
                    continue
                what = "folder" if is_dir else _size(st.st_size)
                line = f"  {datetime.fromtimestamp(st.st_mtime):%Y-%m-%d %H:%M}  {what:>10}  {full}{os.sep if is_dir else ''}"
                hits.setdefault(os.path.normcase(full), (st.st_mtime, line))
            if len(hits) >= FIND_MAX_RESULTS:
                stopped = f"stopped at {FIND_MAX_RESULTS} matches; ask with a narrower name"
            elif looked >= FIND_MAX_ENTRIES:
                stopped = f"stopped after looking at {FIND_MAX_ENTRIES:,} names; ask with since: or a narrower name"
            elif clock() - t0 > FIND_MAX_S:
                stopped = f"stopped after {FIND_MAX_S:g} seconds; ask with since: or a narrower name"
            if stopped:
                break
    rows = sorted(hits.values(), key=lambda r: (-r[0], r[1].lower()))[:FIND_MAX_RESULTS]
    head = f"find {', '.join(patterns)} in {', '.join(map(str, roots))}: {len(rows)} found"
    return [head] + [r[1] for r in rows] + ([f"  ... {stopped}"] if stopped else [])


def write_sums(o: Outcome, name: str) -> Path | None:
    """SHA256SUMS_<request>.txt in the copies' folder: a line per file copied or already there, as `shasum -a 256
    -c` reads it (paths from that folder, with /). Never over a different file of the same name."""
    rows = [(sha, it) for it, sha in o.hashes if sha]
    if not rows or o.dest is None:
        return None
    lines = []
    for sha, it in sorted(rows, key=lambda r: str(r[1].dst).lower()):
        try:
            rel = it.dst.relative_to(o.dest).as_posix()
        except ValueError:
            continue
        lines.append(f"{sha}  {rel}")
    data = ("\n".join(lines) + "\n").encode("utf-8")
    stem = Path(name).stem
    for n in range(1, 100):
        target = o.dest / (f"SHA256SUMS_{stem}.txt" if n == 1 else f"SHA256SUMS_{stem} ({n}).txt")
        try:
            if target.exists() and target.read_bytes() != data:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            _write(target, data.decode("utf-8"))
            return target
        except OSError as exc:
            log.warning("fetch %s: can't write %s: %s", name, target, exc)
            return None
    return None


def result_text(o: Outcome, host: str = "") -> str:
    host = host or socket.gethostname()
    L = [f"Ionomos fetch: {o.state}", ""]
    L.append(f"request:   {o.request}")
    L.append(f"read:      {o.started:%Y-%m-%d %H:%M:%S} on {host} (Ionomos {__version__})")
    if o.ended:
        secs = int((o.ended - o.started).total_seconds())
        L.append(f"finished:  {o.ended:%Y-%m-%d %H:%M:%S} ({secs // 60} min {secs % 60} s)")
    if o.dest is not None:
        L.append(f"copies in: {o.dest}")
    if o.narrowed:
        L.append(f"narrowed:  {o.narrowed} ({o.filtered:,} file(s) or folder(s) left out by it)")
    if o.copied or o.same or o.differ or o.failed or o.waiting or o.total:
        done_b = sum(i.size for i, _ in o.copied)
        L.append(f"summary:   {len(o.copied)} copied ({_size(done_b)}), {len(o.same)} already there, "
                 f"{len(o.differ)} not copied (a different file has the name), {len(o.failed)} failed, "
                 f"{len(o.waiting)} not yet (still being written); {_size(o.total)} asked for")
    if o.sums is not None:
        L.append(f"checksums: {o.sums.name} beside the copies (on a Mac, in that folder: shasum -a 256 -c "
                 f"'{o.sums.name}')")
    if o.state == CANCELLED:
        L += ["", f"The request was deleted from {names.FETCH_WORKING_DIR}, so copying stopped; {o.left} file(s) "
                  "were not reached. What was copied stays; drop the request again to go on."]
    if o.problems:
        L += ["", "Nothing was copied, because:"] + [f"  - {p}" for p in o.problems]
        L += ["", "Fix the request and drop it into ionomos-requests again."]

    def rel(it: Item) -> str:
        try:
            return str(it.dst.relative_to(o.dest)) if o.dest else str(it.dst)
        except ValueError:
            return str(it.dst)

    if o.failed:
        L += ["", "FAILED (drop the request again to try these again; what was copied is not copied twice)"]
        L += [f"  {it.src}  ->  {rel(it)}: {why}" for it, why in o.failed]
    if o.waiting:
        L += ["", f"NOT YET: changed in the last {SETTLE_S / 60:g} minutes, so maybe still being written (an "
                  "instrument acquiring it, a copy running); drop the request again later for these"]
        L += [f"  {it.src}" for it in o.waiting]
    if o.differ:
        L += ["", "NOT COPIED: a different file with this name is already there (it was left as it is; ask with "
                  "another `to:` to get both)"]
        L += [f"  {it.src}  ->  {rel(it)}" for it in o.differ]
    if o.copied:
        L += ["", "copied (SHA-256 checked)"]
        L += [f"  {it.src}  ->  {rel(it)}  ({_size(it.size)})" for it, _ in o.copied]
    if o.same:
        L += ["", "already there, the same file"]
        L += [f"  {it.src}  ->  {rel(it)}" for it in o.same]
    if o.skipped:
        L += ["", "left out"] + [f"  {x}" for x in o.skipped[:200]]
    if o.listing:
        L += ["", "listing (newest first)"] + o.listing
    if o.found:
        L += ["", "found (newest first)"] + o.found
    return "\n".join(L) + "\n"


# ------------------------------------------------------------------------------------- the requests --


def _stamp(now: datetime | None = None) -> str:
    return (now or datetime.now()).strftime("%Y%m%d-%H%M%S")


def is_request(name: str) -> bool:
    low = name.lower()
    return (low.endswith(REQUEST_EXTS) and not low.endswith(RESULT_SUFFIX) and not low.startswith((".", "~", "_"))
            and low not in (names.FETCH_STATUS_FILE.lower(), names.FETCH_HOWTO_FILE.lower()))


def ready(path: Path, seen: dict, now: float | None = None) -> bool:
    """A request is read once it is complete: written STABLE_S ago or more, or seen unchanged that long. A synced
    folder puts a file in place whole, so the first is the usual case; the second covers a file being typed into
    the folder on the PC itself."""
    now = time.time() if now is None else now
    try:
        st = path.stat()
    except OSError:
        seen.pop(path, None)
        return False
    sig = (st.st_size, st.st_mtime_ns)
    prev = seen.get(path)
    if prev is None or prev[0] != sig:
        seen[path] = (sig, now)
        prev = seen[path]
    return now - st.st_mtime >= STABLE_S or now - prev[1] >= STABLE_S


def _write(path: Path, text: str) -> None:
    from ionomos.atlas import _write_new_or_same

    _write_new_or_same(path, text.encode("utf-8"))


def _patient(fn, *args):
    """fn(*args), tried again for a few seconds while Windows says another program has the file open: a sync app
    opens each new file in its folder to upload it."""
    for wait in LOCKED_WAITS_S:
        try:
            return fn(*args)
        except PermissionError:
            time.sleep(wait)
    return fn(*args)


def _move_new(src: Path, dst: Path) -> Path:
    """Rename that never replaces; a (2), (3) ... name when the target exists."""
    from ionomos.atlas import _rename_new

    dst.parent.mkdir(parents=True, exist_ok=True)
    ext = RESULT_SUFFIX if dst.name.endswith(RESULT_SUFFIX) else os.path.splitext(dst.name)[1]
    stem = dst.name[: len(dst.name) - len(ext)] if ext else dst.name
    cand, n = dst, 1
    while True:
        try:
            _rename_new(src, cand)
            return cand
        except FileExistsError:
            n += 1
            cand = dst.with_name(f"{stem} ({n}){ext}")


HOWTO = """\
Ask the Ionomos PC for files: drop a request into this folder.

A request is a small text file (.txt or .yaml), e.g. copy-raws.txt:

    copy:
      - D:\\Sam\\20261210_isoDTB_X
      - D:\\Sam\\QC\\*.raw
    to: december-runs

or one line per path:

    copy D:\\Sam\\20261210_isoDTB_X
    D:\\Sam\\QC\\run1.raw

What a request can say
  copy PATH     a file, a folder (copied whole) or a pattern with * (every match)
  list PATH     what is in a folder on the PC, newest first, written into the result
  list          (alone) the folders this PC lets requests read
  depth N       how many levels a listing goes down (1 to 3; default 1)
  find NAME     files and folders whose name holds NAME (or matches a pattern like *_QC_*.raw), anywhere
                the PC lets requests read, newest first
  to NAME       the folder under ionomos-copies the copies go into (default: the request's name)
  only *.raw    of the folders and patterns copied, only files with these names (several: [*.raw, *.tsv])
  skip *.mzBIN  ... and not these; a folder named here is not gone into (skip: [fragpipe, *.d])
  since 3 days  ... and only files changed since then (today, yesterday, 12 hours, 2 weeks, 2026-12-01);
                with find, only what changed since then

For example, this week's raw files of one folder, without the search results:

    copy D:\\Sam
    only *.raw
    since 7 days

What happens
  - Within a minute or so the PC moves the request to ionomos-requests\\working, then to done\\ (or not-done\\)
    with a .result.txt beside it that says what was copied, what was already there and what failed.
  - The copies land in ionomos-copies\\<to or the request's name>\\.
  - Nothing on the PC is changed, moved or deleted: files are only read. Nothing here is overwritten: a file
    already there with the same content is kept; one with a different content is named in the result and left.
  - Only folders the PC allows (fetch.sources) can be copied or listed. Nothing in a request is ever run.
  - A request that fails part way can be dropped again: what was copied is not copied twice.
  - A file changed in the last two minutes (an instrument still acquiring it) is not copied yet; the result
    names it under NOT YET. Drop the request again later for it.
  - To stop a request, delete it from ionomos-requests\\working: copying stops after the file being copied,
    and the result says CANCELLED.
  - SHA256SUMS_<request>.txt beside the copies holds each file's checksum. On a Mac, in that folder:
    shasum -a 256 -c SHA256SUMS_<request>.txt
  - STATUS.txt says when the PC last looked here. If it is old, Ionomos is not running on the PC.
"""


def status_text(s: dict, roots: list[Path], busy: str = "", last: str = "", host: str = "",
                stuck: list[str] | None = None) -> str:
    host = host or socket.gethostname()
    lines = [f"Ionomos on {host} is watching this folder for requests (see {names.FETCH_HOWTO_FILE}).",
             f"last looked: {datetime.now():%Y-%m-%d %H:%M} (the PC's time; rewritten every "
             f"{int(STATUS_EVERY_S // 60)} minutes while it runs)",
             f"Ionomos:     {__version__}",
             f"may read:    {', '.join(map(str, roots)) or '(nothing: set fetch.sources on the PC)'}",
             f"limits:      {s['max_gb']:g} GB a request; stops before the drive has less than "
             f"{s['min_free_gb']:g} GB free",
             f"now:         {busy or 'waiting for a request'}"]
    if s.get("raw_only"):
        lines.append("copies:      .raw files only (list and find still show other names)")
    if last:
        lines.append(f"last:        {last}")
    lines += [f"not finished: {x}" for x in stuck or []]
    return "\n".join(lines) + "\n"


def prepare(folder: Path) -> Path:
    """ionomos-requests\\ and its subfolders, and the how-to (written once, never over an edited one)."""
    rq = requests_dir(folder)
    for sub in (names.FETCH_WORKING_DIR, names.FETCH_DONE_DIR, names.FETCH_NOT_DONE_DIR):
        (rq / sub).mkdir(parents=True, exist_ok=True)
    copies_dir(folder).mkdir(parents=True, exist_ok=True)
    howto = rq / names.FETCH_HOWTO_FILE
    if not howto.exists():
        _write(howto, HOWTO)
    return rq


def _narrowed(req: Request) -> str:
    parts = []
    if req.only:
        parts.append("only " + ", ".join(req.only))
    if req.skip:
        parts.append("skip " + ", ".join(req.skip))
    if req.since is not None:
        parts.append(f"since {req.since_text} ({datetime.fromtimestamp(req.since):%Y-%m-%d %H:%M})")
    return "; ".join(parts)


def handle(path: Path, cfg, s: dict | None = None, dry_run: bool = False, on_progress=None,
           stop: threading.Event | None = None) -> Outcome:
    """Do one request already in working\\ (or, dry_run, anywhere: then nothing is written or moved). Its result is
    written beside it while it runs; at the end both go to done\\ or not-done\\. Deleting the request from
    working\\ while it runs cancels it: copying stops after the file being copied."""
    s = s or settings(cfg)
    folder = Path(s["folder"])
    roots = sources(cfg, s)
    o = Outcome(request=path.name)
    result = path.with_name(path.name + RESULT_SUFFIX)
    req = None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        req = parse(text)
        p = plan(req, path.name, folder, roots, s)
    except RequestError as exc:
        o.problems = [str(exc)]
        p = None
    except OSError as exc:
        o.problems = [f"the request can't be read ({exc.strerror or exc})"]
        p = None
    if p is not None:
        o.dest, o.problems, o.skipped, o.total = p.dest, list(p.problems), list(p.skipped), p.total
        o.waiting, o.filtered, o.narrowed = list(p.waiting), p.filtered, _narrowed(req)
    if o.problems and not dry_run:
        o.state = NOT_DONE
        return _finish(path, result, o)
    if p is not None:
        for d in p.listings:
            o.listing += listing(d, req.depth, folder)
        if req.find:
            o.found = find(req.find, roots, folder, req.since)
    if dry_run:
        o.state = NOT_DONE if o.problems else IN_PROGRESS
        o.copied = [(it, "") for it in (p.items if p else [])]  # what would be copied
        return o
    last_write = time.monotonic()
    for i, it in enumerate(p.items):
        if stop is not None and stop.is_set():
            o.failed += [(x, "Ionomos stopped; the request goes on when it starts again") for x in p.items[i:]]
            break
        if not path.exists():
            o.state, o.left = CANCELLED, len(p.items) - i
            log.info("fetch %s: deleted from %s; cancelled with %d file(s) to go", path.name,
                     names.FETCH_WORKING_DIR, o.left)
            break
        what, extra = copy_item(it)
        if what == "copied":
            o.copied.append((it, extra))
            o.hashes.append((it, extra))
        elif what == "same":
            o.same.append(it)
            o.hashes.append((it, extra))
        elif what == "differ":
            o.differ.append(it)
        else:
            o.failed.append((it, extra))
            log.warning("fetch %s: %s not copied: %s", path.name, it.src, extra)
        if on_progress is not None:
            on_progress(f"{path.name}: {i + 1} of {len(p.items)} files")
        if time.monotonic() - last_write > PROGRESS_EVERY_S and path.exists():
            last_write = time.monotonic()
            try:
                _write(result, result_text(o))
            except OSError:
                pass
    o.sums = write_sums(o, path.name)
    if o.state != CANCELLED and stop is not None and stop.is_set() and o.failed:
        try:
            _write(result, result_text(o))
        except OSError:
            pass
        return o  # stays in working\\, done again at the next start
    if o.state != CANCELLED:
        o.state = DONE if not (o.failed or o.differ or o.waiting) else DONE_WITH_PROBLEMS
    return _finish(path, result, o)


def _finish(path: Path, result: Path, o: Outcome) -> Outcome:
    o.ended = datetime.now()
    rq = path.parent.parent if path.parent.name == names.FETCH_WORKING_DIR else path.parent
    where = rq / (names.FETCH_NOT_DONE_DIR if o.state == NOT_DONE else names.FETCH_DONE_DIR)
    text = result_text(o)
    _patient(_write, result, text)
    name = _patient(_move_new, path, where / path.name).name if path.exists() else path.name  # gone: cancelled
    try:
        _patient(_move_new, result, where / (name + RESULT_SUFFIX))
    except PermissionError as exc:  # the request is done and moved: its result must be beside it all the same
        log.warning("fetch %s: %s is held open (%s); its result is written again in %s", name, result, exc, where)
        _write(where / (name + RESULT_SUFFIX), text)
    log.info("fetch %s: %s (%d copied, %d already there, %d differ, %d failed, %d not yet)", path.name, o.state,
             len(o.copied), len(o.same), len(o.differ), len(o.failed), len(o.waiting))
    return o


def claim(path: Path, now: datetime | None = None) -> Path | None:
    """Move a request from ionomos-requests\\ into working\\ under a time-stamped name; None if another process took
    it first (the move is the claim)."""
    dst = path.parent / names.FETCH_WORKING_DIR / f"{_stamp(now)}_{path.name}"
    try:
        return _move_new(path, dst)
    except FileNotFoundError:
        return None


def pending(folder: Path) -> list[Path]:
    rq = requests_dir(folder)
    try:
        return sorted((p for p in rq.iterdir() if p.is_file() and is_request(p.name)), key=lambda p: p.name.lower())
    except OSError:
        return []


def unfinished(folder: Path) -> list[Path]:
    """Requests left in working\\ by an Ionomos that stopped part way."""
    wd = requests_dir(folder) / names.FETCH_WORKING_DIR
    try:
        return sorted(p for p in wd.iterdir() if p.is_file() and is_request(p.name))
    except OSError:
        return []


class FetchLoop:
    """The watcher's fetch thread (cli.cmd_run): every fetch.poll_seconds, each complete request in the synced
    folder is done, one at a time. Its own thread, so a big copy never holds up a search. Reads the config through
    `get_cfg` (LiveConfig.get), so turning fetch on or off counts without a restart."""

    def __init__(self, get_cfg, heartbeat=None):
        self.get_cfg = get_cfg
        self.heartbeat = heartbeat
        self._stop = threading.Event()
        self._seen: dict[Path, tuple] = {}
        self._resumed: Path | None = None      # the synced folder whose working\\ was looked through
        self._again: dict[Path, tuple[float, float]] = {}  # not finished: (when to try again, the wait before it)
        self._status_at = float("-inf")  # the first pass writes STATUS.txt whatever the uptime
        self._last = ""
        self._stuck: dict[Path, str] = {}  # what STATUS.txt says about each request of _again that failed

    def stop(self) -> None:
        self._stop.set()

    def _beat(self, what: str, force: bool = False) -> None:
        if self.heartbeat is not None:
            self.heartbeat.beat("fetch", what, force=force)

    def _status(self, s: dict, roots: list[Path], busy: str = "", force: bool = False) -> None:
        if not force and time.monotonic() - self._status_at < STATUS_EVERY_S:
            return
        self._status_at = time.monotonic()
        try:
            _write(requests_dir(Path(s["folder"])) / names.FETCH_STATUS_FILE,
                   status_text(s, roots, busy=busy, last=self._last, stuck=list(self._stuck.values())))
        except OSError as exc:
            log.warning("fetch: can't write %s: %s", names.FETCH_STATUS_FILE, exc)

    def run_once(self) -> list[Outcome]:
        cfg = self.get_cfg()
        s = settings(cfg)
        if not (s["enabled"] and s["folder"]):
            return []
        folder = Path(s["folder"])
        if not folder.is_dir():
            log.warning("fetch: the folder %s isn't there (fetch.folder); nothing read", folder)
            return []
        roots = sources(cfg, s)
        prepare(folder)
        if self._resumed != folder:  # the first pass, or fetch.folder was changed
            self._resumed = folder
            self._again = {p: (float("-inf"), 0.0) for p in unfinished(folder)}
            self._stuck = {}
        out: list[Outcome] = []
        for w in [p for p, (at, _wait) in self._again.items() if time.monotonic() >= at]:
            if self._stop.is_set():
                break
            if w.exists():
                self._do(w, cfg, s, roots, out)
            else:  # deleted from working\\ while it waited: cancelled
                self._again.pop(w)
                self._stuck.pop(w, None)
        # claimed one at a time, right before it is done: whatever goes wrong with one, the others are not left in
        # working\\, where only the next start would look
        for p in pending(folder):
            if self._stop.is_set():
                break
            if not ready(p, self._seen):
                continue
            try:
                got = claim(p)
            except OSError as exc:  # held open: still in ionomos-requests, so read on the next pass
                log.warning("fetch: can't take %s yet: %s", p.name, exc)
                continue
            self._seen.pop(p, None)
            if got is not None:
                self._do(got, cfg, s, roots, out)
        self._status(s, roots, force=bool(out))
        return out

    def _do(self, w: Path, cfg, s: dict, roots: list[Path], out: list[Outcome]) -> None:
        """One claimed request. When it can't be finished (the result can't be written, the drive went away), it
        stays in working\\ and is tried again later, and STATUS.txt says so; copies already made are kept."""
        def progress(m: str) -> None:
            self._beat(f"busy: {m}")
            self._status(s, roots, busy=f"copying for {m}")  # hours of copying must not look like a stopped PC

        self._beat(f"busy: {w.name}", force=True)
        self._status(s, roots, busy=f"copying for {w.name}", force=True)
        try:
            o = handle(w, cfg, s, on_progress=progress, stop=self._stop)
        except Exception as exc:  # noqa: BLE001 - one request must not stop the others
            wait = min(max(self._again.get(w, (0.0, 0.0))[1] * 2, RETRY_FIRST_S), RETRY_MAX_S)
            self._again[w] = (time.monotonic() + wait, wait)
            log.exception("fetch %s: not finished; tried again in %d min", w.name, round(wait / 60))
            self._stuck[w] = (f"{w.name}: {exc}; tried again {wait / 60:.0f} min after "
                              f"{datetime.now():%Y-%m-%d %H:%M}")
            self._status(s, roots, force=True)
            return
        self._again.pop(w, None)
        self._stuck.pop(w, None)
        self._last = f"{w.name}: {o.state} ({datetime.now():%Y-%m-%d %H:%M})"
        out.append(o)

    def run_forever(self) -> None:
        import sys

        from ionomos import service

        if getattr(sys, "frozen", False) and service.elevated():
            log.warning("Fetch paused: use the limited logon task or restart the watcher without administrator rights.")
            self._stop.wait()
            return
        log.info("fetch thread started")
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:  # noqa: BLE001 - the loop must survive anything
                log.exception("fetch pass failed; trying again later")
            self._beat("ok")
            s = settings(self.get_cfg())
            self._stop.wait(s["poll_seconds"])
        log.info("fetch thread stopped")


# ------------------------------------------------------------------------------------------------ CLI --


@dataclass
class Finding:
    ok: bool
    what: str
    fix: str = ""


def check(cfg, write_probe: bool = True) -> list[Finding]:
    s = settings(cfg)
    out: list[Finding] = []
    if not s["enabled"]:
        return [Finding(True, "fetch is off (fetch.enabled: false); nothing is read from a synced folder")]
    if not s["folder"]:
        return [Finding(False, "fetch is on but has no folder", "set fetch.folder to your synced folder")]
    folder = Path(s["folder"])
    if not folder.is_dir():
        return [Finding(False, f"the synced folder {folder} isn't there",
                        "is the Dropbox (or OneDrive) app signed in and syncing on this PC? Is the path right?")]
    out.append(Finding(True, f"synced folder: {folder}"))
    if write_probe:
        probe = folder / f".ionomos-fetch-probe-{os.getpid()}"
        try:
            probe.write_bytes(b"ok")
            probe.unlink()
            out.append(Finding(True, "it can be written"))
        except OSError as exc:
            out.append(Finding(False, f"it can't be written ({exc.strerror or exc})",
                               "give this Windows account write access to it"))
    out.append(Finding(True, f"requests are read from {requests_dir(folder)}; copies go to {copies_dir(folder)}"))
    roots = sources(cfg, s)
    if not roots:
        out.append(Finding(False, "no folder may be read", "set fetch.sources (or paths.users_root)"))
    for r in roots:
        if r.is_dir():
            out.append(Finding(True, f"may read: {r}"))
        else:
            out.append(Finding(False, f"may read {r}, but it isn't there", "fix fetch.sources"))
        if _within(folder, r):
            out.append(Finding(True, f"  (the synced folder is inside {r}; it is left out of every copy)"))
    free = _free_bytes(folder)
    if free is not None:
        low = free < s["min_free_gb"] * 1e9
        out.append(Finding(not low, f"free on the synced folder's drive: {_size(free)}",
                           f"nothing is copied while less than {s['min_free_gb']:g} GB is free (fetch.min_free_gb)"))
    return out


def run_cli(args) -> int:
    import sys

    from ionomos import cli

    cfg = cli._load(args, check_paths=False)
    s = settings(cfg)
    if args.fetch_cmd == "check":
        found = check(cfg, write_probe=not args.no_write)
        for f in found:
            print(f"{'✓' if f.ok else '✗'} {f.what}" + (f"\n    ↳ {f.fix}" if f.fix and not f.ok else ""))
        return 0 if all(f.ok for f in found) else 1
    if args.fetch_cmd == "try":
        path = Path(args.request)
        if not path.is_file():
            print(f"no file {path}", file=sys.stderr)
            return 2
        if not s["folder"]:
            print("fetch.folder isn't set; it is where copies would go", file=sys.stderr)
            return 2
        o = handle(path, cfg, s, dry_run=True)
        if o.problems:
            print(result_text(o), end="")
            return 1
        print(f"would copy {len(o.copied)} file(s), {_size(o.total)}, into {o.dest}")
        if o.narrowed:
            print(f"narrowed by {o.narrowed}: {o.filtered:,} left out")
        for it, _ in o.copied[:50]:
            print(f"  {it.src}  ->  {it.dst.relative_to(o.dest) if o.dest else it.dst}")
        if len(o.copied) > 50:
            print(f"  ... and {len(o.copied) - 50} more")
        for it in o.waiting:
            print(f"  not yet (changed in the last {SETTLE_S / 60:g} minutes): {it.src}")
        for line in o.listing + o.found:
            print(line)
        for x in o.skipped[:20]:
            print(f"  left out: {x}")
        return 0
    # once
    if not (s["enabled"] and s["folder"]):
        print("fetch is off or has no folder (fetch.enabled, fetch.folder); nothing was done", file=sys.stderr)
        return 2
    folder = Path(s["folder"])
    if not folder.is_dir():
        print(f"the synced folder {folder} isn't there; nothing was done", file=sys.stderr)
        return 2
    prepare(folder)
    outs = []
    waiting = []
    stuck = False
    for p in pending(folder):
        if not ready(p, {}):
            waiting.append(p.name)
            continue
        try:
            got = claim(p)
            if got is not None:
                outs.append(handle(got, cfg, s, on_progress=(lambda m: print(f"  {m}", end="\r")) if args.verbose
                                   else None))
        except OSError as exc:
            stuck = True
            print(f"{p.name}: not finished ({exc}); drop it again, or the watcher finishes it at its next start",
                  file=sys.stderr)
    for o in outs:
        print(f"{o.request}: {o.state} ({len(o.copied)} copied, {len(o.same)} already there, {len(o.differ)} differ, "
              f"{len(o.failed)} failed)")
    for w in waiting:
        print(f"{w}: arrived just now; it is read in a few seconds")
    if not outs and not waiting and not stuck:
        print(f"no requests in {requests_dir(folder)}")
    return 0 if all(o.ok for o in outs) and not stuck else 1


def add_parser(sub):
    """`ionomos fetch check | try FILE | once` (D136); exit codes as cli.py's table."""
    import argparse

    p = sub.add_parser("fetch", help="copy files from this PC into a synced folder (Dropbox ...) when a request "
                                     "file asks (docs/FETCH.md)",
                       description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    s = p.add_subparsers(dest="fetch_cmd", required=True)
    ck = s.add_parser("check", help="the synced folder set, there and writable, the folders requests may read "
                                    "(exit 0 all good or off, 1 a problem)")
    ck.add_argument("--no-write", action="store_true",
                    help="don't make and remove a small test file in the synced folder")
    tr = s.add_parser("try", help="read a request file and say what it would copy and list; copies, moves and "
                                  "writes nothing (exit 0 it would be done, 1 it would not, 2 no such file)")
    tr.add_argument("request", help="the request file (.txt or .yaml)")
    s.add_parser("once", help="do the requests waiting in the synced folder now, as the watcher does (exit 0 all "
                              "done, 1 one was not done or had problems, 2 fetch is off or has no folder)")
    p.set_defaults(fn=run_cli)
    return p
