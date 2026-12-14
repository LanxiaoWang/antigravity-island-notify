"""Selective Antigravity notifications, Hub client, and hook/CLI entrypoint."""
from __future__ import annotations

import argparse
import base64
from datetime import datetime
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from agy_notify_core import cdp_bridge as _cdp  # noqa: E402
from agy_notify_core import config_state as _cfg  # noqa: E402
from agy_notify_core import hub_server as _hub  # noqa: E402
from agy_notify_core import win_focus as _win_focus  # noqa: E402
from agy_notify_core.channels import feishu as _feishu  # noqa: E402
from agy_notify_core.channels import island as _island  # noqa: E402
from agy_notify_core.channels import pushcut as _pushcut  # noqa: E402
from agy_notify_core.channels import toast as _toast  # noqa: E402

SCRIPT = Path(__file__).resolve()
CONFIG_PATH = _cfg.CONFIG_PATH
STATE_PATH = _cfg.STATE_PATH
ACTIVE_SESSION_PATH = _cfg.ACTIVE_SESSION_PATH
BRAIN_ROOT = _cfg.BRAIN_ROOT
DEVTOOLS_PORT_FILE = _cfg.DEVTOOLS_PORT_FILE
PROTOCOL_KEY = _cfg.PROTOCOL_KEY
FOCUS_URI = _cfg.FOCUS_URI
AGY_EXE = _cfg.AGY_EXE
UUID_RE = _cfg.UUID_RE
DEFAULTS = _cfg.DEFAULTS
ISLAND_STATE_PATH = _cfg.ISLAND_STATE_PATH
ISLAND_LOCK_PATH = _cfg.ISLAND_LOCK_PATH
ISLAND_SCRIPT = _cfg.ISLAND_SCRIPT
HUB_STATE_PATH = _cfg.HUB_STATE_PATH
HUB_LOCK_PATH = _cfg.HUB_LOCK_PATH
FEISHU_SECRETS_PATH = _cfg.FEISHU_SECRETS_PATH
PUSHCUT_SECRETS_PATH = _cfg.PUSHCUT_SECRETS_PATH
LEVELS = _cfg.LEVELS
SOUNDS = _cfg.SOUNDS
SOUND_FILES = _cfg.SOUND_FILES

WINDOWPLACEMENT = _win_focus.WINDOWPLACEMENT
_JS_FIND_INNERMOST_APPROVAL_CARD = _cdp._JS_FIND_INNERMOST_APPROVAL_CARD
_JS_BACKGROUND_CASCADE_RPC = _cdp._JS_BACKGROUND_CASCADE_RPC
read_json = _cfg.read_json
write_json = _cfg.write_json
ps_literal_content = _toast.ps_literal_content
play_sound_hardware = _win_focus.play_sound_hardware
activate_conversation_uia = _win_focus.activate_conversation_uia
app_id_status = _win_focus.app_id_status
_ws_send = _cdp._ws_send
_recv_exact = _cdp._recv_exact
_ws_recv = _cdp._ws_recv


def load_config() -> dict:
    return _cfg.load_config(CONFIG_PATH)


def load_feishu_secrets() -> dict:
    return _cfg.load_feishu_secrets(FEISHU_SECRETS_PATH)


def save_feishu_secrets(data: dict) -> None:
    _cfg.save_feishu_secrets(data, FEISHU_SECRETS_PATH)


def load_pushcut_secrets() -> dict:
    return _cfg.load_pushcut_secrets(PUSHCUT_SECRETS_PATH)


def save_pushcut_secrets(data: dict) -> None:
    _cfg.save_pushcut_secrets(data, PUSHCUT_SECRETS_PATH)


def state_transaction():
    return _cfg.state_transaction(STATE_PATH)


def _ws_recv_reply(sock: socket.socket, target_id: int = 1) -> dict:
    return _cdp._ws_recv_reply(sock, target_id=target_id, ws_recv_fn=_ws_recv)


class Windows(_win_focus.Windows):
    def __init__(self):
        super().__init__(
            parse_focus_uri_fn=parse_focus_uri,
            activate_cdp_fn=lambda cid, title: activate_conversation_cdp(cid, title),
            activate_uia_fn=lambda hwnd, cid, title: activate_conversation_uia(hwnd, cid, title),
        )


def is_island_running() -> tuple[bool, int, str]:
    return _island.is_island_running(state_path=ISLAND_STATE_PATH)


def ensure_island_daemon() -> tuple[bool, int, str]:
    return _island.ensure_island_daemon(
        state_path=ISLAND_STATE_PATH,
        lock_path=ISLAND_LOCK_PATH,
        island_script=ISLAND_SCRIPT,
        is_running_fn=is_island_running,
    )


def dispatch_island_event(event_type: str, payload: dict) -> bool:
    return _island.dispatch_island_event(event_type, payload, ensure_fn=ensure_island_daemon)


def dismiss_island_daemon() -> bool:
    return _island.dismiss_island_daemon(is_running_fn=is_island_running)


