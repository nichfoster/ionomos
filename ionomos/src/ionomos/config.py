"""
Configuration loading and validation. Hand-edited YAML files (this one, experiment.yaml, learned aliases)
are read through `read_yaml_text`, which takes Notepad's "ANSI" as well as UTF-8 (D86).

    cfg = load("C:/Fragpipe_Auto/config.yaml")            # validates paths exist
    cfg = load(path, check_paths=False)                    # for dry-run / tests

Paths with spaces are an error on Windows (FragPipe rule on the real PC) and a
warning elsewhere (so a testbed can live under "~/Code Projects/").
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

import yaml

from ionomos import retired
from ionomos.naming import (
    DEFAULT_CONDITION_CODES,
    DEFAULT_DATE_FORMATS,
    DEFAULT_FILE_RULES,
    DEFAULT_FILE_TEMPLATES,
    DEFAULT_METHOD_ALIASES,
    FileRule,
    NamingError,
    analysis_method,
    check_date_formats,
    check_method_aliases,
    file_rule,
    method_kind,
)

log = logging.getLogger("ionomos.config")

# users_root subfolders that are never people: FragPipe copies, FASTA stores, Explorer's "New folder"
DEFAULT_USER_IGNORE = ("FragPipe*", "Fasta*", "New folder*", "~*")


class ConfigError(ValueError):
    """config.yaml is missing, malformed, or points at things that don't exist. `key` is the dotted key at fault
    when the raiser knows it; `load` puts the file and that key's line in front of the message (_located)."""

    def __init__(self, message: str = "", key: str | None = None):
        super().__init__(message)
        self.key = key


_SAVE_AS_UTF8 = "In Notepad: File > Save as, set Encoding to UTF-8, Save."


def _byte_at(data: bytes, i: int) -> str:
    line = data.count(b"\n", 0, i) + 1
    return f"byte 0x{data[i]:02X} on line {line}"


def parse_error(path: Path, exc: Exception) -> str:
    """One line for a YAML error in a hand-edited file: the line and column first (#136), then what the parser saw."""
    mark = getattr(exc, "context_mark", None) or getattr(exc, "problem_mark", None)  # where the construct began
    where = f"line {mark.line + 1}, column {mark.column + 1}" if mark is not None else "no line given"
    what = " ".join(f"{getattr(exc, 'context', None) or ''} {getattr(exc, 'problem', None) or ''}".split()) \
        or " ".join(str(exc).split())
    return f"could not parse {path}: {where}: {what}"


def read_yaml_text(path: str | Path, error: type[Exception] = ConfigError, warnings: list[str] | None = None) -> str:
    """Text of a hand-edited YAML file (config.yaml, experiment.yaml, learned aliases), D86. UTF-8, with or without
    a BOM; UTF-16 with its BOM (Notepad's "Unicode"). Anything else is read as cp1252, what Notepad saves as "ANSI"
    on the lab PC (an em dash is byte 0x97), with a warning naming the file: appended to `warnings`, else logged.
    A byte cp1252 doesn't have either raises `error` naming the byte, its line and how to save as UTF-8."""
    p = Path(path)
    data = p.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise error(f"{p} starts like UTF-16 but isn't: {exc.reason}. {_SAVE_AS_UTF8}") from None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        first = exc
    where = _byte_at(data, first.start)
    try:
        text = data.decode("cp1252")
    except UnicodeDecodeError as exc:
        raise error(f"{p} is not UTF-8 ({where}) and not Windows-1252 either ({_byte_at(data, exc.start)}). "
                    f"{_SAVE_AS_UTF8}") from None
    msg = (f"{p} is not UTF-8 ({where}); read it as Windows-1252, Notepad's \"ANSI\". Save it as UTF-8 to make "
           f"sure every character is read as meant. {_SAVE_AS_UTF8}")
    if warnings is None:
        log.warning("%s", msg)
    else:
        warnings.append(msg)
    return text


@dataclass(frozen=True)
class MethodConfig:
    key: str
    workflow: str
    fasta: str
    data_type: str  # DDA | DIA
    postprocess: tuple[str, ...]
    aliases: tuple[str, ...]
    extra: dict = field(default_factory=dict)  # method-specific knobs (e.g. isodtb_mod_mass)


