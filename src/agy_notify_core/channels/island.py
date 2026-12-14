"""Windows Dynamic Island WPF daemon bridge."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

from ..config_state import ISLAND_LOCK_PATH, ISLAND_SCRIPT, ISLAND_STATE_PATH, read_json


def is_island_running(state_path: Path | None = None) -> tuple[bool, int, str]:
    target_state = state_path if state_path is not None else ISLAND_STATE_PATH
    try:
        if not target_state.is_file():
            return False, 0, ""
        data = read_json(target_state)
        port = int(data.get("port") or 0)
        token = str(data.get("token") or "")
        if not port or not token:
            return False, 0, ""
        req = urllib.request.Request(f"http://127.0.0.1:{port}/health")
        with urllib.request.urlopen(req, timeout=0.5) as resp:
            if resp.status == 200:
                return True, port, token
        return False, 0, ""
    except Exception:
        return False, 0, ""


def ensure_island_daemon(
    *,
    state_path: Path | None = None,
    lock_path: Path | None = None,
    island_script: Path | None = None,
    is_running_fn=None,
) -> tuple[bool, int, str]:
    check_running = is_running_fn or (lambda: is_island_running(state_path=state_path))
    running, port, token = check_running()
    if running:
        return True, port, token

    target_lock = lock_path if lock_path is not None else ISLAND_LOCK_PATH
    target_script = island_script if island_script is not None else ISLAND_SCRIPT
    target_lock.parent.mkdir(parents=True, exist_ok=True)
    import msvcrt
    try:
        with target_lock.open("a+b") as lock_file:
            lock_file.seek(0, 2)
            if not lock_file.tell():
                lock_file.write(b"\0")
                lock_file.flush()
            deadline = time.monotonic() + 3.0
            locked = False
            while time.monotonic() < deadline:
                lock_file.seek(0)
                try:
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    time.sleep(0.05)
            if not locked:
                return check_running()
            try:
                running, port, token = check_running()
                if running:
                    return True, port, token
                cmd = [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy", "Bypass",
                    "-STA",
                    "-File", str(target_script),
                    "-PythonExe", sys.executable,
                ]
                subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    close_fds=True,
                )
                wait_deadline = time.monotonic() + 8.0
                while time.monotonic() < wait_deadline:
                    time.sleep(0.1)
                    running, port, token = check_running()
                    if running:
                        return True, port, token
                return False, 0, ""
            finally:
                lock_file.seek(0)
                try:
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
    except Exception:
        return check_running()


def dispatch_island_event(event_type: str, payload: dict, *, ensure_fn=None) -> bool:
    try:
        ok, port, token = (ensure_fn or ensure_island_daemon)()
        if not ok:
            return False
        url = f"http://127.0.0.1:{port}/event"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json; charset=utf-8", "X-Island-Token": token},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def dismiss_island_daemon(*, is_running_fn=None) -> bool:
    try:
        running, port, token = (is_running_fn or is_island_running)()
        if not running:
            return False
        url = f"http://127.0.0.1:{port}/dismiss"
        req = urllib.request.Request(
            url,
            data=b"{}",
            headers={"Content-Type": "application/json; charset=utf-8", "X-Island-Token": token},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def dismiss_island_event(event_id: str, *, is_running_fn=None) -> bool:
    if not event_id:
        return False
    try:
        running, port, token = (is_running_fn or is_island_running)()
        if not running:
            return False
        url = f"http://127.0.0.1:{port}/dismiss-event"
        data = json.dumps({"event_id": event_id}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json; charset=utf-8", "X-Island-Token": token},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def reload_island_config(*, is_running_fn=None) -> bool:
    try:
        running, port, token = (is_running_fn or is_island_running)()
        if not running or not port or not token:
            return False
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/reload-config",
            data=b"{}",
            headers={"Content-Type": "application/json; charset=utf-8", "X-Island-Token": token},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=1.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def island_status(*, state_path: Path | None = None, is_running_fn=None) -> dict:
    running, port, token = (is_running_fn or (lambda: is_island_running(state_path=state_path)))()
    pid = 0
    target_state = state_path if state_path is not None else ISLAND_STATE_PATH
    if running and target_state.is_file():
        pid = read_json(target_state).get("pid", 0)
    return {"running": running, "port": port, "pid": pid}
