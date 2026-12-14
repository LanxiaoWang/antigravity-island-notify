"""Feishu enterprise self-built bot WebSocket long-connection interactive card channel."""
from __future__ import annotations

import asyncio
from datetime import datetime
import json
import re
import threading
from typing import Any, Callable


_BEARER_RE = re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-+=]+")
_AUTH_HEADER_RE = re.compile(
    r"(?i)(Authorization\s*:\s*(?:(?:Bearer|Basic|Token|ApiKey|Digest)\s+)?)([^\s\"'\r\n,;]+)"
)
_SECRET_KV_RE = re.compile(
    r"(?i)\b((?:api_?key|app_?secret|access_?token|refresh_?token|token|password|passwd|secret)\s*[:=]\s*)([\"']?)([^\s\"';&]+)(\2)"
)


def _redact_text(text: str, max_len: int = 1200) -> str:
    """Redact common credential patterns and bound length cleanly."""
    if not text:
        return ""
    cleaned = _BEARER_RE.sub(r"\1***", str(text))
    cleaned = _AUTH_HEADER_RE.sub(r"\1***", cleaned)
    cleaned = _SECRET_KV_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}***{m.group(4)}", cleaned)
    if max_len > 0 and len(cleaned) > max_len:
        suffix = "\n... [truncated]"
        if max_len <= len(suffix):
            return cleaned[:max_len]
        return cleaned[: max_len - len(suffix)] + suffix
    return cleaned


def _format_ts(ts: Any) -> str:
    try:
        if ts is None:
            return datetime.now().strftime("%H:%M:%S")
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return ""


def _source_label(source: str) -> str:
    mapping = {
        "island": "灵动岛",
        "feishu": "飞书",
        "pushcut": "Apple Watch (Pushcut)",
        "watch": "Apple Watch 快捷指令",
        "web": "Web 控制台",
        "agy": "Antigravity 客户端",
        "cli": "命令行",
        "api": "API",
    }
    return mapping.get((source or "").lower(), source or "其他端")


def _action_label(action: str) -> str:
    mapping = {
        "submit": "已批准",
        "approved": "已批准",
        "skip": "已跳过",
        "skipped": "已跳过",
        "dismiss": "已关闭",
        "resolved_in_agy": "已在 AGY 客户端处理",
    }
    return mapping.get((action or "").lower(), action or "已处理")


def _format_target(target: Any) -> str:
    """Render either a string target path or structured target dict cleanly."""
    if isinstance(target, dict):
        path = str(target.get("path") or target.get("target") or "").strip()
        if not path:
            return str(target)
        tags: list[str] = []
        exists = target.get("exists")
        if target.get("is_dir"):
            tags.append("目录")
        size_str = str(target.get("size_str") or "").strip()
        if size_str and not (exists is False and size_str in ("0 B", "0B")):
            tags.append(size_str)
        if exists is False:
            tags.append("不存在")
        return f"{path} ({', '.join(tags)})" if tags else path
    return str(target)