@dataclass(frozen=True)
class Config:
    inbox: Path
    users_root: Path
    fragpipe_exe: Path
    workflow_dir: Path
    fasta_dir: Path
    database: Path
    log_dir: Path

    poll_seconds: float
    stable_seconds: float
    min_raw_files: int
    group_loose_files: bool

    auto_run: bool
    threads: int
    ram_gb: int
    timeout_minutes: int
    min_free_gb: float
    config_tools_folder: str
    config_diann: str

    methods: dict[str, MethodConfig]
    user_aliases: dict[str, list[str]]
    default_user: str  # "" => reject folders with no recognisable user
    learned_aliases_file: Path  # aliases the GUI was told to remember
    gui_enabled: bool
    gui_timeout_seconds: float  # 0 => wait forever for an answer
    config_path: Path
    analysis: dict = field(default_factory=dict)  # downstream settings (see downstream/analysis.py); "enabled" too
    user_ignore: tuple[str, ...] = DEFAULT_USER_IGNORE  # users_root subfolders that aren't people (glob patterns)
    warnings: tuple[str, ...] = ()
    unknown_keys: tuple[str, ...] = ()  # keys config.yaml holds that nothing reads (#137); also in warnings  # non-fatal path problems (FragPipe bits missing, etc.)
    retired_keys: tuple[str, ...] = ()  # keys renamed or taken away (retired.py, D133), each said; also in warnings
    gui_popups: bool = True  # pop-up windows for analysis decisions / failed searches (attention.py)
    review_drops: bool = True  # show every drop in the review window before it is filed (when a display exists)
    condition_codes: dict = field(default_factory=lambda: dict(DEFAULT_CONDITION_CODES))  # DIA X_D1 -> DMSO rep 1
    file_rules: dict[str, FileRule] = field(default_factory=lambda: dict(DEFAULT_FILE_RULES))  # naming.methods
    date_formats: tuple[str, ...] = DEFAULT_DATE_FORMATS  # naming.date_formats
    qc_trend: dict = field(default_factory=dict)  # instrument QC trending (qctrend.py, D45); {} = defaults
    notify: dict = field(default_factory=dict)  # messages on done / failed / held (notify.py, D58); {} = off
    assistant: dict = field(default_factory=dict)  # the local assistant (assistant/, D49 / D57); {} = off
    config_python: str = ""  # FragPipe's --config-python (the Python folder); "" = what FragPipe remembers (D59)
    library: dict = field(default_factory=dict)  # where `ionomos library scan` looks (library.py, D89); {} = defaults
    atlas: dict = field(default_factory=dict)  # the hand-off to the lab's cysteine atlas (atlas.py, D120); {} = off
    fetch: dict = field(default_factory=dict)  # copies asked for from a synced folder (fetch.py, D136); {} = off

    @property
    def method_aliases(self) -> dict[str, list[str]]:
        return {k: list(m.aliases) for k, m in self.methods.items()}

    def _engine(self, method: str) -> str:
        m = self.methods.get(method)
        return str(m.extra.get("engine") or "") if m else ""

    def kind(self, method: str) -> str:
        """What a method behaves as (naming.method_kind, D54): its engine's kind, its like: target, or its key."""
        return method_kind(method, self.file_rules, self._engine(method))

    def analysis_method(self, method: str) -> str:
        """What the analysis reads for a method (naming.analysis_method)."""
        return analysis_method(method, self.file_rules, self._engine(method))

    def known_users(self) -> list[str]:
        """Users = subfolders of users_root (a new user is just a new folder), minus not_users()."""
        return [u for u in _subfolders(self.users_root) if not_a_user(u, self.user_ignore) is None]

    def ignored_user_folders(self) -> dict[str, str]:
        """Subfolders of users_root that are not treated as people, with the reason."""
        out = {}
        for u in _subfolders(self.users_root):
            why = not_a_user(u, self.user_ignore)
            if why:
                out[u] = why
        return out


def _subfolders(root: Path) -> list[str]:
    try:
        return sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError:
        return []


def not_a_user(name: str, patterns: tuple[str, ...] = DEFAULT_USER_IGNORE) -> str | None:
    """Why a users_root subfolder isn't a person, or None if it is one."""
    import fnmatch

    if " " in name:
        return "has a space (FragPipe can't use such a path)"
    for pat in patterns:
        if fnmatch.fnmatch(name.lower(), pat.lower()):
            return f"matches users.ignore '{pat}'"
    return None


_REQUIRED_PATHS = ("inbox", "users_root", "fragpipe_exe", "workflow_dir", "fasta_dir", "database", "log_dir")


_EXAMPLE = "docs/ARCHITECTURE.md has a complete example, and the app's Save writes every key"


def _section(d: dict, section: str, what: str = "", where: str = "") -> dict:
    """A section of config.yaml as a dict: {} when absent or empty, ConfigError when it is something else.
    `where`: the dotted name of `d` itself when it is a section too (users -> users.aliases)."""
    sec = d.get(section)
    if sec is None:
        return {}
    if not isinstance(sec, dict):
        key = f"{where}.{section}" if where else section
        raise ConfigError(f"'{key}:' must be a mapping: settings indented under it, one 'key: value' per line"
                          + (f" ({what})" if what else "") + f", not {_kind(sec)}", key=key)
    return sec


def _kind(v) -> str:
    return {list: "a list", str: f"the text {v!r}", bool: f"{v}", int: f"the number {v}",
            float: f"the number {v}"}.get(type(v), type(v).__name__)


