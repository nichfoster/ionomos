"""
Process + OS glue for the GUI: where the config lives, launching the watcher
as a child process, Task Scheduler on Windows, opening folders, PID files.

Config path precedence (used by the app when no --config is given):
    IONOMOS_CONFIG env  >  <appdata>/Ionomos/config_path.txt  >  the LabWatch-era pointer  >
    C:/Fragpipe_Auto/config.yaml (Windows, if it exists)  >  config.yaml next to the exe  >  ./config.yaml
"""
from __future__ import annotations

import base64
import os
import re
import subprocess
import sys
from pathlib import Path

from ionomos import names

APP_NAME = names.APPDATA_DIR
TASK_NAME = names.TASK


# ------------------------------------------------------------- app data ----


def elevated() -> bool:
    if os.name != "nt":
        return False
    import ctypes

    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def _appdata_base() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    return Path.home() / ".config"


def appdata_dir() -> Path:
    d = _appdata_base() / (APP_NAME if os.name == "nt" else names.SLUG)
    d.mkdir(parents=True, exist_ok=True)
    return d


def remembered_config_path() -> Path | None:
    """The config the app last saved: Ionomos's pointer, else the one LabWatch left behind. Every command asks
    this before it starts (the default of --config), so it never raises: an app-data folder that can't be made
    or read, or a pointer file that isn't text, counts as no pointer."""
    base = _appdata_base()
    cands = [base / (APP_NAME if os.name == "nt" else names.SLUG) / "config_path.txt"]
    cands += [base / old / "config_path.txt" for old in names.LEGACY_APPDATA_DIRS]
    for p in cands:
        try:
            s = p.read_text(encoding="utf-8").strip() if p.is_file() else ""
        except (OSError, UnicodeDecodeError):
            continue
        if s and "\0" not in s:
            return Path(s)
    return None


def remember_config_path(path: Path) -> None:
    from ionomos.config import write_text_atomic

    write_text_atomic(appdata_dir() / "config_path.txt", str(Path(path).resolve()))


def default_config_path() -> Path:
    env = names.config_env()
    if env:
        return Path(env)
    r = remembered_config_path()
    if r:
        return r
    lab = Path(DATA_CONFIG)
    if os.name == "nt" and lab.is_file():
        return lab
    if getattr(sys, "frozen", False):
        beside = Path(sys.executable).parent / "config.yaml"
        if beside.is_file() and not is_installed_build():  # a portable copy keeps its config next to it
            return beside
        return lab if os.name == "nt" else beside  # installed: settings live with the data, not the program
    return Path("config.yaml")


DATA_CONFIG = "C:/Fragpipe_Auto/config.yaml"


def is_installed_build() -> bool:
    """Frozen and installed by the Setup (an uninstaller sits next to the exe)."""
    return getattr(sys, "frozen", False) and any(Path(sys.executable).parent.glob("unins*.exe"))


def relocate_config_from_program_dir(config: Path) -> Path | None:
    """Settings saved inside the program folder (C:\\Ionomos) move next to the data (e.g. C:\\Fragpipe_Auto).

    The program folder is replaced by updates and removed by uninstall, so a
    config there is at risk. Moves config.yaml (+ config-backups/) to the folder
    holding the job ledger, remembers the new path, and re-points the startup
    task. Only when the target has no config yet. Returns the new path or None.
    """
    import shutil

    from ionomos import configio

    config = Path(config)
    if not (is_installed_build() and config.is_file() and config.parent.resolve() == Path(sys.executable).parent.resolve()):
        return None
    try:
        data_root = Path(configio.read_config(config)["paths"]["database"]).parent
    except Exception:  # noqa: BLE001
        return None
    target = data_root / "config.yaml"
    if " " in str(target) or not data_root.is_dir() or target.exists():
        return None
    shutil.copy2(config, target)
    old_backups, new_backups = config.parent / configio.BACKUP_DIR, data_root / configio.BACKUP_DIR
    if old_backups.is_dir() and not new_backups.exists():
        shutil.move(str(old_backups), str(new_backups))
    config.unlink()
    remember_config_path(target)
    if task_status() == "installed":
        install_task(target)
    return target


