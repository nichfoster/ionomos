"""Windows Fetch setup (D138). Discovery is read-only. Only the limited watcher handles requests."""
from __future__ import annotations

import os
import socket
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import yaml

from ionomos import atlas, config, configio, fetch, health, names, service


class SetupError(Exception):
    """A step needs a person. Keep the previous configuration if not yet committed."""


@dataclass(frozen=True)
class Plan:
    path: Path
    before: bytes | None
    settings: dict
    first: bool

    @property
    def folder(self) -> Path:
        return Path(self.settings["folder"])

    def permission(self) -> str:
        what = ".raw files" if self.settings["raw_only"] else "files"
        locations = "\n".join(self.settings["sources"])
        return (f"Enable Fetch in\n{self.folder}\n\nAnyone who can write requests there can list names and copy "
                f"{what} from these folders into Dropbox.\n\n{locations}\n\n"
                "Continue only if everyone with access is authorized. Ionomos will set up the watcher "
                "at sign-in and test it now. No experiment files are requested by this test.")


def _local(p: Path) -> bool:
    # A Dropbox placeholder may itself be a reparse point. Reject redirects, including junctions.
    if not p.is_absolute() or str(p).startswith("\\\\") or ".." in p.parts:
        return False
    for part in (p, *p.parents):
        try:
            if part.is_symlink() or getattr(part.lstat(), "st_reparse_tag", 0) & 0x20000000:
                return False
        except FileNotFoundError:
            continue
    return True


def _destination(data: dict) -> Path:
    roots = {Path(r) for r in atlas.dropbox_roots() if Path(r).is_dir() and _local(Path(r))}
    if not roots:
        raise SetupError("Start Dropbox and sign in under this Windows account, then retry.")
    saved = data["fetch"].get("folder")
    handoff = data["atlas"].get("handoff_dir")
    if saved or handoff:
        target = Path(saved) if saved else Path(handoff).parent / names.FETCH_FOLDER
        if target.parent.is_dir() and any(r in target.parents for r in roots) and _local(target):
            return target
        raise SetupError(f"Sync the configured folder's parent in Dropbox and retry. Check {target}")
    # Look for the same team folder as the atlas. Never take the first of several matches.
    matches = {p.parent / names.FETCH_FOLDER for r in roots for p in atlas.dropbox_candidates(r)}
    if not matches and len(roots) == 1:
        matches = {next(iter(roots)) / names.FETCH_FOLDER}
    if len(matches) != 1:
        raise SetupError("Several Dropbox locations match. Set fetch.folder to the intended full path and retry.")
    return matches.pop()


def archive_folders(drive: Path, seconds: float = 6) -> list[Path]:
    """Suggest only top-level archive folders with evidence of raw data. Bound work on the instrument disk."""
    until = time.monotonic() + seconds
    found = []
    if seconds <= 0 or not drive.is_dir():
        return found
    for child in sorted(drive.iterdir()):
        if time.monotonic() >= until:
            break
        if child.name.startswith((".", "$")) or child.name.lower() in {"system volume information", "windows",
                                                                     "users", "program files", "program files (x86)"}:
            continue
        if not child.is_dir() or fetch._is_reparse(str(child)) or not _local(child):
            continue
        for i, (parent, dirs, files) in enumerate(os.walk(child)):
            if i >= 200 or time.monotonic() >= until:
                break
            if any(name.lower().endswith(".raw") for name in files):
                found.append(child)
                break
            dirs[:] = [d for d in dirs if not fetch._is_reparse(os.path.join(parent, d))]
    return found


def discover(path: Path) -> Plan:
    path = path.absolute()
    before = path.read_bytes() if path.is_file() else None
    if before is None and path != Path(service.DATA_CONFIG):
        raise SetupError(f"Restore the missing settings file {path} or select the correct config.")
    if before is not None:
        config.load(path, check_paths=False)
    data = configio.read_config(path)
    s = fetch.settings_from(data["fetch"])
    folder = _destination(data)
    if not _local(folder):
        raise SetupError(f"Use a local Dropbox folder without links or junctions. Check {folder}")
    first = not (s["enabled"] and s["folder"])
    if first and not s["folder"]:
        s.update(raw_only=True, max_gb=min(s["max_gb"], 25), min_free_gb=max(s["min_free_gb"], 40))
    roots = list(map(Path, s["sources"])) or [Path(data["paths"]["users_root"])]
    if first and not s["sources"] and not s["folder"]:
        roots.extend(archive_folders(Path("D:/")))
    for root in roots:
        if (not _local(root) or root == root.parent or folder == root or folder in root.parents
                or root in folder.parents):
            raise SetupError(f"Use separate local project folders without links or whole drives. Check {root}")
    s.update(enabled=True, folder=str(folder), sources=list(dict.fromkeys(map(str, roots))))
    return Plan(path, before, s, first)


def _updated(text: str, settings: dict) -> str:
    """Replace just the top-level fetch block. Verify that every other YAML value survived."""
    raw = yaml.safe_load(text)
    tree = yaml.compose(text)
    section = yaml.safe_dump({"fetch": settings}, sort_keys=False, allow_unicode=True)
    spans = [(k.start_mark.index, v.end_mark.index) for k, v in tree.value if k.value == "fetch"]
    if tree.flow_style or len(spans) > 1:
        raise SetupError("Use one top-level fetch block in config.yaml and retry.")
    if spans:
        a, b = spans[0]
        result = text[:a] + section + text[b:]
    else:
        result = text[:tree.end_mark.index] + "\n" + section + text[tree.end_mark.index:]
    if yaml.safe_load(result) != {**raw, "fetch": settings}:
        raise SetupError("Could not preserve the other settings. Check config.yaml and retry.")
    return result