def _get(d: dict, section: str, key: str, default=None, required=False):
    if required and d.get(section) is None:
        raise ConfigError(f"missing section '{section}:'; add it ({_EXAMPLE})", key=section)
    sec = _section(d, section)
    if key not in sec:
        if required:
            raise ConfigError(f"missing '{section}.{key}': add '{key}:' under '{section}:' ({_EXAMPLE})",
                              key=section)
        return default
    return sec[key]


def _number(d: dict, section: str, key: str, default, kind=float, empty=None, positive: bool = False):
    """A number setting: int or float, never negative (`positive`: above 0), finite; empty = `empty` if given, else
    the default. A wrong value names the key and what it takes instead of int()'s bare ValueError."""
    import math

    v = _get(d, section, key, default)
    if v is None:
        v = default if empty is None else empty
    where = f"{section}.{key}"
    what = (f"a whole number, e.g. {default}" if kind is int else f"a number, e.g. {default}")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ConfigError(f"'{where}' must be {what}, not {_kind(v)}", key=where)
    if not math.isfinite(v) or v < 0 or (positive and v == 0):
        raise ConfigError(f"'{where}' must be {'above' if positive else 'at least'} 0, not {v}; e.g. {default}",
                          key=where)
    if kind is int and v != int(v):
        raise ConfigError(f"'{where}' must be {what}, not {v}", key=where)
    return kind(v)


def _flag(d: dict, section: str, key: str, default: bool) -> bool:
    """true / false (yes / no / on / off in YAML). A quoted 'false' is text, and bool('false') is True: refused."""
    v = _get(d, section, key, default)
    if v is None:
        return default
    if isinstance(v, bool) or (isinstance(v, int) and v in (0, 1)):
        return bool(v)
    raise ConfigError(f"'{section}.{key}' must be true or false (without quotes), not {_kind(v)}",
                      key=f"{section}.{key}")


def _texts(v, where: str) -> list[str]:
    """A list of names; one name alone is a list of one ("SK" is ['SK'], never ['S', 'K'])."""
    if v is None:
        return []
    if isinstance(v, (str, int, float)) and not isinstance(v, bool):
        return [str(v)] if str(v) else []
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v if x is not None]  # a blank one is left for the checks to name
    raise ConfigError(f"'{where}' must be a list of names, e.g. [SK, SKD], not {_kind(v)}", key=where)


_SPACE_WARNINGS: list[str] = []


def _path(section: str, key: str, value) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"'{section}.{key}' must be a folder or file path, e.g. C:/Fragpipe_Auto/inbox "
                          f"(forward slashes are fine), not {_kind(value) if value is not None else 'empty'}",
                          key=f"{section}.{key}")
    if " " in value:
        msg = (f"'{section}.{key}' contains a space ({value!r}); FragPipe cannot handle that: pick a folder whose "
               f"path has no spaces")
        if os.name == "nt":
            raise ConfigError(msg, key=f"{section}.{key}")
        _SPACE_WARNINGS.append(msg + " (tolerated off-Windows for testing)")
    return Path(value)


def load(path: str | Path, check_paths: bool = True) -> Config:
    """config.yaml, validated. Every ConfigError names the file and, when the key at fault is in it, its line:
    `C:/Fragpipe_Auto/config.yaml, line 14: 'watcher.poll_seconds' must be above 0, not 0; e.g. 10`."""
    try:
        return _load(path, check_paths)
    except ConfigError as exc:
        exc.args = (_located(Path(path), exc),)
        raise


# the sections of config.yaml, for finding the key a message is about (_key_in)
_SECTIONS = ("paths", "watcher", "fragpipe", "gui", "naming", "analysis", "qc_trend", "notify", "library", "assistant",
             "atlas", "fetch", "users", "methods")
_KEY_RE = re.compile(r"(?<![\w.])(" + "|".join(_SECTIONS) + r")((?:\.[^\s.:'\",()\[\]{}]+)*)")


def _key_in(message: str) -> str | None:
    """The dotted key a message names first ('methods.DIA.fasta', 'analysis.normalise'), or None."""
    m = re.match(r"(\w+): unknown [\w ]*?setting '([^']+)'", message)  # analysis: unknown analysis setting 'x'
    if m and m.group(1) in _SECTIONS:
        return f"{m.group(1)}.{m.group(2)}"
    m = _KEY_RE.search(message)
    return (m.group(1) + m.group(2)) if m else None


def key_line(path: Path, key: str) -> int | None:
    """1-based line of a dotted key in a YAML file (the deepest part of it that is there), or None."""
    try:
        node = yaml.compose(read_yaml_text(path, warnings=[]))
    except Exception:  # noqa: BLE001 - a file that doesn't parse has no lines to point at
        return None
    line = None
    for part in key.split("."):
        if not isinstance(node, yaml.MappingNode):
            break
        hit = next(((k, v) for k, v in node.value if isinstance(k, yaml.ScalarNode) and str(k.value) == part), None)
        if hit is None:
            break
        line, node = hit[0].start_mark.line + 1, hit[1]
    return line