# ------------------------------------------------------------ launching ----


def _sibling(name: str) -> Path | None:
    p = Path(sys.executable).parent / name
    return p if p.is_file() else None


def ionomos_command(console: bool = False) -> list[str]:
    """argv prefix that runs the ionomos CLI, whether frozen or from a venv.

    Frozen builds ship two exes: Ionomos.exe (windowed: the app, and `run`)
    and ionomos-cli.exe (console: check/status/dry-run). `console=True` picks the
    console one when it exists so captured output actually comes back.
    """
    if getattr(sys, "frozen", False):
        if os.name == "nt":
            want = "ionomos-cli.exe" if console else "Ionomos.exe"
            other = _sibling(want)
            if other and other.name.lower() != Path(sys.executable).name.lower():
                return [str(other)]
        return [sys.executable]
    return [sys.executable, "-m", "ionomos.cli"]


def _creationflags() -> int:
    if os.name == "nt":  # getattr: tests stand in a Windows `os` on Linux, whose subprocess has no such flags
        return getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return 0


def launch_app(config: Path | None = None) -> subprocess.Popen:
    """Open the Ionomos app (setup & control window) as its own process."""
    cmd = [*ionomos_command()]
    if config:
        cmd += ["--config", str(config)]
    cmd.append("setup")
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)


def start_watcher(config: Path, no_gui: bool = False) -> subprocess.Popen:
    """Launch `ionomos run` as a child; stdout/stderr go to <log_dir>/ionomos.log via the app itself."""
    cmd = [*ionomos_command(), "--config", str(config), "run"]
    if no_gui:
        cmd.append("--no-gui")
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=_creationflags())


STOP_FILE = "STOP"


def request_stop(log_dir: Path, pid: int | None = None, proc: subprocess.Popen | None = None,
                 timeout: float = 20) -> str:
    """Stop a watcher gracefully (it kills its FragPipe, re-queues the job, releases its lock), else force it.

    The watcher polls <log_dir>/STOP every second. If it hasn't exited after
    `timeout` s, the whole process tree is killed (taskkill /T on Windows —
    plain terminate() there would orphan FragPipe's Java processes).
    """
    import time

    from ionomos import health

    log_dir = Path(log_dir)
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / STOP_FILE).write_text("stop requested\n", encoding="utf-8")
    except OSError:
        pass
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        alive = proc.poll() is None if proc is not None else health.is_locked(log_dir)
        if not alive:
            clear_stop(log_dir)
            return "stopped"
        time.sleep(0.5)
    target = proc.pid if proc is not None else (pid or health.holder_pid(log_dir))
    if target:
        kill_pid(target)
    if proc is not None:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
    clear_stop(log_dir)
    return f"forced (did not stop within {timeout:.0f}s)"


def clear_stop(log_dir: Path) -> None:
    try:
        (Path(log_dir) / STOP_FILE).unlink(missing_ok=True)
    except OSError:
        pass