def dismiss_island_event(event_id: str) -> bool:
    return _island.dismiss_island_event(event_id, is_running_fn=is_island_running)


def reload_island_config() -> bool:
    return _island.reload_island_config(is_running_fn=is_island_running)


def island_status() -> dict:
    return _island.island_status(state_path=ISLAND_STATE_PATH, is_running_fn=is_island_running)


def is_hub_running() -> tuple[bool, int, str]:
    return _hub.is_hub_running(state_path=HUB_STATE_PATH)


def ensure_hub_daemon() -> tuple[bool, int, str]:
    return _hub.ensure_hub_daemon(
        state_path=HUB_STATE_PATH,
        lock_path=HUB_LOCK_PATH,
        script_path=SCRIPT,
        is_running_fn=is_hub_running,
    )


def dispatch_hub_event(payload: dict) -> dict | None:
    return _hub.dispatch_hub_event(payload, ensure_fn=ensure_hub_daemon)


def resolve_hub_event(
    event_id: str,
    action: str = "submit",
    source: str = "cli",
    caller_hwnd: int = 0,
) -> dict | None:
    return _hub.resolve_hub_event(
        event_id,
        action=action,
        source=source,
        caller_hwnd=caller_hwnd,
        is_running_fn=is_hub_running,
    )


def dismiss_hub_event(event_id: str, source: str = "api") -> bool:
    return _hub.dismiss_hub_event(event_id, source=source, is_running_fn=is_hub_running)


def reload_hub_config() -> bool:
    return _hub.reload_hub_config(is_running_fn=is_hub_running)


def stop_hub_daemon() -> bool:
    return _hub.stop_hub_daemon(is_running_fn=is_hub_running)


def hub_status() -> dict:
    return _hub.hub_status(state_path=HUB_STATE_PATH, is_running_fn=is_hub_running)


def check_pending_approval_cdp(conversation_id: str = "") -> dict:
    return _cdp.check_pending_approval_cdp(
        conversation_id,
        devtools_port_file=DEVTOOLS_PORT_FILE,
        ws_send_fn=_ws_send,
        ws_recv_reply_fn=_ws_recv_reply,
    )


def resolve_approval_cdp(
    conversation_id: str = "",
    title: str = "",
    action: str = "submit",
    caller_hwnd: int = 0,
    expected_command: str = "",
) -> dict:
    return _cdp.resolve_approval_cdp(
        conversation_id,
        title=title,
        action=action,
        caller_hwnd=caller_hwnd,
        expected_command=expected_command,
        devtools_port_file=DEVTOOLS_PORT_FILE,
        ws_send_fn=_ws_send,
        ws_recv_reply_fn=_ws_recv_reply,
        windows_cls=Windows,
    )


def activate_conversation_cdp(conversation_id: str = "", title: str = "") -> dict:
    return _cdp.activate_conversation_cdp(
        conversation_id,
        title=title,
        devtools_port_file=DEVTOOLS_PORT_FILE,
        ws_send_fn=_ws_send,
        ws_recv_fn=_ws_recv,
    )


def build_focus_uri(conversation_id: str = "", title: str = "") -> str:
    cid = (conversation_id or "").strip().strip("/")
    return f"{FOCUS_URI}/{cid}" if cid else FOCUS_URI


def parse_focus_uri(uri: str | None) -> tuple[str, str]:
    if not uri:
        return "", ""
    try:
        parsed = urllib.parse.urlparse(uri)
        qs = urllib.parse.parse_qs(parsed.query)
        cid = qs.get("conversationId", [""])[0].strip()
        title = qs.get("title", [""])[0].strip()
        if not cid and parsed.path and parsed.path.strip("/"):
            cid = urllib.parse.unquote(parsed.path.strip("/")).strip()
        if cid and not title and BRAIN_ROOT.is_dir():
            tf = BRAIN_ROOT / cid / ".system_generated" / "logs" / "transcript.jsonl"
            if tf.is_file():
                title = extract_conversation_title(tf)
        return cid, title
    except Exception:
        return "", ""


def extract_conversation_title(transcript_file: Path) -> str:
    """Extract a short title hint from the first user prompt in transcript.jsonl."""
    try:
        with transcript_file.open("r", encoding="utf-8-sig", errors="replace") as stream:
            for _ in range(25):
                line = stream.readline()
                if not line:
                    break
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("type") in ("USER_INPUT", "USER_EXPLICIT") and isinstance(ev.get("content"), str):
                    raw = ev["content"]
                    m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", raw, flags=re.S)
                    text = m.group(1) if m else raw
                    text = " ".join(text.strip().splitlines()[:1]).strip()
                    if text:
                        return text[:40]
    except OSError:
        pass
    return ""