def _located(p: Path, exc: ConfigError) -> str:
    """The message with the file in front, and the line of the key it is about."""
    msg = str(exc)
    if str(p) in msg:  # not found, could not parse, not UTF-8: these name the file already
        return msg
    if p.name.startswith("."):  # the app's probe of unsaved settings (.config.checking.yaml): not the person's file
        return msg
    if "\n  - " in msg:  # config problems: one per line, each with its own line
        head, *items = msg.split("\n  - ")
        out = []
        for it in items:
            k = _key_in(it.split(":", 1)[0])
            n = key_line(p, k) if k else None
            out.append(f"{it} (line {n})" if n else it)
        return f"{p}: {head}\n  - " + "\n  - ".join(out)
    k = exc.key or _key_in(msg)
    n = key_line(p, k) if k else None
    return f"{p}" + (f", line {n}" if n else "") + f": {msg}"


def _load(path: str | Path, check_paths: bool = True) -> Config:
    p = Path(path)
    if not p.is_file():
        raise ConfigError(f"config file not found: {p}. Create one with the app (ionomos setup) or `ionomos init`, "
                          f"or give the right one with --config")
    encoding_warnings: list[str] = []
    try:
        raw = yaml.safe_load(read_yaml_text(p, warnings=encoding_warnings)) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(parse_error(p, exc)) from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{p} must be a YAML mapping")
    raw, retired_said = retired.apply(raw, retired.CONFIG)  # a renamed key counts under its new name (D133)

    _SPACE_WARNINGS.clear()
    paths = {k: _path("paths", k, _get(raw, "paths", k, required=True)) for k in _REQUIRED_PATHS}
    space_warnings = encoding_warnings + _SPACE_WARNINGS

    methods_raw = raw.get("methods")
    if not isinstance(methods_raw, dict) or not methods_raw:
        raise ConfigError("'methods:' must list at least one method, e.g. DIA: {workflow: DIA.workflow, "
                          "fasta: human_reviewed_decoys.fas, data_type: DIA}", key="methods")
    methods: dict[str, MethodConfig] = {}
    for key, m in methods_raw.items():
        key = str(key)
        if not isinstance(m, dict):
            raise ConfigError(f"'methods.{key}' must be a mapping: workflow, fasta, data_type (DDA or DIA) and "
                              f"aliases indented under it, not {_kind(m)}", key=f"methods.{key}")
        engine = str(m.get("engine") or "fragpipe").lower()
        if engine not in ("fragpipe", "diann", "maxquant", "sage"):
            raise ConfigError(f"'methods.{key}.engine' must be fragpipe, diann, maxquant or sage, not {_kind(m['engine'])}",
                              key=f"methods.{key}.engine")
        for req in (("workflow", "fasta", "data_type") if engine == "fragpipe" else ("fasta", "data_type")):
            if not m.get(req):
                raise ConfigError(f"'methods.{key}.{req}' is required: add '{req}:' under methods.{key} "
                                  f"({'the .workflow file in paths.workflow_dir' if req == 'workflow' else 'the FASTA in paths.fasta_dir' if req == 'fasta' else 'DDA or DIA'})",
                                  key=f"methods.{key}")
        if m["data_type"] not in ("DDA", "DIA"):
            raise ConfigError(f"'methods.{key}.data_type' must be DDA or DIA (in capitals), not {_kind(m['data_type'])}",
                              key=f"methods.{key}.data_type")
        if engine == "diann" and m["data_type"] != "DIA":
            raise ConfigError(f"'methods.{key}': DIA-NN (engine: diann) needs data_type DIA",
                              key=f"methods.{key}.data_type")
        if engine == "maxquant" and m["data_type"] != "DDA":
            raise ConfigError(f"'methods.{key}': MaxQuant (engine: maxquant) needs data_type DDA",
                              key=f"methods.{key}.data_type")
        if engine == "sage" and m["data_type"] != "DDA":
            raise ConfigError(f"'methods.{key}': Sage (engine: sage) needs data_type DDA", key=f"methods.{key}.data_type")
        aliases = (_texts(m.get("aliases"), f"methods.{key}.aliases") or DEFAULT_METHOD_ALIASES.get(key)
                   or [key.lower()])
        extra = {k: v for k, v in m.items() if k not in ("workflow", "fasta", "data_type", "postprocess", "aliases")}
        methods[key] = MethodConfig(
            key=key,
            workflow=str(m.get("workflow") or ""),
            fasta=str(m["fasta"]),
            data_type=m["data_type"],
            postprocess=tuple(_texts(m.get("postprocess"), f"methods.{key}.postprocess")),
            aliases=tuple(str(a) for a in aliases),
            extra=extra,
        )
    try:
        check_method_aliases({k: list(m.aliases) for k, m in methods.items()})
    except NamingError as exc:
        raise ConfigError(f"methods: {exc}") from None

    users = dict(_section(raw, "users", "aliases, default, learned_aliases_file, ignore"))
    aliases_raw = _section(users, "aliases", "a user folder name, then its initials: Sam: [SK, SKD]", "users")
    user_aliases = {str(k): _texts(v, f"users.aliases.{k}") for k, v in aliases_raw.items()}
    if users.get("ignore") is not None:
        users["ignore"] = _texts(users["ignore"], "users.ignore")
    learned = users.get("learned_aliases_file")
    if learned is not None and not isinstance(learned, str):
        raise ConfigError(f"'users.learned_aliases_file' must be a file path, not {_kind(learned)}",
                          key="users.learned_aliases_file")
    learned_file = Path(learned or (p.parent / "learned_aliases.yaml"))
    for k, v in _read_learned(learned_file).items():
        user_aliases.setdefault(k, [])
        user_aliases[k] += [a for a in v if a not in user_aliases[k]]
    naming = raw.get("naming") or {}
    if not isinstance(naming, dict):
        raise ConfigError("'naming:' must be a mapping (condition_codes, date_formats, methods)")
    unknown = sorted(set(naming) - {"condition_codes", "date_formats", "methods"})
    if unknown:
        raise ConfigError(f"naming.{unknown[0]}: unknown setting (known: condition_codes, date_formats, methods)")
    file_rules = _file_rules(naming.get("methods"), methods)
    try:
        date_formats = (DEFAULT_DATE_FORMATS if naming.get("date_formats") is None
                        else check_date_formats(naming["date_formats"]))
    except NamingError as exc:
        raise ConfigError(f"naming.date_formats: {exc}") from None
    codes = naming.get("condition_codes")
    if codes is None:
        codes = dict(DEFAULT_CONDITION_CODES)
    elif not isinstance(codes, dict) or not all(
            re.fullmatch(r"[A-Za-z]{1,8}", str(k)) and str(v).strip() for k, v in codes.items()):
        raise ConfigError("naming.condition_codes must map letter codes to condition names, e.g. {D: DMSO, C: Compound}")
    else:
        codes = {str(k): str(v).strip() for k, v in codes.items()}

    cfg = Config(
        **paths,
        poll_seconds=_number(raw, "watcher", "poll_seconds", 10, positive=True),  # 0 would scan the inbox non-stop
        stable_seconds=_number(raw, "watcher", "stable_seconds", 60),
        min_raw_files=_number(raw, "watcher", "min_raw_files", 1, int),
        group_loose_files=_flag(raw, "watcher", "group_loose_files", True),
        auto_run=_flag(raw, "fragpipe", "auto_run", True),
        threads=_number(raw, "fragpipe", "threads", 8, int),
        ram_gb=_number(raw, "fragpipe", "ram_gb", 16, int),
        timeout_minutes=_number(raw, "fragpipe", "timeout_minutes", 240, int),
        min_free_gb=_number(raw, "fragpipe", "min_free_gb", 20, empty=0),
        config_tools_folder=str(_get(raw, "fragpipe", "config_tools_folder", "") or ""),
        config_diann=str(_get(raw, "fragpipe", "config_diann", "") or ""),
        config_python=str(_get(raw, "fragpipe", "config_python", "") or ""),
        methods=methods,
        user_aliases=user_aliases,
        default_user=str(users.get("default") or ""),
        learned_aliases_file=learned_file,
        gui_enabled=_flag(raw, "gui", "enabled", True),
        gui_timeout_seconds=_number(raw, "gui", "timeout_minutes", 0) * 60,
        gui_popups=_flag(raw, "gui", "popups", True),
        review_drops=_flag(raw, "gui", "review_drops", True),
        condition_codes=codes,
        file_rules=file_rules,
        date_formats=date_formats,
        config_path=p,
        analysis=_analysis(raw.get("analysis")),
        qc_trend=_qc_trend(raw.get("qc_trend")),
        notify=_notify(raw.get("notify")),
        assistant=_assistant(raw.get("assistant")),
        library=_library(raw.get("library")),
        atlas=_atlas(raw.get("atlas"), methods, file_rules),
        fetch=_fetch(raw.get("fetch")),
        user_ignore=tuple(str(x) for x in (users.get("ignore") if users.get("ignore") is not None else DEFAULT_USER_IGNORE)),
    )

    unknown = unknown_settings(raw)
    warnings = space_warnings + retired_said + unknown
    if check_paths:
        errors, more = _check_paths(cfg)
        if errors:
            raise ConfigError("config problems:\n  - " + "\n  - ".join(errors))
        warnings += more
    return replace(cfg, warnings=tuple(warnings), unknown_keys=tuple(unknown),
                   retired_keys=tuple(retired_said)) if warnings else cfg