def stop_process(proc: subprocess.Popen, timeout: float = 5) -> None:
    """Hard stop of a child process tree (fallback; prefer request_stop)."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        kill_pid(proc.pid)  # taskkill /T: takes FragPipe's java children with it
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            pass
        return
    try:
        proc.terminate()
        proc.wait(timeout=timeout)
    except Exception:
        proc.kill()


def run_cli(args: list[str], config: Path | None = None, timeout: float = 120) -> tuple[int, str]:
    """Run a ionomos CLI command and capture its combined output."""
    cmd = [*ionomos_command(console=True)]
    if config is not None:
        cmd += ["--config", str(config)]
    cmd += args
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=_creationflags(),
                           encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return 1, "timed out"
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def pid_file(log_dir: Path) -> Path:
    return Path(log_dir) / names.PID_FILE


def write_pid(log_dir: Path) -> None:
    try:
        pid_file(log_dir).write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass


def clear_pid(log_dir: Path) -> None:
    try:
        pid_file(log_dir).unlink()
    except OSError:
        pass


def running_pid(log_dir: Path) -> int | None:
    """PID from the pid file (Ionomos's, or a LabWatch-era one) if that process is still alive."""
    for p in names.pid_files(log_dir):
        if not p.is_file():
            continue
        try:
            pid = int(p.read_text(encoding="utf-8").strip())
        except (ValueError, OSError):
            continue
        if _alive(pid):
            return pid
        if p.name == names.PID_FILE:
            clear_pid(log_dir)
    return None


def _alive(pid: int) -> bool:
    if os.name == "nt":
        try:
            r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True,
                               creationflags=_creationflags(), timeout=60)
        except (OSError, subprocess.TimeoutExpired):  # can't tell: never name a process we can't see (D73)
            return False
        return str(pid) in (r.stdout or "")
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def kill_pid(pid: int) -> None:
    if os.name == "nt":
        from ionomos.fragpipe import _taskkill

        _taskkill(pid)
    else:
        import signal

        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


# ------------------------------------------------------- task scheduler ----


def _schtasks(*args: str, timeout: float = 30) -> tuple[int, str]:
    """Run schtasks.exe: (exit code, output). A PC without it (removed, not on PATH, a locked-down image) or with
    the Task Scheduler service hung gives (-1, why) instead of an exception, so a check or a diagnostics report
    never dies on it."""
    try:
        r = subprocess.run(["schtasks", *args], capture_output=True, text=True, creationflags=_creationflags(),
                           timeout=timeout, errors="replace")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, f"schtasks could not be run: {exc}"
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def _task_exists(name: str) -> bool:
    return _schtasks("/Query", "/TN", name)[0] == 0


def task_status() -> str:
    """'installed' | 'legacy' (only the old LabWatch task) | 'missing' | 'unavailable' (schtasks can't be run, or
    the Task Scheduler doesn't answer: nothing can be installed) | 'n/a' (non-Windows)."""
    if os.name != "nt":
        return "n/a"
    if _task_exists(TASK_NAME):
        return "installed"
    if any(_task_exists(t) for t in names.LEGACY_TASKS):
        return "legacy"
    # not found: is it really missing, or is the Task Scheduler itself not there? (its message depends on the
    # Windows language, so ask for the whole list: that fails only when the service can't be asked)
    return "missing" if _schtasks("/Query", "/FO", "CSV", "/NH")[0] == 0 else "unavailable"


def remove_legacy_tasks() -> None:
    if os.name != "nt":
        return
    for t in names.LEGACY_TASKS:
        _schtasks("/Delete", "/TN", t, "/F")


def task_command(config: Path) -> str:
    """The startup task's command line (schtasks /TR). Task Scheduler starts it without a shell, so only a space
    needs quotes; Windows paths can't hold a double quote."""
    return " ".join(f'"{c}"' if " " in c else c for c in [*ionomos_command(), "--config", str(config), "run"])


def install_task(config: Path) -> tuple[bool, str]:
    """Register a logon task that runs the watcher interactively (so the resolver window can show).

    Replaces a LabWatch-era "labwatch" task (two tasks would start two watchers).
    """
    if os.name != "nt":
        return False, "Task Scheduler is Windows-only. On macOS use a LaunchAgent or just leave the app running."
    cmd = task_command(config)
    if "%" in cmd:  # Task Scheduler replaces %NAME% in an action with the variable's value when the task starts
        return False, (f"the startup task can't run a command with a % in it ({cmd}): Task Scheduler would read "
                       "%...% as a variable. Move config.yaml (or Ionomos) to a folder without % and try again")
    remove_legacy_tasks()
    user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".strip("\\")
    code, out = _schtasks("/Create", "/TN", TASK_NAME, "/TR", cmd, "/SC", "ONLOGON", "/RU", user, "/IT", "/RL", "LIMITED",
                          "/F")
    return code == 0, out