def build_approval_card(
    event: dict,
    resolved_info: dict | None = None,
    allow_high_risk_remote: bool = True,
) -> dict:
    """Build Feishu interactive card payload for an approval event."""
    meta = event.get("meta") if isinstance(event.get("meta"), dict) else {}
    risk = str(meta.get("risk_level") or "low").lower()
    if risk not in ("low", "warn", "high"):
        risk = "low"

    risk_cfg = {
        "high": ("red", "🔴 高危操作 · 待批准"),
        "warn": ("orange", "🟠 留意操作 · 待批准"),
        "low": ("blue", "🔵 越界操作 · 待批准"),
    }
    template, header_title = risk_cfg[risk]

    cid = str(event.get("conversation_id") or "")
    ctitle = str(event.get("conversation_title") or "").strip()
    conv_display = f"{ctitle} (`{cid[:8]}`)" if ctitle and cid else (ctitle or (f"`{cid[:8]}`" if cid else "当前会话"))

    lines = [f"**会话**: {conv_display}"]
    reason = str(meta.get("reason") or "").strip()
    if reason:
        lines.append(f"**原因**: {_redact_text(reason, 300)}")

    msg = str(event.get("message") or event.get("title") or "").strip()
    if msg:
        lines.append(f"**说明**: {_redact_text(msg, 400)}")

    targets = meta.get("targets") if isinstance(meta.get("targets"), list) else []
    if targets:
        shown = [f"`{_redact_text(_format_target(t), 140)}`" for t in targets[:5]]
        target_str = ", ".join(shown)
        if len(targets) > 5:
            target_str += f" 等共 {len(targets)} 项"
        lines.append(f"**目标**: {target_str}")

    command = str(meta.get("command") or "").strip()
    if command:
        redacted_cmd = _redact_text(command, max_len=1200)
        lines.append(f"**命令/内容**:\n```text\n{redacted_cmd}\n```")

    elements: list[dict] = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": "\n".join(lines),
            },
        }
    ]

    event_id = str(event.get("event_id") or "")
    if resolved_info is not None:
        action = str(resolved_info.get("action") or resolved_info.get("resolved_action") or "resolved")
        source = str(resolved_info.get("source") or resolved_info.get("resolved_by") or "unknown")
        at_str = _format_ts(resolved_info.get("at") or resolved_info.get("resolved_at"))
        approved = action.lower() in ("submit", "approved")
        template = "green" if approved else "grey"
        header_title = f"{'✅' if approved else '⚪'} {_action_label(action)}（{_source_label(source)}）"
        detail = str(resolved_info.get("detail") or resolved_info.get("resolve_detail") or "").strip()
        banner = f"**处理状态**: {_action_label(action)} · 来源 **{_source_label(source)}**"
        if at_str:
            banner += f" · {at_str}"
        if detail:
            banner += f" (`{detail}`)"
        elements.append({"tag": "hr"})
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": banner}})
    else:
        allow_submit = allow_high_risk_remote or risk != "high"
        actions: list[dict] = []
        if allow_submit:
            actions.append({
                "tag": "button",
                "text": {"tag": "plain_text", "content": "✓ 批准 (Submit)"},
                "type": "danger" if risk == "high" else "primary",
                "value": {"event_id": event_id, "action": "submit", "conversation_id": cid},
            })
        else:
            elements.append({
                "tag": "note",
                "elements": [
                    {
                        "tag": "plain_text",
                        "content": "⚠️ 高危操作已禁止远程直批（可在电脑开启 --feishu-allow-high-risk true），请回电脑端确认或先跳过。",
                    }
                ],
            })
        actions.append({
            "tag": "button",
            "text": {"tag": "plain_text", "content": "⏭ 跳过 (Skip)"},
            "type": "default",
            "value": {"event_id": event_id, "action": "skip", "conversation_id": cid},
        })
        elements.append({"tag": "hr"})
        elements.append({"tag": "action", "actions": actions})

    return {
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {
            "template": template,
            "title": {"tag": "plain_text", "content": header_title},
        },
        "elements": elements,
    }


def build_notification_card(event: dict) -> dict:
    """Build Feishu interactive card payload for general notifications."""
    level = str(event.get("level") or "info").lower()
    level_cfg = {
        "success": ("green", "✅ Antigravity · 任务完成"),
        "question": ("blue", "❓ Antigravity · 需要确认"),
        "warn": ("orange", "⚠️ Antigravity · 需要留意"),
        "error": ("red", "❌ Antigravity · 任务异常"),
        "urgent": ("red", "🚨 Antigravity · 紧急提醒"),
    }
    template, default_title = level_cfg.get(level, ("wathet", "ℹ️ Antigravity · 通知"))
    title = str(event.get("title") or default_title)
    cid = str(event.get("conversation_id") or "")
    ctitle = str(event.get("conversation_title") or "").strip()
    conv_display = f"{ctitle} (`{cid[:8]}`)" if ctitle and cid else (ctitle or (f"`{cid[:8]}`" if cid else "当前会话"))
    message = _redact_text(str(event.get("message") or ""), max_len=1200)
    at_str = _format_ts(event.get("created_at"))

    lines = [f"**会话**: {conv_display}"]
    if message:
        lines.append(f"\n{message}")
    if at_str:
        lines.append(f"\n*时间: {at_str}*")

    return {
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {
            "template": template,
            "title": {"tag": "plain_text", "content": title[:60]},
        },
        "elements": [
            {
                "tag": "div",
                "text": {"tag": "lark_md", "content": "\n".join(lines)},
            }
        ],
    }