# keys a section reads beyond those configio.defaults() writes (none today; test_config checks the two agree)
_SECTION_EXTRA: dict[str, set[str]] = {}
_CHECKED_SECTIONS = ("paths", "watcher", "fragpipe", "gui", "users", "qc_trend", "library", "atlas", "fetch")  # notify checks its own


def unknown_settings(raw: dict) -> list[str]:
    """Keys in config.yaml that nothing reads (#137), each with the nearest known key. A typo such as
    watcher.poll_secnds silently left the default in force while every check said all good. Warnings, not
    errors, so an older config with a retired key still loads. analysis:, naming: and methods: check their own.
    A key in retired.RETIRED is said by retired.apply before this runs, with its version and new name (D133)."""
    import difflib

    from ionomos import configio

    base = configio.defaults()
    out: list[str] = []

    def say(where: str, key, known: set, what: str) -> None:
        hint = difflib.get_close_matches(str(key), sorted(str(k) for k in known), n=1, cutoff=0.6)
        out.append(f"{where}{key}: unknown {what}" + (f", did you mean {hint[0]}?" if hint else "") + " (ignored)")

    sections = set(base) | {"assistant"}
    for sec in raw:
        if sec not in sections:
            say("", sec, sections, "section")
    for sec in _CHECKED_SECTIONS:
        d = raw.get(sec)
        if not isinstance(d, dict):
            continue
        known = set(base.get(sec) or {}) | _SECTION_EXTRA.get(sec, set())
        for key in d:
            if key not in known:
                say(f"{sec}.", key, known, "setting")
    return out