def remove_task() -> tuple[bool, str]:
    if os.name != "nt":
        return False, "n/a"
    remove_legacy_tasks()
    code, out = _schtasks("/Delete", "/TN", TASK_NAME, "/F")
    return code == 0, out


def run_task() -> tuple[bool, str]:
    if os.name != "nt":
        return False, "n/a"
    code, out = _schtasks("/Run", "/TN", TASK_NAME)
    return code == 0, out


# ------------------------------------------------------------- desktop ----


def is_url(s: str) -> bool:
    return str(s).lower().startswith(("http://", "https://"))


def open_url(url: str) -> None:
    """Open a web address in the default browser (never through Path(), which mangles '//' on Windows)."""
    import webbrowser

    webbrowser.open(url)


def open_path(p: Path | str) -> None:
    """Open a folder/file with the OS file manager or default app (web addresses go to the browser)."""
    if is_url(str(p)):
        open_url(str(p))
        return
    p = Path(p)
    if os.name == "nt":
        os.startfile(str(p))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(p)])
    else:
        subprocess.Popen(["xdg-open", str(p)])


def ps_literal(s: str) -> str:
    """`s` as a PowerShell single-quoted string. PowerShell ends such a string at ' and at the typographic quotes
    ‘ ’ ‚ ‛ too; each is doubled, so C:\\Users\\O'Brien stays one path and never becomes code."""
    return "'" + re.sub("(['\u2018\u2019\u201a\u201b])", r"\1\1", str(s)) + "'"


def shortcut_script(lnk: Path, exe: Path) -> str:
    """The PowerShell that makes the Desktop shortcut, for -EncodedCommand (base64 of UTF-16LE: no cmd.exe quoting
    between here and PowerShell; the paths inside are ps_literal)."""
    ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut({ps_literal(lnk)});"
          f"$s.TargetPath={ps_literal(exe)};$s.WorkingDirectory={ps_literal(exe.parent)};"
          "$s.Description='Ionomos setup & control';$s.Save()")
    return base64.b64encode(ps.encode("utf-16-le")).decode("ascii")


def create_desktop_shortcut() -> tuple[bool, str]:
    """Windows: a .lnk on the Desktop pointing at the exe (GUI mode)."""
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return False, "shortcuts are created only for the Windows executable"
    desktop = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"
    lnk = desktop / names.SHORTCUT
    for old in names.LEGACY_SHORTCUTS:
        try:
            (desktop / old).unlink(missing_ok=True)
        except OSError:
            pass
    encoded = shortcut_script(lnk, Path(sys.executable))
    r = subprocess.run(["powershell", "-NoProfile", "-EncodedCommand", encoded], capture_output=True, text=True,
                       creationflags=_creationflags())
    return r.returncode == 0, str(lnk) if r.returncode == 0 else (r.stderr or r.stdout)


# ------------------------------------------------- dev install (git checkout) ----
#
# While prototyping, the PC runs ionomos straight from a git clone with an
# editable install (deploy/dev_install.ps1). Then "update" = git pull, and no
# exe has to be rebuilt. These helpers detect that situation and drive it.


def source_checkout() -> Path | None:
    """Repo root if this package is imported from a git checkout (editable install); else None."""
    if getattr(sys, "frozen", False):
        return None
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / ".git").exists() and (parent / "ionomos" / "pyproject.toml").is_file():
            return parent
    return None


def _git(repo: Path, *args: str, timeout: float = 120) -> tuple[int, str]:
    try:
        r = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace", creationflags=_creationflags())
    except FileNotFoundError:
        return 127, "git is not installed (https://git-scm.com/download/win)"
    except subprocess.TimeoutExpired:
        return 1, "git timed out (no network?)"
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()


