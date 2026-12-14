"""Configuration, secrets, and persistent atomic state helpers."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "agy_notify.py"
CONFIG_PATH = Path(os.environ.get("AGY_NOTIFY_CONFIG_PATH", ROOT / "config.json"))
STATE_PATH = Path(os.environ.get(
    "AGY_NOTIFY_STATE_PATH",
    Path.home() / ".gemini/antigravity/scratch/agy_notify_state.json",
))
ACTIVE_SESSION_PATH = Path(os.environ.get(
    "AGY_ACTIVE_SESSION_PATH",
    Path.home() / ".gemini/antigravity/scratch/agy_active_session.json",
))
BRAIN_ROOT = Path(os.environ.get(
    "AGY_BRAIN_ROOT",
    Path.home() / ".gemini/antigravity/brain",
))
DEVTOOLS_PORT_FILE = Path(os.environ.get(
    "AGY_DEVTOOLS_PORT_FILE",
    Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming")) / "Antigravity/DevToolsActivePort",
))
ISLAND_STATE_PATH = Path(os.environ.get(
    "AGY_ISLAND_STATE_PATH",
    Path.home() / ".gemini/antigravity/scratch/agy_island_state.json",
))
ISLAND_LOCK_PATH = Path(os.environ.get(
    "AGY_ISLAND_LOCK_PATH",
    Path.home() / ".gemini/antigravity/scratch/agy_island_launch.lock",
))
ISLAND_SCRIPT = ROOT / "scripts" / "agy_island.ps1"

HUB_STATE_PATH = Path(os.environ.get(
    "AGY_HUB_STATE_PATH",
    Path.home() / ".gemini/antigravity/scratch/agy_hub_state.json",
))
HUB_LOCK_PATH = Path(os.environ.get(
    "AGY_HUB_LOCK_PATH",
    Path.home() / ".gemini/antigravity/scratch/agy_hub_launch.lock",
))
FEISHU_SECRETS_PATH = Path(os.environ.get(
    "AGY_FEISHU_SECRETS_PATH",
    Path.home() / ".gemini/antigravity/scratch/agy_feishu_secrets.json",
))
PUSHCUT_SECRETS_PATH = Path(os.environ.get(
    "AGY_PUSHCUT_SECRETS_PATH",
    Path.home() / ".gemini/antigravity/scratch/agy_pushcut_secrets.json",
))

PROTOCOL_KEY = r"Software\Classes\agy-focus"
FOCUS_URI = "agy-focus://focus"
AGY_EXE = Path(os.environ.get(
    "AGY_EXECUTABLE_PATH",
    Path.home() / "AppData/Local/Programs/Antigravity/Antigravity.exe",
))
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)

DEFAULTS = {
    "app_id": "Google.Antigravity",
    "enabled": True,
    "smart_stop_enabled": False,
    "min_duration_sec": 45,
    "skip_stop_when_focused": True,
    "notify_on_question": True,
    "skip_question_when_focused": False,
    "notify_on_approval": True,
    "skip_approval_when_focused": False,
    "notify_on_error": True,
    "dedup_window_sec": 20,
    "ui_mode": "island",
    "island_direct_submit": "all",
    "hub_enabled": True,
    "hub_port": 51520,
    "hub_bind_host": "127.0.0.1",
    "feishu_enabled": False,
    "feishu_notify_levels": ["question", "warn", "error", "urgent"],
    "feishu_allow_high_risk_remote": True,
    "public_base_url": "",
    "pushcut_enabled": False,
    "pushcut_notify_levels": ["question", "warn", "error", "urgent"],
    "pushcut_allow_high_risk_remote": True,
}

LEVELS = {
    "info": ("default", "short"),
    "success": ("im", "short"),
    "question": ("reminder", "long"),
    "warn": ("reminder", "long"),
    "urgent": ("sms", "long"),
    "error": ("sms", "long"),
}
SOUNDS = {
    "default": "Default",
    "im": "IM",
    "reminder": "Reminder",
    "mail": "Mail",
    "sms": "SMS",
    "alarm": "LoopingAlarm",
    "silent": "Silent",
}
SOUND_FILES = {
    "default": r"C:\Windows\Media\Windows Notify System Generic.wav",
    "im": r"C:\Windows\Media\Windows Notify Messaging.wav",
    "reminder": r"C:\Windows\Media\Windows Notify Calendar.wav",
    "mail": r"C:\Windows\Media\Windows Notify Email.wav",
    "sms": r"C:\Windows\Media\Windows Notify Messaging.wav",
    "alarm": r"C:\Windows\Media\Alarm01.wav",
}


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=path.name + ".", suffix=".tmp", delete=False,
        ) as stream:
            name = stream.name
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(name, path)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)


def load_config(config_path: Path | None = None) -> dict:
    return DEFAULTS | read_json(config_path or CONFIG_PATH)


def load_feishu_secrets(secrets_path: Path | None = None) -> dict:
    return read_json(secrets_path or FEISHU_SECRETS_PATH)


def save_feishu_secrets(data: dict, secrets_path: Path | None = None) -> None:
    write_json(secrets_path or FEISHU_SECRETS_PATH, data)


def load_pushcut_secrets(secrets_path: Path | None = None) -> dict:
    return read_json(secrets_path or PUSHCUT_SECRETS_PATH)


def save_pushcut_secrets(data: dict, secrets_path: Path | None = None) -> None:
    write_json(secrets_path or PUSHCUT_SECRETS_PATH, data)


@contextmanager
def state_transaction(state_path: Path | None = None):
    """Serialize CLI/hook read-modify-write operations without stalling hooks."""
    import msvcrt
    target = state_path or STATE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.with_suffix(".lock").open("a+b") as lock:
        lock.seek(0, 2)
        if not lock.tell():
            lock.write(b"\0")
            lock.flush()
        deadline = time.monotonic() + 0.15
        while True:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Notification state is busy")
                time.sleep(0.01)
        try:
            state = read_json(target)
            state.setdefault("turns", {})
            yield state
            # Keep only the 64 most recently active conversations.
            state["turns"] = dict(sorted(
                state["turns"].items(),
                key=lambda item: item[1].get("started_at", 0),
            )[-64:])
            write_json(target, state)
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