class FeishuChannel:
    """Feishu OpenAPI messaging + WS card action callback client."""

    def __init__(
        self,
        app_id: str = "",
        app_secret: str = "",
        receive_id: str = "",
        receive_id_type: str = "open_id",
        domain: str = "https://open.feishu.cn",
        allow_high_risk_remote: bool = True,
        client: Any = None,
        ws_client_factory: Callable[..., Any] | None = None,
    ):
        self.app_id = (app_id or "").strip()
        self.app_secret = (app_secret or "").strip()
        self.receive_id = (receive_id or "").strip()
        self.receive_id_type = (receive_id_type or "open_id").strip() or "open_id"
        self.domain = (domain or "https://open.feishu.cn").strip().rstrip("/")
        self.allow_high_risk_remote = bool(allow_high_risk_remote)
        self._client = client
        self._ws_client_factory = ws_client_factory
        self._ws_lock = threading.Lock()
        self._ws_thread: threading.Thread | None = None
        self._ws_loop: asyncio.AbstractEventLoop | None = None
        self._ws_client: Any = None
        self._ws_running = False
        self._ws_last_error = ""

    def is_configured(self) -> bool:
        return bool(self.app_id and self.app_secret and self.receive_id)

    def _get_client(self):
        if self._client is not None:
            return self._client
        import lark_oapi as lark
        self._client = (
            lark.Client.builder()
            .app_id(self.app_id)
            .app_secret(self.app_secret)
            .domain(self.domain)
            .log_level(lark.LogLevel.WARNING)
            .build()
        )
        return self._client

    def send_event(self, event: dict) -> dict:
        if not self.is_configured():
            return {"ok": False, "error": "feishu_not_configured"}
        try:
            from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody

            is_approval = str(event.get("type") or "") == "approval"
            card = (
                build_approval_card(event, allow_high_risk_remote=self.allow_high_risk_remote)
                if is_approval
                else build_notification_card(event)
            )
            body = (
                CreateMessageRequestBody.builder()
                .receive_id(self.receive_id)
                .msg_type("interactive")
                .content(json.dumps(card, ensure_ascii=False))
                .build()
            )
            req = (
                CreateMessageRequest.builder()
                .receive_id_type(self.receive_id_type)
                .request_body(body)
                .build()
            )
            resp = self._get_client().im.v1.message.create(req)
            if not resp.success():
                return {"ok": False, "code": getattr(resp, "code", -1), "error": getattr(resp, "msg", "create_failed")}
            msg_id = str(getattr(getattr(resp, "data", None), "message_id", "") or "")
            return {"ok": True, "message_id": msg_id}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def update_card_resolved(self, message_id: str, event: dict, resolved_info: dict) -> dict:
        if not message_id or not (self.app_id and self.app_secret):
            return {"ok": False, "error": "missing_message_id_or_credentials"}
        try:
            from lark_oapi.api.im.v1 import PatchMessageRequest, PatchMessageRequestBody

            card = build_approval_card(
                event,
                resolved_info=resolved_info,
                allow_high_risk_remote=self.allow_high_risk_remote,
            )
            body = PatchMessageRequestBody.builder().content(json.dumps(card, ensure_ascii=False)).build()
            req = PatchMessageRequest.builder().message_id(message_id).request_body(body).build()
            resp = self._get_client().im.v1.message.patch(req)
            if not resp.success():
                return {"ok": False, "code": getattr(resp, "code", -1), "error": getattr(resp, "msg", "patch_failed")}
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def handle_card_action(
        self,
        data: Any,
        on_resolve_callback: Callable[[str, str, str, str], Any],
        lookup_event_fn: Callable[[str], dict | None] | None = None,
    ):
        """Process Feishu P2CardActionTrigger inside <3s callback budget."""
        from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTriggerResponse

        try:
            ev_obj = getattr(data, "event", None)
            action_obj = getattr(ev_obj, "action", None)
            raw_val = getattr(action_obj, "value", None)
            if isinstance(raw_val, str):
                try:
                    val = json.loads(raw_val)
                except ValueError:
                    val = {}
            elif isinstance(raw_val, dict):
                val = raw_val
            else:
                val = {}

            event_id = str(val.get("event_id") or "").strip()
            action = str(val.get("action") or "").strip().lower()
            ctx_obj = getattr(ev_obj, "context", None)
            open_message_id = str(getattr(ctx_obj, "open_message_id", "") or "").strip()

            if action not in ("submit", "skip") or not event_id:
                return P2CardActionTriggerResponse({"toast": {"type": "warning", "content": "无效的操作参数"}})

            if lookup_event_fn is not None:
                ev = lookup_event_fn(event_id)
                if ev is None:
                    return P2CardActionTriggerResponse({"toast": {"type": "warning", "content": "事件已过期或不存在"}})
                if ev.get("status") not in (None, "pending"):
                    card = build_approval_card(
                        ev,
                        resolved_info={
                            "action": ev.get("resolved_action") or "resolved",
                            "source": ev.get("resolved_by") or "other",
                            "at": ev.get("resolved_at"),
                            "detail": ev.get("resolve_detail") or "",
                        },
                        allow_high_risk_remote=self.allow_high_risk_remote,
                    )
                    return P2CardActionTriggerResponse({
                        "toast": {"type": "info", "content": "该审批已被其他端处理"},
                        "card": {"type": "raw", "data": card},
                    })
                meta = ev.get("meta") if isinstance(ev.get("meta"), dict) else {}
                if (
                    str(meta.get("risk_level") or "").lower() == "high"
                    and not self.allow_high_risk_remote
                    and action == "submit"
                ):
                    return P2CardActionTriggerResponse({
                        "toast": {"type": "warning", "content": "已禁止远程批准高危操作，请回电脑端确认"},
                    })

            worker = threading.Thread(
                target=self._safe_invoke_resolve,
                args=(on_resolve_callback, event_id, action, "feishu", open_message_id),
                daemon=True,
                name=f"feishu-resolve-{event_id[:8]}",
            )
            worker.start()
            ack_text = (
                "已收到「批准」，正在电脑端执行..."
                if action == "submit"
                else "已收到「跳过」，正在电脑端执行..."
            )
            return P2CardActionTriggerResponse({"toast": {"type": "info", "content": ack_text}})
        except Exception as exc:
            return P2CardActionTriggerResponse({"toast": {"type": "error", "content": f"处理失败: {str(exc)[:40]}"}})

    @staticmethod
    def _safe_invoke_resolve(
        cb: Callable[[str, str, str, str], Any],
        event_id: str,
        action: str,
        source: str,
        open_message_id: str,
    ) -> None:
        try:
            cb(event_id, action, source, open_message_id)
        except Exception:
            pass

    def start_ws(
        self,
        on_resolve_callback: Callable[[str, str, str, str], Any],
        lookup_event_fn: Callable[[str], dict | None] | None = None,
    ) -> bool:
        if not (self.app_id and self.app_secret):
            return False
        with self._ws_lock:
            if self._ws_thread and self._ws_thread.is_alive():
                return True
            self._ws_last_error = ""
            ready = threading.Event()

            def _runner():
                import lark_oapi as lark
                import lark_oapi.ws.client as lark_ws_mod

                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                lark_ws_mod.loop = loop
                self._ws_loop = loop
                handler = (
                    lark.EventDispatcherHandler.builder("", "")
                    .register_p2_card_action_trigger(
                        lambda data: self.handle_card_action(
                            data, on_resolve_callback, lookup_event_fn=lookup_event_fn
                        )
                    )
                    .build()
                )
                try:
                    if self._ws_client_factory is not None:
                        cli = self._ws_client_factory(
                            self.app_id,
                            self.app_secret,
                            event_handler=handler,
                            domain=self.domain,
                            auto_reconnect=True,
                        )
                    else:
                        cli = lark.ws.Client(
                            self.app_id,
                            self.app_secret,
                            log_level=lark.LogLevel.WARNING,
                            event_handler=handler,
                            domain=self.domain,
                            auto_reconnect=True,
                        )
                    self._ws_client = cli
                    self._ws_running = True
                    ready.set()
                    cli.start()
                except Exception as exc:
                    self._ws_last_error = str(exc)
                    ready.set()
                finally:
                    self._ws_running = False
                    try:
                        loop.close()
                    except Exception:
                        pass

            self._ws_thread = threading.Thread(target=_runner, daemon=True, name="agy-feishu-ws")
            self._ws_thread.start()
            ready.wait(timeout=3.0)
            return self._ws_running

    def stop_ws(self) -> None:
        with self._ws_lock:
            cli = self._ws_client
            loop = self._ws_loop
            if cli is not None:
                try:
                    setattr(cli, "_auto_reconnect", False)
                except Exception:
                    pass
                if loop is not None and not loop.is_closed():
                    disc = getattr(cli, "_disconnect", None)
                    if callable(disc):
                        try:
                            asyncio.run_coroutine_threadsafe(disc(), loop)
                        except Exception:
                            pass
            if loop is not None and not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(loop.stop)
                except Exception:
                    pass
            self._ws_running = False
            self._ws_client = None

    def ws_status(self) -> dict:
        return {
            "configured": self.is_configured(),
            "ws_connected": bool(self._ws_running and self._ws_thread and self._ws_thread.is_alive()),
            "last_error": self._ws_last_error,
        }