def git_describe(repo: Path) -> str:
    """'<branch> @ <short sha> (<date>)' or '?'."""
    code, out = _git(repo, "log", "-1", "--format=%h %cs", timeout=10)
    if code != 0:
        return "?"
    _, branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD", timeout=10)
    sha, _, date = out.partition(" ")
    return f"{branch} @ {sha} ({date})"


def updates_available(repo: Path) -> tuple[int | None, str]:
    """(number of commits behind origin, message). None = could not check."""
    code, out = _git(repo, "fetch", "--quiet", timeout=60)
    if code != 0:
        return None, out or "fetch failed"
    code, out = _git(repo, "rev-list", "--count", "HEAD..@{u}", timeout=10)
    if code != 0:
        return None, out
    try:
        return int(out.strip()), ""
    except ValueError:
        return None, out


def update_source(repo: Path, log=print) -> tuple[bool, str]:
    """git pull --ff-only, then reinstall the package (editable) so new deps/entry points land.

    Refuses if there are local edits (someone changed code on the PC by hand):
    those should be committed or reverted deliberately, never clobbered.
    """
    code, dirty = _git(repo, "status", "--porcelain", "--untracked-files=no", timeout=10)
    if code != 0:
        return False, dirty
    if dirty.strip():
        return False, ("local changes on this machine would be overwritten:\n" + dirty +
                       "\nRun 'git stash' (or 'git checkout .') in " + str(repo) + " first.")
    before = _git(repo, "rev-parse", "--short", "HEAD", timeout=10)[1]
    log(f"git pull ({repo})")
    code, out = _git(repo, "pull", "--ff-only", timeout=180)
    log(out)
    if code != 0:
        return False, out
    after = _git(repo, "rev-parse", "--short", "HEAD", timeout=10)[1]
    if before != after:
        _, changes = _git(repo, "log", "--oneline", f"{before}..{after}", timeout=10)
        log("changes:\n" + changes)
    log("pip install -e (a few seconds)")
    r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-e", str(repo / "ionomos")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=_creationflags())
    if r.returncode != 0:
        return False, (r.stdout or "") + (r.stderr or "")
    return True, f"updated {before} -> {after}" if before != after else "already up to date"


def restart_app() -> None:
    """Start a fresh copy of the app (so updated code is loaded) and exit this one."""
    cmd = [*ionomos_command(), "setup"]
    subprocess.Popen(cmd, creationflags=_creationflags(), close_fds=True)
    os._exit(0)


# ------------------------------------------------------------ diagnostics ----


def _raw_paths(config_path: Path) -> dict:
    """paths: section of a config, tolerating a config that doesn't validate."""
    try:
        import yaml

        from ionomos.config import read_yaml_text

        raw = yaml.safe_load(read_yaml_text(config_path)) or {}
        return {k: Path(v) for k, v in (raw.get("paths") or {}).items() if isinstance(v, str) and v}
    except Exception:  # noqa: BLE001
        return {}


def _capture(fn, *args) -> str:
    import io
    import traceback
    from contextlib import redirect_stderr, redirect_stdout

    buf = io.StringIO()
    try:
        with redirect_stdout(buf), redirect_stderr(buf):
            fn(*args)
    except SystemExit as exc:
        buf.write(f"(exit {exc.code})")
    except Exception:  # noqa: BLE001 - diagnostics must never crash
        buf.write(traceback.format_exc())
    return buf.getvalue()


def _problem_jobs(db: Path, limit_failed: int = 5):
    """Running, waiting and the most recent failed jobs, newest last."""
    from ionomos.ledger import Ledger, integrity

    if integrity(db) != "ok":
        return []
    led = Ledger(db)
    try:
        jobs = led.list()
    finally:
        led.close()
    running = [j for j in jobs if j.status == "running"]
    waiting = [j for j in jobs if j.status == "queued" and (j.reason or "").startswith("waiting:")]
    failed = [j for j in jobs if j.status == "failed"][-limit_failed:]
    return running + waiting + failed