def resolve_conversation(
    conversation_id: str | None = None,
    transcript_path: str | None = None,
) -> tuple[str, str]:
    """Return (conversation_id, title_hint) from explicit args, freshest PreInvocation session, state, or brain dir."""
    cid = (conversation_id or os.environ.get("AGY_CONVERSATION_ID") or "").strip()
    tpath = Path(transcript_path) if transcript_path else None
    if not cid and transcript_path:
        m = UUID_RE.search(str(transcript_path))
        if m:
            cid = m.group(0).lower()

    if not cid:
        candidates: list[tuple[float, str, Path | None]] = []

        # 1. PreInvocation live heartbeat written by session heartbeat hook on every turn
        active_sess = read_json(ACTIVE_SESSION_PATH)
        sess_cid = str(active_sess.get("conversation_id") or "").strip()
        if sess_cid:
            sess_tp = Path(active_sess["transcript_path"]) if active_sess.get("transcript_path") else None
            sess_ts = float(active_sess.get("updated_at") or 0.0)
            if not sess_ts and sess_tp and sess_tp.is_file():
                try:
                    sess_ts = sess_tp.stat().st_mtime
                except OSError:
                    sess_ts = 0.0
            candidates.append((sess_ts, sess_cid, sess_tp))

        # 2. agy-notify's own state_path active record (stamped against its transcript mtime if available)
        st = read_json(STATE_PATH)
        st_cid = str(st.get("active_conversation_id") or "").strip()
        if st_cid:
            st_tp = Path(st["active_transcript_path"]) if st.get("active_transcript_path") else None
            st_ts = 0.0
            if st_tp and st_tp.is_file():
                try:
                    st_ts = st_tp.stat().st_mtime
                except OSError:
                    st_ts = 0.0
            elif STATE_PATH.is_file():
                try:
                    st_ts = STATE_PATH.stat().st_mtime
                except OSError:
                    st_ts = 0.0
            candidates.append((st_ts, st_cid, st_tp))

        # 3. Latest transcript.jsonl inside BRAIN_ROOT
        if BRAIN_ROOT.is_dir():
            try:
                for child in BRAIN_ROOT.iterdir():
                    if child.is_dir() and UUID_RE.fullmatch(child.name):
                        tf = child / ".system_generated" / "logs" / "transcript.jsonl"
                        if tf.is_file():
                            try:
                                candidates.append((tf.stat().st_mtime, child.name.lower(), tf))
                            except OSError:
                                pass
            except OSError:
                pass

        if candidates:
            candidates.sort(key=lambda item: item[0], reverse=True)
            _, cid, cand_tp = candidates[0]
            if not tpath and cand_tp:
                tpath = cand_tp

    if cid and not tpath and BRAIN_ROOT.is_dir():
        candidate = BRAIN_ROOT / cid / ".system_generated" / "logs" / "transcript.jsonl"
        if candidate.is_file():
            tpath = candidate

    title = extract_conversation_title(tpath) if tpath and tpath.is_file() else ""
    return cid, title


def spawn_sound(sound: str) -> None:
    _win_focus.spawn_sound(sound, script_path=SCRIPT)


def is_focused() -> bool:
    return Windows().foreground()["is_antigravity"]


def protocol_command() -> str:
    return _win_focus.protocol_command(script_path=SCRIPT)


def protocol_status() -> dict:
    return _win_focus.protocol_status(script_path=SCRIPT)


def register_protocol() -> dict:
    return _win_focus.register_protocol(script_path=SCRIPT)


def ensure_protocol() -> None:
    _win_focus.ensure_protocol(script_path=SCRIPT)


def show_toast_winotify(
    title: str,
    message: str,
    level: str,
    sound: str = "silent",
    duration: str | None = None,
    target_uri: str = FOCUS_URI,
    config: dict | None = None,
) -> None:
    _toast.show_toast_winotify(
        title,
        message,
        level,
        sound=sound,
        duration=duration,
        target_uri=target_uri,
        config=config or load_config(),
    )


def show_toast(
    title: str,
    message: str,
    level: str,
    sound: str | None = None,
    duration: str | None = None,
    conversation_id: str | None = None,
    transcript_path: str | None = None,
    meta: dict | None = None,
    event_type: str | None = None,
) -> None:
    ensure_protocol()
    config = load_config()
    default_sound, _ = LEVELS[level]
    sound = sound or default_sound
    cid, ctitle = resolve_conversation(conversation_id, transcript_path)
    target_uri = build_focus_uri(cid, ctitle)

    if sound != "silent":
        spawn_sound(sound)

    ev_type = event_type
    if not ev_type:
        if meta and (meta.get("kind") in ("delete_ask", "tool_delete", "git", "approval") or "targets" in meta):
            ev_type = "approval"
        elif level == "question" and ("待你批准" in title or "批准操作" in title):
            ev_type = "approval"
        else:
            ev_type = level

    event_payload = {
        "event_id": uuid.uuid4().hex[:16],
        "type": ev_type,
        "title": title,
        "message": message,
        "level": level,
        "conversation_id": cid or conversation_id or "",
        "conversation_title": ctitle or "",
        "uri": target_uri,
        "meta": meta or {},
        "sound": sound,
        "duration": duration,
    }

    if config.get("hub_enabled", True) and dispatch_hub_event(event_payload):
        return

    if config.get("ui_mode") == "island":
        if dispatch_island_event(ev_type, event_payload):
            return

    show_toast_winotify(
        title,
        message,
        level,
        sound=sound,
        duration=duration,
        target_uri=target_uri,
        config=config,
    )


