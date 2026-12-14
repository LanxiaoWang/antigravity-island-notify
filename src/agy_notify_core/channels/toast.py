"""Windows native WinRT Toast notification fallback channel."""
from __future__ import annotations

import base64
import re
import subprocess
import uuid

from ..config_state import FOCUS_URI, LEVELS, SOUNDS, load_config


def ps_literal_content(text: str) -> str:
    """Text for winotify's CDATA inside an expanding PowerShell here-string."""
    raw = str(text).replace("\r\n", "\n").replace("\r", "\n")
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", raw)
    lines = []
    for line in cleaned.split("\n"):
        normalized = " ".join(line.split())
        if normalized.startswith('"@'):
            normalized = '" @' + normalized[2:]
        if normalized:
            lines.append(normalized)
    text = "\n".join(lines)
    return text.replace("]]>", "]]]]><![CDATA[>").replace("`", "``").replace("$", "`$")


def show_toast_winotify(
    title: str,
    message: str,
    level: str,
    sound: str = "silent",
    duration: str | None = None,
    target_uri: str = FOCUS_URI,
    config: dict | None = None,
) -> None:
    import winotify
    from winotify import Notification, audio
    config = config or load_config()
    default_sound, default_duration = LEVELS[level]
    notification = Notification(
        app_id=config["app_id"],
        title=ps_literal_content(title),
        msg=ps_literal_content(message),
        duration=duration or default_duration,
        launch=target_uri,
    )
    notification.tag = "agy-" + uuid.uuid4().hex[:16]
    notification.app_id = str(config["app_id"]).replace("`", "``").replace("$", "`$").replace('"', '`"')
    notification.group = "agy-notify"
    if sound != "silent":
        notification.set_audio(getattr(audio, SOUNDS[sound]), loop=sound == "alarm")
    notification.add_actions(label="切回 AGY", launch=target_uri)

    def run_ps(*, command="", file=""):
        command = "$ErrorActionPreference = 'Stop'\n" + command
        encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
        result = subprocess.run(
            ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=12,
        )
        if result.returncode:
            raise RuntimeError("Windows toast delivery failed: " + result.stderr.decode(errors="replace")[-1500:])

    original = winotify._run_ps
    try:
        winotify._run_ps = run_ps
        notification.show()
    finally:
        winotify._run_ps = original