def diagnostics(config_path: Path, log_lines: int = 150) -> str:
    """One text block with everything needed to debug a report from the PC."""
    import datetime
    import json
    import os as _os

    from ionomos import fragpipe, health
    from ionomos import ledger as ledger_mod

    out: list[str] = []
    a = out.append

    def section(title: str, body: str):
        a("")
        a(f"=== {title} " + "=" * max(0, 60 - len(title)))
        a((body or "").rstrip() or "(nothing)")

    from ionomos.buildinfo import one_line, platform_text

    a(f"{one_line()}  {datetime.datetime.now():%Y-%m-%d %H:%M:%S}")
    a(f"python {sys.version.split()[0]}  {platform_text()}  exe={sys.executable}")
    src = source_checkout()
    if getattr(sys, "frozen", False):
        install = "frozen exe"
    elif src:
        install = f"git checkout {src}  {git_describe(src)}"
    else:
        install = "pip package"
    a(f"install: {install}")
    a(f"config: {config_path}  (exists={Path(config_path).is_file()})")

    paths = _raw_paths(config_path)
    log_dir = paths.get("log_dir")
    inbox = paths.get("inbox")
    db = paths.get("database")

    # --- system
    total, avail = health.memory_gb()
    sysl = [f"cpus: {_os.cpu_count()}   RAM: {total:.0f} GB total" if total else f"cpus: {_os.cpu_count()}"]
    if avail:
        sysl[0] += f", {avail:.0f} GB free"
    seen = set()
    for key in ("users_root", "inbox", "log_dir"):
        pth = paths.get(key)
        if pth is None:
            continue
        anchor = Path(pth).anchor or "/"
        if anchor in seen:
            continue
        seen.add(anchor)
        free = health.disk_free_gb(pth)
        sysl.append(f"disk {anchor}: {free:.0f} GB free" if free is not None else f"disk {anchor}: ?")
    section("system", "\n".join(sysl))

    # --- watcher state
    st = [f"startup task: {task_status()}"]
    if log_dir:
        from ionomos.worker import paused

        locked = health.is_locked(log_dir)
        hb, healthy = health.heartbeat_summary(log_dir)
        st.append(f"watcher: {'RUNNING pid ' + str(health.holder_pid(log_dir)) if locked else 'not running'}")
        st.append(f"heartbeat: {hb}" + ("" if healthy or not locked else "   <-- NOT RESPONDING"))
        st.append(f"searches paused: {paused(log_dir)}")
        du = health.debug_until(log_dir)
        st.append(f"detailed logging: {'on until ' + du.strftime('%Y-%m-%d %H:%M') if du else 'off'}")
    section("watcher", "\n".join(st))

    from ionomos import cli

    class _A:  # minimal args namespace for cmd_check/cmd_status
        config = str(config_path)
        all = True

    section("check", _capture(cli.cmd_check, _A()))
    section("status --all", _capture(cli.cmd_status, _A()))

    # --- problem jobs in detail
    if db:
        for j in _problem_jobs(db):
            dest = Path(j.dest_dir)
            body = [f"status: {j.status}  attempts: {j.attempts}  user: {j.user}  method: {j.method}",
                    f"folder: {dest}", f"reason: {j.reason or '-'}"]
            try:
                rec = json.loads(names.status_path(dest).read_text(encoding="utf-8"))
                run = rec.get("run") or {}
                for k in ("started_at", "finished_at", "exit_code", "progress", "workflow_source", "fasta"):
                    if run.get(k) is not None:
                        body.append(f"{k}: {run[k]}")
                if run.get("command"):
                    body.append("command: " + " ".join(run["command"]))
                for w in run.get("warnings") or []:
                    body.append(f"warning: {w}")
            except (OSError, ValueError):
                body.append("(ionomos.json unreadable)")
            console = names.console_log(dest)
            text = fragpipe.read_tail_text(console, 60_000)
            for h in fragpipe.explain(text):
                body.append(f"likely cause: {h}")
            if j.status == "running":
                body.append(f"progress: {fragpipe.progress(console)}")
            if text:
                body.append(f"--- last 30 lines of {console.name}")
                body += text.splitlines()[-30:]
            section(f"job {j.id} {j.inbox_name}", "\n".join(body))

    cfg_text = ""
    try:
        cfg_text = Path(config_path).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        cfg_text = f"(could not read: {exc})"
    from ionomos import notify

    hide = notify.file_secrets(config_path)  # webhook addresses / SMTP password never go in a report (D58)
    section("config.yaml", notify.redact_config_text(cfg_text, hide))

    if log_dir and log_dir.is_dir():
        lf = names.log_file(log_dir)
        section("recent warnings/errors", "\n".join(health.log_problems(lf, 25)))
        if lf.is_file():
            lines = lf.read_text(encoding="utf-8", errors="replace").splitlines()
            section(f"log tail ({lf}, last {log_lines} of {len(lines)} lines)", "\n".join(lines[-log_lines:]))
        else:
            section("log", f"no {lf}")
        for c in health.recent_crashes(log_dir, 3):
            section(f"crash report {c.name}", c.read_text(encoding="utf-8", errors="replace")[-6000:])
        exe_crash = Path(sys.executable).parent / "Ionomos-crash.txt"
        if exe_crash.is_file():
            section("Ionomos-crash.txt (app start-up crash)", exe_crash.read_text(encoding="utf-8", errors="replace")[-4000:])
        exe_fault = Path(sys.executable).parent / "Ionomos-fault.log"
        if exe_fault.is_file() and exe_fault.stat().st_size:
            section("Ionomos-fault.log (hard crashes: every thread's stack)",
                    exe_fault.read_text(encoding="utf-8", errors="replace")[-6000:])
    if db:
        backups = sorted((log_dir / "backups").glob("ionomos-*.db")) if log_dir else []
        size = f"{db.stat().st_size / 1e6:.1f} MB" if db.is_file() else "-"
        section("ledger", f"{db}  {size}  integrity: {ledger_mod.integrity(db)}\n"
                          f"backups: {', '.join(b.name for b in backups[-5:]) or 'none yet'}")
    if inbox and inbox.is_dir():
        notes = sorted(inbox.glob("*.REJECTED.txt"))
        items = sorted(p.name + ("/" if p.is_dir() else "") for p in inbox.iterdir())
        section("inbox", "\n".join(items) or "(empty)")
        for n in notes[-5:]:
            section(f"note {n.name}", n.read_text(encoding="utf-8", errors="replace"))
    return notify.scrub("\n".join(out) + "\n", hide)