def _unchanged(plan: Plan) -> None:
    if (plan.path.read_bytes() if plan.path.exists() else None) != plan.before:
        raise SetupError("Settings changed during setup. Reopen Ionomos to check the new settings.")


def _check_dirs(folder: Path) -> None:
    rq = fetch.requests_dir(folder)
    for p in (folder, rq, fetch.copies_dir(folder), rq / names.FETCH_WORKING_DIR, rq / names.FETCH_DONE_DIR,
              rq / names.FETCH_NOT_DONE_DIR, rq / names.FETCH_STATUS_FILE, rq / names.FETCH_HOWTO_FILE):
        if not _local(p):
            raise SetupError(f"Use real folders and files without redirects. Check {p}")


def configure(plan: Plan) -> config.Config:
    """Stage and validate before enabling. Never replace a config changed after discovery."""
    _unchanged(plan)
    path, folder = plan.path, plan.folder
    _check_dirs(folder)
    if not folder.parent.is_dir():
        raise SetupError(f"Sync {folder.parent} in Dropbox first.")
    folder.mkdir(exist_ok=True)
    free = fetch._free_bytes(folder)
    reserve = plan.settings["min_free_gb"]
    if free is None or free < reserve * 1e9:
        raise SetupError(f"Check available space on {folder.anchor}. Fetch needs {reserve:g} GB free.")
    if plan.first and any(p.is_file() and fetch.is_request(p.name)
                          for queue in (fetch.requests_dir(folder), fetch.requests_dir(folder) / names.FETCH_WORKING_DIR)
                          if queue.is_dir() for p in queue.iterdir()):
        raise SetupError(f"Review and move existing requests out of {fetch.requests_dir(folder)} and working before enabling.")
    rq = fetch.requests_dir(folder)
    for d in (folder, rq, fetch.copies_dir(folder), rq / names.FETCH_WORKING_DIR, rq / names.FETCH_DONE_DIR,
              rq / names.FETCH_NOT_DONE_DIR):
        d.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=d, prefix=".setup-") as probe:
            probe.write(b"OK")
            probe.seek(0)
            if probe.read() != b"OK":
                raise SetupError(f"Could not verify a write in {d}. Check Dropbox permissions.")
    data = configio.read_config(path)
    if plan.before is None:
        from ionomos.fragpipe import detect_launcher

        launcher = detect_launcher()
        if launcher:
            data["paths"]["fragpipe_exe"] = str(launcher).replace("\\", "/")
        data["fetch"] = plan.settings
        text = configio.dump_config(data)
    else:
        text = _updated(config.read_yaml_text(path), plan.settings)
    for key in ("inbox", "log_dir", "workflow_dir", "fasta_dir", "users_root"):
        d = Path(data["paths"][key])
        if not d.is_dir() and d == Path(configio.defaults()["paths"][key]):
            d.mkdir(parents=True, exist_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".fetch-", suffix=".yaml", delete=False) as stage:
        tmp = Path(stage.name)
    try:
        tmp.write_text(text.replace("\r\n", "\n"), encoding="utf-8")
        cfg = config.load(tmp)
        errors = [f"{x.what}. {x.fix}" for x in fetch.check(cfg, write_probe=False) if not x.ok]
        if errors or fetch.settings(cfg) != plan.settings:
            raise SetupError("\n".join(errors) or "Check the Fetch settings in config.yaml.")
        _unchanged(plan)
        if plan.before is None or fetch.settings(config.load(path)) != plan.settings:
            if plan.before is not None:
                backup = configio.backup_config(path)
                if not backup or backup.read_bytes() != plan.before:
                    raise SetupError("Could not verify the settings backup. Check permissions and free space.")
            _unchanged(plan)
            os.replace(tmp, path)
        return config.load(path)
    finally:
        tmp.unlink(missing_ok=True)


def _start(log_dir: Path) -> None:
    if health.is_locked(log_dir):
        return
    ok, msg = service.run_task()
    if not ok:
        raise SetupError(f"Windows could not start the watcher. Check Task Scheduler. {msg}")


def verify(cfg: config.Config) -> None:
    """A unique, no-data round trip through the running watcher. An old status file cannot pass."""
    s = fetch.settings(cfg)
    rq = fetch.requests_dir(Path(s["folder"]))
    ping = rq / f"setup-{uuid.uuid4().hex}.txt"
    with ping.open("x", encoding="utf-8") as out:
        out.write("ping\n")
    deadline = time.monotonic() + 2 * max(30, s["poll_seconds"]) + 30
    retry = time.monotonic() + 15
    while time.monotonic() < deadline:
        if time.monotonic() >= retry:
            _start(cfg.log_dir)
            retry = deadline
        for result in (rq / names.FETCH_DONE_DIR).glob(f"*_{ping.name}{fetch.RESULT_SUFFIX}"):
            try:
                text = result.read_text(encoding="utf-8")
                status = (rq / names.FETCH_STATUS_FILE).read_text(encoding="utf-8")
            except OSError:
                continue
            if (text.startswith("Ionomos fetch: DONE\n") and f" on {socket.gethostname()} (" in text
                    and status.startswith(f"Ionomos on {socket.gethostname()} ") and health.is_locked(cfg.log_dir)):
                return
        time.sleep(1)
    raise TimeoutError("Fetch is configured but this PC did not answer the test yet. Check Run & Test for a busy "
                     "or older watcher and Dropbox permissions. Retry when idle. No search was stopped.")


def activate(cfg: config.Config) -> None:
    ok, msg = service.install_task(cfg.config_path)
    if not ok:
        raise SetupError(f"Windows could not set up the logon task. Check Task Scheduler. {msg}")
    _start(cfg.log_dir)
    verify(cfg)