_RULE_KEYS = ("like", "files", "pattern", "condition_codes")


def _file_rules(raw, methods: dict[str, MethodConfig]) -> dict[str, FileRule]:
    """naming.methods: how each method's raw file names are read (D37). Absent = the built-in rules.

    A method's entry is a template string (shorthand for files:), or a mapping of
    like (isoDTB | TMT | DIA), files (template), pattern (regex), condition_codes (true/false).
    like: also makes the method that kind for the search and the analysis (Config.kind, D54)."""
    rules = dict(DEFAULT_FILE_RULES)
    if raw is None:
        return rules
    if not isinstance(raw, dict):
        raise ConfigError("naming.methods must map method names to file rules, e.g. {DIA: '{sample}_{rep}'}")
    for key, spec in raw.items():
        key = str(key)
        where = f"naming.methods.{key}"
        if key not in methods:
            raise ConfigError(f"{where}: there is no methods.{key} (add it with workflow, fasta and data_type, "
                              f"or use one of {', '.join(methods)})")
        if isinstance(spec, str):
            spec = {"files": spec}
        if not isinstance(spec, dict) or not spec:
            raise ConfigError(f"{where}: give files: (a template), pattern: (a regex) or like: "
                              f"{' | '.join(DEFAULT_FILE_TEMPLATES)}")
        bad = sorted(set(map(str, spec)) - set(_RULE_KEYS))
        if bad:
            raise ConfigError(f"{where}.{bad[0]}: unknown setting (known: {', '.join(_RULE_KEYS)})")
        like = spec.get("like")
        if like is not None and str(like) not in DEFAULT_FILE_TEMPLATES:
            raise ConfigError(f"{where}.like: {like!r} is not a built-in method; use "
                              f"{' | '.join(DEFAULT_FILE_TEMPLATES)}")
        use_codes = spec.get("condition_codes")
        if use_codes is not None and not isinstance(use_codes, bool):
            raise ConfigError(f"{where}.condition_codes must be true or false")
        for k in ("files", "pattern"):
            if spec.get(k) is not None and not isinstance(spec[k], str):
                raise ConfigError(f"{where}.{k} must be a text (quote it in YAML: '{{sample}}_{{rep}}')")
        try:
            rules[key] = file_rule(key, like=str(like) if like is not None else None, files=spec.get("files"),
                                   pattern=spec.get("pattern"), codes=use_codes)
        except NamingError as exc:
            raise ConfigError(f"{where}: {exc}") from None
    return rules


def _analysis(raw) -> dict:
    """analysis: section, validated by the same code that uses it (typos fail loudly at load time)."""
    from ionomos.downstream.analysis import AnalysisError, settings_from

    if raw is None:
        return {"enabled": True}
    if not isinstance(raw, dict):
        raise ConfigError("'analysis:' must be a mapping")
    try:
        settings_from(raw)
    except AnalysisError as exc:
        raise ConfigError(f"analysis: {exc}") from exc
    return {"enabled": True, **raw}