def save_diagnostics(config_path: Path, anonymise: bool = False) -> tuple[str, Path | None]:
    """Build the diagnostics text and also save it next to the log (if a log_dir exists).

    anonymise=True (the app's "Copy diagnostics", D74): names replaced as a bundle replaces them (bundle.py,
    the same pseudonymiser and leak check; raises bundle.BundleLeak if a name is left). The saved copy is the
    anonymised text, with its key file next to it (bundle.key_path_for), so `ionomos bundle translate` turns a
    pasted copy back into names in the lab."""
    import datetime

    from ionomos import bundle

    text, anon = bundle.diagnostics_text(config_path, anonymise=anonymise)
    where: Path | None = None
    log_dir = _raw_paths(config_path).get("log_dir")
    now = datetime.datetime.now()
    try:
        if log_dir and log_dir.is_dir():
            where = bundle.unique(log_dir / f"diagnostics-{now:%Y%m%d-%H%M%S}{'-anonymised' if anon else ''}.txt")
            with open(where, "x", encoding="utf-8") as f:
                f.write(text)
            if anon is not None:
                bundle.write_key(where, anon, now.astimezone().isoformat(timespec="seconds"))
    except OSError:
        where = None
    return text, where


def diagnostics_copied_message(where: Path | None, anonymise: bool) -> str:
    """What the app says after Copy diagnostics / Copy with real names."""
    from ionomos import bundle

    saved = f" and saved to\n{where}" if where else ""
    if not anonymise:
        return (f"Copied to the clipboard{saved}.\nIt holds the lab's real names (user, experiment and sample names): "
                "keep it inside the lab, or use Copy diagnostics for a copy you can send.")
    key = (f"\n\nThe key that turns the pseudonyms back into names stays in the lab:\n{bundle.key_path_for(where)}"
           if where else "")
    return (f"Copied to the clipboard{saved}.\nNames are replaced by pseudonyms (user01, exp001 …), as in a bundle, "
            f"and the text was checked for every name Ionomos knows.\nPaste it into the chat / issue describing the "
            f"problem.{key}")