def spawn_toast(
    title: str,
    message: str,
    level: str,
    conversation_id: str | None = None,
    transcript_path: str | None = None,
) -> None:
    interpreter = Path(sys.executable).with_name("pythonw.exe")
    if not interpreter.is_file():
        interpreter = Path(sys.executable)
    cmd = [
        str(interpreter), str(SCRIPT), "_toast",
        "--title", title, "--message", message, "--level", level,
    ]
    if conversation_id:
        cmd.extend(["--conversation-id", conversation_id])
    if transcript_path:
        cmd.extend(["--transcript-path", transcript_path])
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS,
        close_fds=True,
    )


def timestamp(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value / 1000 if value > 100_000_000_000 else float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            try:
                return timestamp(float(value))
            except ValueError:
                pass
    if isinstance(value, dict) and "seconds" in value:
        return float(value["seconds"]) + float(value.get("nanos", 0)) / 1e9
    return None


def transcript_info(path: str | None) -> tuple[float | None, str]:
    """Read a bounded tail, never load an entire conversation into the hook."""
    if not path:
        return None, ""
    try:
        with Path(path).open("rb") as stream:
            stream.seek(0, 2)
            size = stream.tell()
            stream.seek(max(0, size - 262144))
            if size > 262144:
                stream.readline()  # discard a partial first JSONL record
            lines = stream.read(262144).decode("utf-8-sig", errors="replace").splitlines()
    except OSError:
        return None, ""
    started = None
    summary = ""
    for line in reversed(lines):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "PLANNER_RESPONSE" and not summary and isinstance(event.get("content"), str):
            summary = clean_summary(event["content"])
        if kind in ("USER_EXPLICIT", "USER_INPUT", "USER_MESSAGE") or event.get("role") == "user":
            started = timestamp(event.get("timestamp") or event.get("createdAt"))
            break
    return started, summary


def clean_summary(content: str) -> str:
    content = re.sub(r"```.*?```", " ", content, flags=re.S)
    content = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", content)
    content = re.sub(r"[`*_#>~]", "", content)
    return " ".join(content.split())[:80]


def session_key(payload: dict) -> str:
    return str(
        payload.get("transcriptPath")
        or payload.get("conversationId")
        or payload.get("sessionId")
        or "default"
    ).casefold()


def already_notified(state: dict, turn: dict, now: float, config: dict) -> bool:
    return bool(turn.get("notified_at")) or (
        0 <= now - state.get("last_sent_at", 0) <= config["dedup_window_sec"]
    )


def mark_notified(state: dict, turn: dict, now: float) -> None:
    turn["notified_at"] = now
    state["last_sent_at"] = now


def handle_hook(event: str, payload: dict) -> None:
    config = load_config()
    now = time.time()
    key = session_key(payload)
    if event == "pre_invocation":
        if payload.get("invocationNum") == 1:
            with state_transaction() as state:
                state["turns"][key] = {"started_at": now}
                state["active_key"] = key
        return
    if not config["enabled"]:
        return
    if event == "pre_tool":
        call = payload.get("toolCall") or {}
        if call.get("name") != "ask_question" or not config["notify_on_question"]:
            return
        if config["skip_question_when_focused"] and is_focused():
            return
        args = call.get("args") or {}
        if isinstance(args, str):
            args = json.loads(args)
        questions = args.get("questions") or []
        message = questions[0].get("question", "") if questions else ""
        if not message:
            return
        with state_transaction() as state:
            turn = state["turns"].setdefault(key, {"started_at": now})
            if turn.get("last_question") == message and already_notified(state, turn, now, config):
                return
            if payload.get("conversationId"):
                state["active_conversation_id"] = str(payload["conversationId"])
            if payload.get("transcriptPath"):
                state["active_transcript_path"] = str(payload["transcriptPath"])
            spawn_toast("Antigravity · 需要你确认", str(message), "question")
            turn["last_question"] = message
            mark_notified(state, turn, now)
        return
    reason = payload.get("terminationReason")
    if payload.get("fullyIdle") is not True or reason == "USER_CANCELED":
        return
    is_error = reason in ("ERROR", "MAX_INVOCATIONS", "MAX_TOKEN_BUDGET_EXCEEDED")
    if is_error:
        if not config["notify_on_error"]:
            return
    elif reason != "NO_TOOL_CALL" or not config["smart_stop_enabled"]:
        return
    if config["skip_stop_when_focused"] and is_focused():
        return
    prompt_time, summary = transcript_info(payload.get("transcriptPath"))
    with state_transaction() as state:
        turn = state["turns"].get(key, {})
        if prompt_time and prompt_time > turn.get("started_at", 0) + 1:
            turn = {"started_at": prompt_time}
        state["turns"][key] = turn
        if already_notified(state, turn, now, config):
            return
        if is_error:
            level = "error" if reason == "ERROR" else "warn"
            message = clean_summary(str(payload.get("error") or reason))
            title = "Antigravity · 任务需要处理"
        else:
            started = turn.get("started_at") or prompt_time
            if started is None or now - started < config["min_duration_sec"]:
                return
            message = f"耗时 {round(now - started)}s · {summary or '任务已完成'}"
            title, level = "Antigravity · 已完成", "success"
        if payload.get("conversationId"):
            state["active_conversation_id"] = str(payload["conversationId"])
        if payload.get("transcriptPath"):
            state["active_transcript_path"] = str(payload["transcriptPath"])
        spawn_toast(title, message, level)
        mark_notified(state, turn, now)


def run_hook(event: str) -> int:
    """Bound stdin, state I/O and hook processing; always release the agent loop."""
    def work():
        try:
            if sys.stdin is None or sys.stdin.isatty():
                payload = {}
            else:
                chunks = []
                payload = {}
                while chunk := os.read(sys.stdin.fileno(), 65536):
                    chunks.append(chunk)
                    try:
                        raw = b"".join(chunks).decode("utf-8-sig", errors="replace").strip()
                        if raw:
                            parsed = json.loads(raw)
                            if isinstance(parsed, dict):
                                payload = parsed
                            break
                    except ValueError:
                        continue
            handle_hook(event, payload if isinstance(payload, dict) else {})
        except Exception:
            pass

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(1.2)
    print(json.dumps({"decision": "allow"} if event == "pre_tool" else {}), flush=True)
    os._exit(0)


def send(
    title: str,
    message: str,
    level="info",
    sound=None,
    duration=None,
    skip_if_focused=False,
    transcript_path=None,
    conversation_id=None,
) -> dict:
    config = load_config()
    if not config["enabled"]:
        return {"sent": False, "reason": "muted"}
    if skip_if_focused and is_focused():
        return {"sent": False, "reason": "focused"}
    cid, _ = resolve_conversation(conversation_id, transcript_path)
    token = uuid.uuid4().hex
    with state_transaction() as state:
        if transcript_path or conversation_id:
            key = session_key({"transcriptPath": transcript_path, "conversationId": conversation_id})
        else:
            key = state.get("active_key", "default")
        turn = state["turns"].setdefault(key, {"started_at": time.time()})
        previous_turn = dict(turn)
        previous_last = state.get("last_sent_at", 0)
        mark_notified(state, turn, time.time())
        turn["send_token"] = token
    try:
        show_toast(
            title,
            message,
            level,
            sound,
            duration,
            conversation_id=cid or conversation_id,
            transcript_path=transcript_path,
        )
    except Exception:
        with state_transaction() as state:
            turn = state["turns"].get(key, {})
            if turn.get("send_token") == token:
                reserved_at = turn["notified_at"]
                state["turns"][key] = previous_turn
                if state.get("last_sent_at") == reserved_at:
                    state["last_sent_at"] = previous_last
        raise
    out = {"sent": True, "app_id": config["app_id"], "level": level}
    if cid:
        out["conversation_id"] = cid
    return out


def handle_approval(
    message: str,
    conversation_id: str | None = None,
    transcript_path: str | None = None,
    meta_b64: str | None = None,
) -> int:
    """Non-blocking desktop reminder for a PreToolUse force_ask card."""
    try:
        config = load_config()
        if not config["enabled"] or not config["notify_on_approval"]:
            return 0
        if config["skip_approval_when_focused"] and is_focused():
            return 0
        now = time.time()
        should_show = False
        meta = None
        if meta_b64:
            try:
                meta = json.loads(base64.b64decode(meta_b64).decode("utf-8"))
            except Exception:
                meta = None
        with state_transaction() as state:
            key = session_key({
                "transcriptPath": transcript_path,
                "conversationId": conversation_id,
            })
            turn = state["turns"].setdefault(key, {"started_at": now})
            last_app_at = float(turn.get("last_approval_at") or 0)
            if turn.get("last_approval") == message and (0 <= now - last_app_at <= 3.0):
                return 0
            turn["last_approval"] = message
            turn["last_approval_at"] = now
            state["last_sent_at"] = now
            if conversation_id:
                state["active_conversation_id"] = str(conversation_id)
            if transcript_path:
                state["active_transcript_path"] = str(transcript_path)
            should_show = True
        if should_show:
            show_toast(
                "Antigravity · 待你批准操作",
                message,
                "question",
                conversation_id=conversation_id,
                transcript_path=transcript_path,
                meta=meta,
                event_type="approval",
            )
        return 0
    except Exception:
        return 0


def boolean(value: str) -> bool:
    if value.lower() not in ("true", "false"):
        raise argparse.ArgumentTypeError("Use true or false")
    return value.lower() == "true"


def nonnegative(value: str) -> float:
    number = float(value)
    if not 0 <= number < float("inf"):
        raise argparse.ArgumentTypeError("Use a finite nonnegative number")
    return number


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("send", "_toast"):
        p = commands.add_parser(command)
        p.add_argument("--title", "-t", default="Antigravity")
        p.add_argument("--message", "-m", required=True)
        p.add_argument("--level", "-l", choices=LEVELS, default="info")
        p.add_argument("--sound", choices=SOUNDS)
        p.add_argument("--duration", choices=("short", "long"))
        p.add_argument("--skip-if-focused", action="store_true")
        p.add_argument("--conversation-id", help="Target Antigravity conversation UUID for click-to-jump")
        p.add_argument("--transcript-path", help="Bind an explicit send to a particular concurrent conversation")
    p_snd = commands.add_parser("_play_sound")
    p_snd.add_argument("--sound", choices=SOUNDS, default="default")
    p = commands.add_parser("approval")
    p.add_argument("--message", "-m", required=True)
    p.add_argument("--conversation-id")
    p.add_argument("--transcript-path")
    p.add_argument("--meta-b64", help="Base64-encoded structured metadata JSON")
    p = commands.add_parser("hook")
    p.add_argument("event", choices=("pre_invocation", "pre_tool", "stop"))
    commands.add_parser("focus").add_argument("uri", nargs="?")
    commands.add_parser("register-protocol")
    commands.add_parser("status")
    p = commands.add_parser("config")
    p.add_argument("--min-duration", type=nonnegative)
    p.add_argument("--mute", type=boolean)
    p.add_argument("--smart-stop", type=boolean)
    p.add_argument("--always-notify-question", type=boolean)
    p.add_argument("--always-notify-approval", type=boolean)
    p.add_argument("--ui-mode", choices=("island", "toast"))
    p.add_argument("--direct-submit", choices=("safe", "all", "off"))
    p.add_argument("--hub-enabled", type=boolean)
    p.add_argument("--hub-bind")
    p.add_argument("--hub-port", type=int)
    p.add_argument("--feishu-enabled", type=boolean)
    p.add_argument("--feishu-allow-high-risk", type=boolean)
    p.add_argument("--public-url")
    p.add_argument("--pushcut-enabled", type=boolean)
    p.add_argument("--pushcut-allow-high-risk", type=boolean)

    p_res = commands.add_parser("resolve-approval")
    p_res.add_argument("--conversation-id", default="")
    p_res.add_argument("--action", choices=("submit", "skip"), default="submit")
    p_res.add_argument("--caller-hwnd", type=int, default=0)
    p_res.add_argument("--expected-command-b64", default="")

    p_rev = commands.add_parser("resolve-event")
    p_rev.add_argument("--event-id", default="")
    p_rev.add_argument("--action", choices=("submit", "skip"), default="submit")
    p_rev.add_argument("--source", default="cli")
    p_rev.add_argument("--caller-hwnd", type=int, default=0)
    p_rev.add_argument("--conversation-id", default="")
    p_rev.add_argument("--expected-command-b64", default="")

    p_chk = commands.add_parser("check-approval")
    p_chk.add_argument("--conversation-id", default="")
    commands.add_parser("island-dismiss")
    commands.add_parser("island-status")

    p_hd = commands.add_parser("_hub_daemon")
    p_hd.add_argument("--bind", default="")
    p_hd.add_argument("--port", type=int, default=0)
    commands.add_parser("hub-start")
    commands.add_parser("hub-stop")
    commands.add_parser("hub-status")

    p_fs = commands.add_parser("feishu-setup")
    p_fs.add_argument("--app-id")
    p_fs.add_argument("--app-secret")
    p_fs.add_argument("--receive-id")
    p_fs.add_argument("--receive-id-type", choices=("open_id", "chat_id", "user_id"))
    p_fs.add_argument("--domain")
    p_fs.add_argument("--enable", type=boolean)
    commands.add_parser("feishu-test")

    p_pc = commands.add_parser("pushcut")
    pc_sub = p_pc.add_subparsers(dest="pushcut_action", required=True)
    pc_sub.add_parser("status")
    p_pc_cfg = pc_sub.add_parser("configure")
    p_pc_cfg.add_argument("--webhook-url")
    p_pc_cfg.add_argument("--public-url")
    p_pc_cfg.add_argument("--sound")
    p_pc_cfg.add_argument("--enable", nargs="?", const="true", type=boolean, default=None)
    pc_sub.add_parser("test")

    args = parser.parse_args(argv)
    if args.command == "_hub_daemon":
        return _hub.run_hub_daemon(
            bind_host=args.bind,
            port=args.port,
            state_path=HUB_STATE_PATH,
            config_loader=load_config,
            secrets_loader=load_feishu_secrets,
            pushcut_secrets_loader=load_pushcut_secrets,
        )
    if args.command == "hub-start":
        ok, port, _ = ensure_hub_daemon()
        res = hub_status()
        res["started"] = ok
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if ok else 1
    if args.command == "hub-stop":
        res = {"stopped": stop_hub_daemon()}
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.command == "hub-status":
        print(json.dumps(hub_status(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "feishu-setup":
        sec = load_feishu_secrets()
        if args.app_id is not None:
            sec["app_id"] = args.app_id.strip()
        if args.app_secret is not None:
            sec["app_secret"] = args.app_secret.strip()
        if args.receive_id is not None:
            sec["receive_id"] = args.receive_id.strip()
        if args.receive_id_type is not None:
            sec["receive_id_type"] = args.receive_id_type
        if args.domain is not None:
            sec["domain"] = args.domain.strip().rstrip("/")
        save_feishu_secrets(sec)
        cfg = load_config()
        if args.enable is not None:
            cfg["feishu_enabled"] = args.enable
            write_json(CONFIG_PATH, cfg)
        if is_hub_running()[0]:
            reload_hub_config()
        raw_sec = str(sec.get("app_secret") or "")
        masked_secret = ("***" + raw_sec[-4:]) if len(raw_sec) > 4 else ("***" if raw_sec else "")
        out = {
            "saved": True,
            "secrets_path": str(FEISHU_SECRETS_PATH),
            "app_id": sec.get("app_id") or "",
            "app_secret": masked_secret,
            "receive_id": sec.get("receive_id") or "",
            "receive_id_type": sec.get("receive_id_type") or "open_id",
            "domain": sec.get("domain") or "https://open.feishu.cn",
            "feishu_enabled": bool(cfg.get("feishu_enabled")),
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if args.command == "feishu-test":
        cfg = load_config()
        sec = load_feishu_secrets()
        ch = _feishu.FeishuChannel(
            app_id=str(sec.get("app_id") or ""),
            app_secret=str(sec.get("app_secret") or ""),
            receive_id=str(sec.get("receive_id") or ""),
            receive_id_type=str(sec.get("receive_id_type") or "open_id"),
            domain=str(sec.get("domain") or "https://open.feishu.cn"),
            allow_high_risk_remote=bool(cfg.get("feishu_allow_high_risk_remote", True)),
        )
        res = ch.send_event({
            "event_id": "test-" + uuid.uuid4().hex[:8],
            "type": "info",
            "level": "success",
            "title": "Antigravity · 飞书通道测试",
            "message": "AGY Hub 飞书推送与长连接测试通知：如果收到此卡片，说明应用权限与接收人配置已打通。",
            "conversation_title": "feishu-test",
            "created_at": time.time(),
        })
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    if args.command == "pushcut":
        cfg = load_config()
        sec = load_pushcut_secrets()
        hub_tok = str(read_json(HUB_STATE_PATH).get("token") or "")
        if args.pushcut_action == "status":
            ch = _pushcut.PushcutChannel(
                webhook_url=str(sec.get("webhook_url") or ""),
                public_base_url=str(cfg.get("public_base_url") or sec.get("public_base_url") or ""),
                hub_token=hub_tok,
                allow_high_risk_remote=bool(cfg.get("pushcut_allow_high_risk_remote", True)),
                sound=str(sec.get("sound") or "system"),
            )
            out = ch.status() | {
                "enabled": bool(cfg.get("pushcut_enabled")),
                "secrets_path": str(PUSHCUT_SECRETS_PATH),
                "sound": ch.sound,
            }
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
        if args.pushcut_action == "configure":
            if args.webhook_url is not None:
                sec["webhook_url"] = args.webhook_url.strip()
            if args.sound is not None:
                sec["sound"] = args.sound.strip()
            save_pushcut_secrets(sec)
            cfg_changed = False
            if args.public_url is not None:
                cfg["public_base_url"] = args.public_url.strip().rstrip("/")
                cfg_changed = True
            if args.enable is not None:
                cfg["pushcut_enabled"] = bool(args.enable)
                cfg_changed = True
            if cfg_changed:
                write_json(CONFIG_PATH, cfg)
            if is_hub_running()[0]:
                reload_hub_config()
            ch = _pushcut.PushcutChannel(
                webhook_url=str(sec.get("webhook_url") or ""),
                public_base_url=str(cfg.get("public_base_url") or ""),
                hub_token=hub_tok,
                allow_high_risk_remote=bool(cfg.get("pushcut_allow_high_risk_remote", True)),
                sound=str(sec.get("sound") or "system"),
            )
            out = {
                "saved": True,
                "secrets_path": str(PUSHCUT_SECRETS_PATH),
                "webhook_url": _pushcut.mask_pushcut_url(str(sec.get("webhook_url") or "")),
                "public_base_url": ch.public_base_url,
                "pushcut_enabled": bool(cfg.get("pushcut_enabled")),
                "sound": ch.sound,
            }
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
        ch = _pushcut.PushcutChannel(
            webhook_url=str(sec.get("webhook_url") or ""),
            public_base_url=str(cfg.get("public_base_url") or sec.get("public_base_url") or ""),
            hub_token=hub_tok,
            allow_high_risk_remote=bool(cfg.get("pushcut_allow_high_risk_remote", True)),
            sound=str(sec.get("sound") or "system"),
        )
        res = ch.send_event({
            "event_id": "test-" + uuid.uuid4().hex[:8],
            "type": "approval",
            "level": "question",
            "title": "Antigravity · Apple Watch 测试",
            "message": "AGY Pushcut 通道测试：收到此通知并能展开【允许/拒绝】按钮，说明 Apple Watch 链路已打通。",
            "conversation_title": "pushcut-test",
            "meta": {"risk_level": "medium", "reason": "Apple Watch 一键审批测试"},
            "created_at": time.time(),
        })
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    if args.command == "hook":
        return run_hook(args.event)
    if args.command == "approval":
        return handle_approval(args.message, args.conversation_id, args.transcript_path, args.meta_b64)
    if args.command == "resolve-event":
        hub_res = None
        if args.event_id:
            hub_res = resolve_hub_event(
                args.event_id,
                action=args.action,
                source=args.source,
                caller_hwnd=args.caller_hwnd,
            )
        if isinstance(hub_res, dict):
            if hub_res.get("ok"):
                print(json.dumps(hub_res, ensure_ascii=False, indent=2))
                return 0
            if hub_res.get("error") in ("already_resolved", "in_progress"):
                print(json.dumps(hub_res, ensure_ascii=False, indent=2))
                return 1
            if hub_res.get("error") != "not_found":
                print(json.dumps(hub_res, ensure_ascii=False, indent=2))
                return 1
        exp_cmd = ""
        if getattr(args, "expected_command_b64", None):
            try:
                exp_cmd = base64.b64decode(args.expected_command_b64).decode("utf-8", "replace")
            except Exception:
                exp_cmd = ""
        res = resolve_approval_cdp(
            args.conversation_id,
            action=args.action,
            caller_hwnd=args.caller_hwnd,
            expected_command=exp_cmd,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    if args.command == "resolve-approval":
        exp_cmd = ""
        if getattr(args, "expected_command_b64", None):
            try:
                exp_cmd = base64.b64decode(args.expected_command_b64).decode("utf-8", "replace")
            except Exception:
                exp_cmd = ""
        res = resolve_approval_cdp(
            args.conversation_id,
            action=args.action,
            caller_hwnd=args.caller_hwnd,
            expected_command=exp_cmd,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    if args.command == "check-approval":
        res = check_pending_approval_cdp(args.conversation_id)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.command == "island-dismiss":
        res = {"dismissed": dismiss_island_daemon()}
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.command == "island-status":
        res = island_status()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    try:
        if args.command == "send":
            result = send(
                args.title, args.message, args.level, args.sound, args.duration,
                args.skip_if_focused, args.transcript_path, args.conversation_id,
            )
        elif args.command == "_toast":
            show_toast(
                args.title, args.message, args.level, args.sound, args.duration,
                args.conversation_id, args.transcript_path,
            )
            return 0
        elif args.command == "_play_sound":
            play_sound_hardware(args.sound)
            return 0
        elif args.command == "focus":
            conv_id, _ = parse_focus_uri(args.uri)
            focused = Windows().focus(args.uri)
            out = {"focused": focused}
            if conv_id:
                out["conversation_id"] = conv_id
            try:
                with state_transaction() as state:
                    state["last_focus"] = {
                        "at": time.time(), "uri": args.uri or "",
                        "conversation_id": conv_id, "focused": focused,
                    }
            except Exception:
                pass
            print(json.dumps(out))
            return 0 if focused else 1
        elif args.command == "register-protocol":
            result = register_protocol()
        elif args.command == "status":
            config = load_config()
            result = {
                "config": config,
                "foreground": Windows().foreground(),
                "app_id": app_id_status(config["app_id"]),
                "protocol": protocol_status(),
                "island": island_status(),
                "hub": hub_status(),
            }
        else:
            config = load_config()
            updates = {
                "min_duration_sec": args.min_duration,
                "enabled": None if args.mute is None else not args.mute,
                "smart_stop_enabled": args.smart_stop,
                "skip_question_when_focused": (
                    None if args.always_notify_question is None else not args.always_notify_question
                ),
                "skip_approval_when_focused": (
                    None if args.always_notify_approval is None else not args.always_notify_approval
                ),
                "ui_mode": args.ui_mode,
                "island_direct_submit": args.direct_submit,
                "hub_enabled": args.hub_enabled,
                "hub_bind_host": args.hub_bind,
                "hub_port": args.hub_port,
                "feishu_enabled": args.feishu_enabled,
                "feishu_allow_high_risk_remote": args.feishu_allow_high_risk,
                "public_base_url": None if args.public_url is None else args.public_url.strip().rstrip("/"),
                "pushcut_enabled": args.pushcut_enabled,
                "pushcut_allow_high_risk_remote": args.pushcut_allow_high_risk,
            }
            if any(value is not None for value in updates.values()):
                config.update({key: value for key, value in updates.items() if value is not None})
                write_json(CONFIG_PATH, config)
                if updates.get("island_direct_submit") is not None:
                    reload_island_config()
                if is_hub_running()[0]:
                    reload_hub_config()
            result = config
        print(json.dumps(result, ensure_ascii=True, indent=2))
        return 0
    except Exception as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