def _qc_trend(raw) -> dict:
    """qc_trend: section (instrument QC trending, D45), validated by the module that uses it."""
    from ionomos.qctrend import QCTrendError, settings_from

    try:
        return settings_from(raw)
    except QCTrendError as exc:
        raise ConfigError(f"qc_trend.{exc}" if not str(exc).startswith("must") else f"qc_trend: {exc}") from None


def _notify(raw) -> dict:
    """notify: section (messages on done / failed / held, D58), validated by the module that uses it."""
    from ionomos.notify import NotifyError, settings_from

    try:
        return settings_from(raw)
    except NotifyError as exc:
        raise ConfigError(f"notify.{exc}" if not str(exc).startswith("must") else f"notify: {exc}") from None


def _assistant(raw) -> dict:
    """assistant: section (the local assistant, D49 / D57), validated by the package that uses it."""
    from ionomos.assistant import AssistantError, settings_from

    try:
        return settings_from(raw)
    except AssistantError as exc:
        raise ConfigError(f"assistant.{exc}" if not str(exc).startswith("must") else f"assistant: {exc}") from None


def _library(raw) -> dict:
    """library: section (where the workflow / FASTA library looks, D89), validated by the module that uses it."""
    from ionomos.library import LibraryError, settings_from

    try:
        return settings_from(raw)
    except LibraryError as exc:
        raise ConfigError(f"library.{exc}" if not str(exc).startswith("must") else f"library: {exc}") from None


def _atlas(raw, methods: dict[str, MethodConfig], file_rules: dict[str, FileRule]) -> dict:
    """atlas: section (the hand-off to the lab's cysteine atlas, D120, D127), validated by the module that uses it.
    While it is on, the methods it names must be FragPipe methods that are isoDTB or TMT (their kind), since the runs
    CSV's ProbeClass is that kind and the atlas counts isoDTB runs. While it is off they are not checked: every Save
    writes the default [isoDTB], and a lab without an isoDTB method (or one searched by another engine) must still
    load."""
    from ionomos.atlas import KINDS, AtlasError, settings_from

    try:
        out = settings_from(raw)
    except AtlasError as exc:
        raise ConfigError(f"atlas.{exc}" if not str(exc).startswith("must") else f"atlas: {exc}") from None
    for m in out["methods"] if out["enabled"] else ():
        if m not in methods:
            raise ConfigError(f"atlas.methods: there is no methods.{m} (methods: {', '.join(methods)})",
                              key="atlas.methods")
        engine = str(methods[m].extra.get("engine") or "fragpipe").lower()
        kind = method_kind(m, file_rules, engine if engine != "fragpipe" else "")
        if engine != "fragpipe" or kind not in KINDS:
            raise ConfigError(f"atlas.methods: {m} is {'searched by ' + engine if engine != 'fragpipe' else kind}; "
                              f"only FragPipe {' and '.join(KINDS)} methods go to the cysteine atlas",
                              key="atlas.methods")
    return out


def _fetch(raw) -> dict:
    """fetch: section (copies asked for from a synced folder, D136), validated by the module that uses it."""
    from ionomos.fetch import FetchError, settings_from

    try:
        return settings_from(raw)
    except FetchError as exc:
        raise ConfigError(f"fetch.{exc}" if not str(exc).startswith("must") else f"fetch: {exc}") from None


def _read_learned(path: Path, strict: bool = False) -> dict[str, list[str]]:
    """Learned aliases; {} when unreadable, or ConfigError if `strict` (before the file is rewritten: never over
    aliases it couldn't read)."""
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(read_yaml_text(path)) or {}
    except (yaml.YAMLError, ConfigError) as exc:
        if strict:
            raise ConfigError(f"{path} can't be read, so it is left as it is: {exc}") from None
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for k, v in data.items():  # a hand edit `nich: NF` is one alias, never 'N' and 'F'
        try:
            out[str(k)] = _texts(v, f"{path.name}: {k}")
        except ConfigError:
            if strict:
                raise ConfigError(f"{path} can't be read, so it is left as it is: {k}: must be a list of "
                                  f"initials, e.g. {k}: [NF]") from None
    return out