def _windows_desktop() -> Path | None:
    """The Desktop Windows itself uses (the registry's User Shell Folders): with OneDrive backup on, it is
    under OneDrive, and %USERPROFILE%\\Desktop may not exist or may be a second, unseen folder."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
            value, _kind = winreg.QueryValueEx(key, "Desktop")
        return Path(os.path.expandvars(str(value))) if value else None
    except Exception:  # noqa: BLE001 - no registry (not Windows), no value, no rights
        return None


def desktop_dir() -> Path:
    """The user's Desktop, also when OneDrive has moved it; the home folder when there is none."""
    cands: list[Path] = []
    if os.name == "nt":
        reg = _windows_desktop()
        if reg is not None:
            cands.append(reg)
        for var in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer"):
            if os.environ.get(var):
                cands.append(Path(os.environ[var]) / "Desktop")
        cands.append(Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop")
    else:
        cands.append(Path.home() / "Desktop")
    return next((d for d in cands if d.is_dir()), Path.home())


def save_problem_report(config_path: Path, note: str = "", dest_dir: Path | None = None) -> Path:
    """The 'Report a problem' file as it has always been called: a `diagnose` bundle (bundle.py, D63) with the
    user's note, on the Desktop. Anonymised; its key file is written next to it."""
    import datetime

    from ionomos import __version__, bundle

    folder = dest_dir or bundle.output_dir(config_path)
    dest = folder / f"{names.REPORT_PREFIX}-{datetime.datetime.now():%Y%m%d-%H%M}-v{__version__}.zip"
    return save_diagnostics_zip(config_path, dest, note=note)


def reveal(path: Path) -> None:
    """Show a file selected in Explorer / Finder."""
    path = Path(path)
    try:
        if os.name == "nt":
            subprocess.Popen(["explorer", "/select,", str(path)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(path)])
        else:
            open_path(path.parent)
    except OSError:
        pass


def save_diagnostics_zip(config_path: Path, dest: Path | None = None, note: str = "") -> Path:
    """A .zip with the report, config, logs, crash reports and the problem jobs' search logs: the `diagnose`
    level of bundle.py (D63), anonymised, with its key file next to it. Never raw data or result tables.
    An existing file is not replaced (the name gets -2, -3 ...); the path written is returned."""
    import datetime
    import tempfile

    from ionomos import bundle

    if dest is None:
        log_dir = _raw_paths(config_path).get("log_dir")
        base = log_dir if log_dir and log_dir.is_dir() else Path(tempfile.gettempdir())
        dest = base / f"diagnostics-{datetime.datetime.now():%Y%m%d-%H%M%S}.zip"
    return bundle.create(config_path, opts=bundle.Options(level="diagnose", note=note), dest=Path(dest)).path
