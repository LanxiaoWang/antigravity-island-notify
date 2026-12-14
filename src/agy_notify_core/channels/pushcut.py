"""Pushcut Pro webhook & interactive notification channel for Apple Watch / iOS."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from .feishu import _format_target, _redact_text

_PUSHCUT_URL_KEY_RE = re.compile(r"(https?://api\.pushcut\.io/)([^/]+)(/.*)")


def make_action_token(hub_token: str, event_id: str, action: str) -> str:
    """Derive a scoped HMAC token valid only for resolving one event/action pair."""
    key = str(hub_token or "").encode("utf-8")
    if not key or not event_id:
        return ""
    act = (action or "submit").strip().lower()
    msg = f"pushcut-action:{event_id}:{act}".encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()[:32]


def mask_pushcut_url(url: str) -> str:
    """Mask the API secret segment of a Pushcut webhook URL."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    m = _PUSHCUT_URL_KEY_RE.match(raw)
    if m:
        sec = m.group(2)
        masked = ("***" + sec[-4:]) if len(sec) > 4 else "***"
        return f"{m.group(1)}{masked}{m.group(3)}"
    if len(raw) > 16:
        return raw[:12] + "***" + raw[-4:]
    return "***"


def build_pushcut_payload(
    event: dict,
    *,
    public_base_url: str = "",
    hub_token: str = "",
    allow_high_risk_remote: bool = True,
    sound: str = "system",
) -> dict:
    """Build a Pushcut webhook JSON payload with optional Watch one-tap actions."""
    ev_type = str(event.get("type") or "info")
    ev_id = str(event.get("event_id") or "")
    conv_title = str(event.get("conversation_title") or "").strip()
    message = _redact_text(str(event.get("message") or ""), max_len=240).strip()
    meta = event.get("meta") if isinstance(event.get("meta"), dict) else {}
    base = str(public_base_url or "").strip().rstrip("/")
    console_url = f"{base}/" if base else ""

    if ev_type == "approval":
        risk = str(meta.get("risk_level") or "medium").lower()
        title = "🔴 AGY 高危审批" if risk == "high" else "⚠️ AGY 审批请求"
        parts: list[str] = []
        if conv_title:
            parts.append(f"[{conv_title}]")
        if message:
            parts.append(message)
        reason = _redact_text(str(meta.get("reason") or ""), max_len=120).strip()
        if reason:
            parts.append(f"原因: {reason}")
        targets = meta.get("targets") if isinstance(meta.get("targets"), list) else []
        if targets:
            rendered = [_format_target(t) for t in targets[:2]]
            suffix = f" 等{len(targets)}项" if len(targets) > 2 else ""
            parts.append("目标: " + "; ".join(rendered) + suffix)
        cmd = _redact_text(str(meta.get("command") or ""), max_len=140).strip()
        if cmd:
            parts.append(f"命令: {cmd}")
        body_text = "\n".join(parts) or "请在 AGY 中确认操作"

        payload: dict[str, Any] = {
            "title": title,
            "text": _redact_text(body_text, max_len=450),
            "sound": sound or "system",
            "isTimeSensitive": True,
        }
        if console_url:
            payload["defaultAction"] = {"name": "打开控制台", "url": console_url}
        if base and ev_id:
            actions: list[dict[str, Any]] = []
            if risk != "high" or allow_high_risk_remote:
                encoded_id = urllib.parse.quote(ev_id, safe="")
                submit_tok = make_action_token(hub_token, ev_id, "submit")
                skip_tok = make_action_token(hub_token, ev_id, "skip")
                submit_qs = f"&action_token={urllib.parse.quote(submit_tok)}" if submit_tok else ""
                skip_qs = f"&action_token={urllib.parse.quote(skip_tok)}" if skip_tok else ""
                actions.append({
                    "name": "✅ 允许",
                    "url": f"{base}/api/approvals/{encoded_id}/resolve?action=submit&source=pushcut{submit_qs}",
                    "urlBackgroundOptions": {
                        "httpMethod": "POST",
                        "httpContentType": "application/json",
                        "httpBody": json.dumps({"action": "submit", "source": "pushcut"}),
                    },
                })
                actions.append({
                    "name": "❌ 拒绝",
                    "url": f"{base}/api/approvals/{encoded_id}/resolve?action=skip&source=pushcut{skip_qs}",
                    "urlBackgroundOptions": {
                        "httpMethod": "POST",
                        "httpContentType": "application/json",
                        "httpBody": json.dumps({"action": "skip", "source": "pushcut"}),
                    },
                })
            if console_url:
                actions.append({"name": "🌐 控制台", "url": console_url})
            if actions:
                payload["actions"] = actions
        return payload

    raw_title = str(event.get("title") or "Antigravity").strip()
    if conv_title and conv_title not in raw_title:
        notif_title = f"{raw_title} · {conv_title}"
    else:
        notif_title = raw_title
    payload = {
        "title": notif_title[:120],
        "text": message or "Antigravity 通知",
        "sound": sound or "system",
    }
    if str(event.get("level") or "").lower() in ("urgent", "error", "question"):
        payload["isTimeSensitive"] = True
    if console_url:
        payload["defaultAction"] = {"name": "打开控制台", "url": console_url}
    return payload


class PushcutChannel:
    """HTTP webhook sender for Pushcut Pro (Apple Watch / iOS)."""

    def __init__(
        self,
        *,
        webhook_url: str = "",
        public_base_url: str = "",
        hub_token: str = "",
        allow_high_risk_remote: bool = True,
        sound: str = "system",
        timeout_sec: float = 6.0,
    ):
        self.webhook_url = str(webhook_url or "").strip()
        self.public_base_url = str(public_base_url or "").strip().rstrip("/")
        self.hub_token = str(hub_token or "").strip()
        self.allow_high_risk_remote = bool(allow_high_risk_remote)
        self.sound = str(sound or "system").strip()
        self.timeout_sec = float(timeout_sec)

    def is_configured(self) -> bool:
        return self.webhook_url.startswith(("http://", "https://"))

    def status(self) -> dict:
        return {
            "configured": self.is_configured(),
            "webhook_url": mask_pushcut_url(self.webhook_url),
            "public_base_url": self.public_base_url,
            "allow_high_risk_remote": self.allow_high_risk_remote,
        }

    def send_event(self, event: dict) -> dict:
        if not self.is_configured():
            return {"ok": False, "error": "not_configured"}
        payload = build_pushcut_payload(
            event,
            public_base_url=self.public_base_url,
            hub_token=self.hub_token,
            allow_high_risk_remote=self.allow_high_risk_remote,
            sound=self.sound,
        )
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.webhook_url,
            data=raw,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                resp_text = resp.read().decode("utf-8", "replace")
                return {
                    "ok": 200 <= resp.status < 300,
                    "status": resp.status,
                    "response": resp_text[:300],
                }
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            return {"ok": False, "status": exc.code, "error": f"http_{exc.code}: {err_body}"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