class LiveConfig:
    """The running watcher's view of config.yaml: re-read whenever it (or the learned-aliases file) changes,
    so a user or alias added in the app counts for the next drop without restarting. A broken file mid-save
    keeps the last good config. Folder paths are read at start (the watcher and ledger are already open)."""

    def __init__(self, cfg: Config, check_paths: bool = True):
        self._cfg = cfg
        self._check = check_paths
        self._stamp = self._mtimes(cfg)
        self._bad: tuple | None = None

    @staticmethod
    def _mtimes(cfg: Config) -> tuple:
        out = []
        for p in (cfg.config_path, cfg.learned_aliases_file):
            try:
                out.append(p.stat().st_mtime_ns)
            except OSError:
                out.append(None)
        return tuple(out)

    def get(self) -> Config:
        stamp = self._mtimes(self._cfg)
        if stamp == self._stamp or stamp == self._bad:
            return self._cfg
        try:
            new = load(self._cfg.config_path, check_paths=self._check)
        except (ConfigError, OSError) as exc:
            if stamp != self._bad:
                log.warning("config changed but can't be read (%s); keeping the previous settings", exc)
            self._bad = stamp
            return self._cfg
        if (new.inbox, new.database, new.log_dir) != (self._cfg.inbox, self._cfg.database, self._cfg.log_dir):
            log.warning("inbox / database / log folder changed in config.yaml: restart the watcher to use them")
            new = replace(new, inbox=self._cfg.inbox, database=self._cfg.database, log_dir=self._cfg.log_dir)
        log.info("config.yaml changed: reloaded (users, aliases, methods, naming, analysis)")
        for w in dict.fromkeys(new.warnings):
            if w not in self._cfg.warnings:  # e.g. saved as ANSI this time (D86)
                log.warning("config: %s", w)
        self._cfg, self._stamp, self._bad = new, stamp, None
        return new


def remember_alias(cfg: Config, user: str, alias: str) -> None:
    """Persist 'alias means user' (from the GUI) so future drops resolve without asking."""
    data = _read_learned(cfg.learned_aliases_file, strict=True)
    data.setdefault(user, [])
    if alias not in data[user]:
        data[user].append(alias)
    cfg.learned_aliases_file.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(cfg.learned_aliases_file,
                      "# Aliases learned from the ionomos resolver window. user: [alias, ...]\n" + yaml.safe_dump(data))
    cfg.user_aliases.setdefault(user, [])
    if alias not in cfg.user_aliases[user]:
        cfg.user_aliases[user].append(alias)


def write_text_atomic(path: Path, text: str) -> None:
    """Replace a settings file all at once: the text goes to <name>.tmp, is flushed to the disk, then takes the
    file's place. A crash, a full disk or a power cut while writing leaves the previous file as it was (the .tmp
    is removed when the write fails, and overwritten by the next one if the process died)."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _norm(p: Path) -> Path:
    try:
        return Path(os.path.normcase(os.path.abspath(p)))
    except (OSError, ValueError):
        return Path(p)


def _inside(child: Path, parent: Path) -> bool:
    c, p = _norm(child), _norm(parent)
    return c == p or p in c.parents


def layout_problems(inbox: Path, users_root: Path, log_dir: Path, database: Path) -> list[str]:
    """Folder layouts that would make ionomos act on its own files. Always errors."""
    out = []
    if _norm(inbox) == _norm(users_root):
        out.append("paths.inbox and paths.users_root are the same folder: filed experiments would be picked up "
                   "again as new drops. Use two different folders.")
    elif _inside(users_root, inbox):
        out.append(f"paths.users_root ({users_root}) is inside the inbox: every user folder would look like a "
                   f"new drop. Put them side by side.")
    elif _inside(inbox, users_root):
        out.append(f"paths.inbox ({inbox}) is inside the users folder: it would look like a user. "
                   f"Put them side by side (e.g. C:/Fragpipe_Auto/inbox and C:/Fragpipe_General).")
    for name, p in (("log_dir", log_dir), ("database", database.parent)):
        if _inside(p, inbox):
            out.append(f"paths.{name} ({p}) is inside the inbox; move it out (the inbox must only hold drops)")
    return out


def _check_paths(cfg: Config) -> tuple[list[str], list[str]]:
    """Return (errors, warnings). Errors block Phase 1; warnings only matter for FragPipe runs."""
    problems: list[str] = []
    warnings: list[str] = []
    for name in ("inbox", "users_root"):
        if not getattr(cfg, name).is_dir():
            problems.append(f"paths.{name}: folder does not exist: {getattr(cfg, name)}")
    for name in ("database", "log_dir"):
        parent = getattr(cfg, name) if name == "log_dir" else getattr(cfg, name).parent
        if not parent.is_dir():
            problems.append(f"paths.{name}: parent folder does not exist: {parent}")
    problems += layout_problems(cfg.inbox, cfg.users_root, cfg.log_dir, cfg.database)
    if cfg.default_user and not (cfg.users_root / cfg.default_user).is_dir():
        problems.append(f"users.default: folder does not exist: {cfg.users_root / cfg.default_user}")
    # FragPipe bits are only needed from Phase 2 on.
    if not cfg.fragpipe_exe.is_file():
        warnings.append(f"paths.fragpipe_exe not found: {cfg.fragpipe_exe} (needed to run searches)")
    for m in cfg.methods.values():
        if not (cfg.workflow_dir / m.workflow).is_file():
            warnings.append(f"methods.{m.key}.workflow not found: {cfg.workflow_dir / m.workflow}")
    return problems, warnings
