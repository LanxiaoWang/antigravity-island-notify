"""Isolated unit and localhost HTTP/SSE tests for Feishu channel and AGY Hub."""
from __future__ import annotations

from contextlib import ExitStack, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from agy_notify_core.channels.feishu import (  # noqa: E402
    FeishuChannel,
    _redact_text,
    build_approval_card,
    build_notification_card,
)
from agy_notify_core.channels.pushcut import (  # noqa: E402
    PushcutChannel,
    build_pushcut_payload,
    make_action_token,
    mask_pushcut_url,
)
from agy_notify_core.hub_server import AgyHubEngine, start_hub_server  # noqa: E402

SCRIPT = ROOT / "scripts" / "agy_notify.py"
_spec = importlib.util.spec_from_file_location("agy_notify", SCRIPT)
agy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(agy)

WORK = Path(__file__).resolve().parents[1]
WORK.mkdir(parents=True, exist_ok=True)


class FeishuCardAndChannelTests(unittest.TestCase):
    def test_redact_text_masks_secrets_and_truncates(self):
        raw = (
            "curl -H 'Authorization: Bearer secret_abc_123' "
            "--data 'token=tok_xyz password=\"hunter2\" api_key=key_999 secret=shh' "
            + ("A" * 1500)
        )
        redacted = _redact_text(raw, max_len=240)
        self.assertNotIn("secret_abc_123", redacted)
        self.assertNotIn("tok_xyz", redacted)
        self.assertNotIn("hunter2", redacted)
        self.assertNotIn("key_999", redacted)
        self.assertNotIn("shh", redacted)
        self.assertIn("***", redacted)
        self.assertLessEqual(len(redacted), 240)
        self.assertTrue(redacted.endswith("... [truncated]"))

    def test_build_approval_card_risk_templates_and_high_risk_policy(self):
        base_ev = {
            "event_id": "ev-high-1",
            "type": "approval",
            "conversation_id": "12345678-1234-1234-1234-123456789012",
            "conversation_title": "Cleanup Task",
            "message": "Delete external temp file",
            "meta": {
                "risk_level": "high",
                "reason": "工作区外批量删除",
                "targets": [f"P:/tmp/f{i}.txt" for i in range(7)],
                "command": "Remove-Item P:/tmp -Recurse -Force -Token abc123",
            },
        }
        card_open = build_approval_card(base_ev, allow_high_risk_remote=True)
        self.assertEqual(card_open["header"]["template"], "red")
        action_el = [e for e in card_open["elements"] if e.get("tag") == "action"][0]
        btn_actions = [b["value"]["action"] for b in action_el["actions"]]
        self.assertEqual(btn_actions, ["submit", "skip"])
        self.assertEqual(action_el["actions"][0]["type"], "danger")
        md_text = card_open["elements"][0]["text"]["content"]
        self.assertIn("等共 7 项", md_text)

        card_restricted = build_approval_card(base_ev, allow_high_risk_remote=False)
        action_el2 = [e for e in card_restricted["elements"] if e.get("tag") == "action"][0]
        btn_actions2 = [b["value"]["action"] for b in action_el2["actions"]]
        self.assertEqual(btn_actions2, ["skip"])
        self.assertTrue(any(e.get("tag") == "note" for e in card_restricted["elements"]))

        low_ev = dict(base_ev, meta={"risk_level": "low"})
        self.assertEqual(build_approval_card(low_ev)["header"]["template"], "blue")
        warn_ev = dict(base_ev, meta={"risk_level": "warn"})
        self.assertEqual(build_approval_card(warn_ev)["header"]["template"], "orange")

    def test_build_approval_card_formats_dict_targets_cleanly(self):
        from agy_notify_core import hub_server

        ev = {
            "event_id": "ev-dict-targets",
            "type": "approval",
            "conversation_id": "cid-dict",
            "message": "Clean dirs",
            "meta": {
                "risk_level": "high",
                "targets": [
                    {"path": r"C:\demo\workspace", "exists": True, "is_dir": True, "size_str": "12 KB"},
                    {"path": r"C:\demo\missing.txt", "exists": False, "is_dir": False, "size_str": "0 B"},
                ],
            },
        }
        card = build_approval_card(ev)
        md_text = card["elements"][0]["text"]["content"]
        self.assertNotIn("{'path'", md_text)
        self.assertIn(r"C:\demo\workspace (目录, 12 KB)", md_text)
        self.assertIn(r"C:\demo\missing.txt (不存在)", md_text)
        self.assertIn("function fmtTarget(t)", hub_server._CONSOLE_HTML)

    def test_build_approval_card_resolved_strips_buttons(self):
        ev = {
            "event_id": "ev-done-1",
            "type": "approval",
            "conversation_id": "cid-1",
            "message": "Run script",
            "meta": {"risk_level": "low"},
        }
        card_done = build_approval_card(
            ev,
            resolved_info={"action": "submit", "source": "feishu", "at": 1700000000},
        )
        self.assertEqual(card_done["header"]["template"], "green")
        self.assertFalse(any(e.get("tag") == "action" for e in card_done["elements"]))
        body_md = "\n".join(
            e["text"]["content"] for e in card_done["elements"] if e.get("tag") == "div"
        )
        self.assertIn("已批准", body_md)
        self.assertIn("飞书", body_md)

    def test_build_notification_card_levels_have_no_action_buttons(self):
        card = build_notification_card({
            "event_id": "ev-info-1",
            "type": "success",
            "level": "success",
            "title": "Antigravity · 已完成",
            "message": "Build succeeded",
            "conversation_id": "abc",
            "created_at": 1700000000,
        })
        self.assertEqual(card["header"]["template"], "green")
        self.assertFalse(any(e.get("tag") == "action" for e in card["elements"]))

    def test_feishu_channel_send_and_patch_via_mock_client(self):
        client = MagicMock()
        create_resp = MagicMock()
        create_resp.success.return_value = True
        create_resp.data.message_id = "om_msg_1001"
        client.im.v1.message.create.return_value = create_resp

        patch_resp = MagicMock()
        patch_resp.success.return_value = True
        client.im.v1.message.patch.return_value = patch_resp

        ch = FeishuChannel("cli_app", "sec_app", "ou_user", client=client)
        res = ch.send_event({
            "event_id": "ev-1",
            "type": "approval",
            "message": "Delete C:/temp/a.txt",
            "meta": {"risk_level": "low"},
        })
        self.assertEqual(res, {"ok": True, "message_id": "om_msg_1001"})
        client.im.v1.message.create.assert_called_once()

        patch_res = ch.update_card_resolved(
            "om_msg_1001",
            {"event_id": "ev-1", "type": "approval", "message": "Delete C:/temp/a.txt"},
            {"action": "submit", "source": "island"},
        )
        self.assertEqual(patch_res, {"ok": True})
        client.im.v1.message.patch.assert_called_once()

    def test_feishu_callback_returns_under_3s_and_guards_duplicate(self):
        done = threading.Event()
        calls = []

        def slow_resolve(eid, action, source, open_msg_id):
            time.sleep(0.15)
            calls.append((eid, action, source, open_msg_id))
            done.set()

        ch = FeishuChannel("app", "sec", "ou_1", allow_high_risk_remote=True)
        ev_pending = {
            "event_id": "ev-cb-1",
            "type": "approval",
            "status": "pending",
            "message": "Approve test",
            "meta": {"risk_level": "low"},
        }
        payload = SimpleNamespace(
            event=SimpleNamespace(
                action=SimpleNamespace(value={"event_id": "ev-cb-1", "action": "submit"}),
                context=SimpleNamespace(open_message_id="om_cb_1"),
            )
        )
        from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTriggerResponse  # noqa: F401
        t0 = time.monotonic()
        resp = ch.handle_card_action(payload, slow_resolve, lookup_event_fn=lambda _eid: ev_pending)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.25)
        self.assertIn("批准", resp.toast.content)
        self.assertTrue(done.wait(timeout=2.0))
        self.assertEqual(calls, [("ev-cb-1", "submit", "feishu", "om_cb_1")])

        # Already resolved returns updated card immediately without invoking callback
        calls.clear()
        ev_done = dict(ev_pending, status="resolved", resolved_by="island", resolved_action="submit")
        resp2 = ch.handle_card_action(payload, slow_resolve, lookup_event_fn=lambda _eid: ev_done)
        self.assertIn("其他端处理", resp2.toast.content)
        self.assertIsNotNone(resp2.card)
        self.assertEqual(calls, [])

        # High risk disabled blocks remote submit without invoking callback
        ch_safe = FeishuChannel("app", "sec", "ou_1", allow_high_risk_remote=False)
        ev_high = dict(ev_pending, meta={"risk_level": "high"})
        resp3 = ch_safe.handle_card_action(payload, slow_resolve, lookup_event_fn=lambda _eid: ev_high)
        self.assertEqual(resp3.toast.type, "warning")
        self.assertEqual(calls, [])


class HubEngineTests(unittest.TestCase):
    def _make_engine(self, **overrides):
        cfg = {
            "ui_mode": "island",
            "hub_enabled": True,
            "feishu_enabled": True,
            "feishu_notify_levels": ["question", "warn", "error", "urgent"],
            "feishu_allow_high_risk_remote": True,
        }
        feishu_mock = MagicMock(spec=FeishuChannel)
        feishu_mock.is_configured.return_value = True
        feishu_mock.send_event.return_value = {"ok": True, "message_id": "om_default"}
        feishu_mock.update_card_resolved.return_value = {"ok": True}

        defaults = dict(
            config_loader=lambda: dict(cfg),
            secrets_loader=lambda: {"app_id": "a", "app_secret": "s", "receive_id": "u"},
            dispatch_island_fn=MagicMock(return_value=True),
            dismiss_island_event_fn=MagicMock(return_value=True),
            reload_island_fn=MagicMock(return_value=True),
            show_toast_fn=MagicMock(),
            resolve_approval_fn=MagicMock(return_value={"ok": True, "method": "bg_rpc_submit"}),
            check_pending_fn=MagicMock(return_value={"pending": True, "status": "pending"}),
            feishu_factory=lambda _c, _s: feishu_mock,
            poll_interval_sec=60.0,
            poll_grace_sec=0.0,
            async_dispatch=False,
        )
        defaults.update(overrides)
        engine = AgyHubEngine(**defaults)
        return engine, feishu_mock, defaults

    def test_ingest_dedup_and_mutex_cross_channel_resolve(self):
        engine, feishu_mock, deps = self._make_engine()
        r1 = engine.ingest_event({
            "type": "approval",
            "title": "审批",
            "message": "Remove C:/ext/a.txt",
            "conversation_id": "cid-a",
            "meta": {"risk_level": "low", "command": "Remove-Item C:/ext/a.txt"},
        })
        self.assertFalse(r1["deduped"])
        eid = r1["event_id"]

        r2 = engine.ingest_event({
            "type": "approval",
            "title": "审批",
            "message": "Remove C:/ext/a.txt",
            "conversation_id": "cid-a",
        })
        self.assertTrue(r2["deduped"])
        self.assertEqual(r2["event_id"], eid)
        deps["dispatch_island_fn"].assert_called_once()
        feishu_mock.send_event.assert_called_once()

        # Resolve from Feishu -> dismisses Island & patches Feishu card
        res = engine.resolve_event(eid, action="submit", source="feishu", caller_hwnd=0)
        self.assertTrue(res["ok"])
        deps["resolve_approval_fn"].assert_called_once_with(
            conversation_id="cid-a",
            action="submit",
            caller_hwnd=0,
            expected_command="Remove-Item C:/ext/a.txt",
        )
        deps["dismiss_island_event_fn"].assert_called_once_with(eid)
        feishu_mock.update_card_resolved.assert_called_once()

        # Second resolve from Island -> already_resolved, zero extra CDP calls
        res2 = engine.resolve_event(eid, action="submit", source="island")
        self.assertFalse(res2["ok"])
        self.assertEqual(res2["error"], "already_resolved")
        self.assertEqual(res2["resolved_by"], "feishu")
        deps["resolve_approval_fn"].assert_called_once()

    def test_failed_resolve_keeps_pending_for_retry(self):
        resolve_fn = MagicMock(side_effect=[
            {"ok": False, "reason": "card_not_found"},
            {"ok": True, "method": "dom_submit"},
        ])
        engine, feishu_mock, _ = self._make_engine(resolve_approval_fn=resolve_fn)
        eid = engine.ingest_event({
            "type": "approval",
            "message": "Retry test",
            "conversation_id": "cid-retry",
        })["event_id"]

        r1 = engine.resolve_event(eid, action="submit", source="web")
        self.assertFalse(r1["ok"])
        self.assertEqual(engine.get_event(eid)["status"], "pending")
        feishu_mock.update_card_resolved.assert_not_called()

        r2 = engine.resolve_event(eid, action="submit", source="web")
        self.assertTrue(r2["ok"])
        self.assertEqual(engine.get_event(eid)["status"], "resolved")
        feishu_mock.update_card_resolved.assert_called_once()

    def test_late_feishu_message_id_race_immediately_patches_resolved_card(self):
        sending_started = threading.Event()
        allow_send_finish = threading.Event()

        def slow_send(_ev):
            sending_started.set()
            allow_send_finish.wait(timeout=3.0)
            return {"ok": True, "message_id": "om_late_777"}

        feishu_mock = MagicMock(spec=FeishuChannel)
        feishu_mock.is_configured.return_value = True
        feishu_mock.send_event.side_effect = slow_send
        feishu_mock.update_card_resolved.return_value = {"ok": True}

        engine, _, _ = self._make_engine(
            feishu_factory=lambda _c, _s: feishu_mock,
            async_dispatch=True,
        )
        eid = engine.ingest_event({
            "type": "approval",
            "message": "Race check",
            "conversation_id": "cid-race",
        })["event_id"]

        self.assertTrue(sending_started.wait(timeout=2.0))
        res = engine.resolve_event(eid, action="submit", source="island")
        self.assertTrue(res["ok"])
        feishu_mock.update_card_resolved.assert_not_called()

        allow_send_finish.set()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and feishu_mock.update_card_resolved.call_count == 0:
            time.sleep(0.02)
        feishu_mock.update_card_resolved.assert_called_once()
        self.assertEqual(feishu_mock.update_card_resolved.call_args[0][0], "om_late_777")

    def test_poller_resolves_after_two_consecutive_misses(self):
        check_fn = MagicMock(side_effect=[
            {"pending": None, "status": "error"},
            {"pending": False, "status": "resolved"},
            {"pending": True, "status": "pending"},  # resets streak
            {"pending": False, "status": "resolved"},
            {"pending": False, "status": "resolved"},
        ])
        engine, feishu_mock, deps = self._make_engine(
            check_pending_fn=check_fn,
            poll_grace_sec=0.0,
        )
        eid = engine.ingest_event({
            "type": "approval",
            "message": "Poller test",
            "conversation_id": "cid-poll",
        })["event_id"]

        for _ in range(4):
            engine._poll_once()
            self.assertEqual(engine.get_event(eid)["status"], "pending")

        # 5th poll completes 2nd consecutive miss -> closes across channels
        engine._poll_once()
        ev = engine.get_event(eid)
        self.assertEqual(ev["status"], "resolved")
        self.assertEqual(ev["resolved_by"], "agy")
        deps["dismiss_island_event_fn"].assert_called_once_with(eid)
        feishu_mock.update_card_resolved.assert_called_once()


class HubHttpAndSseTests(unittest.TestCase):
    def setUp(self):
        self.feishu_mock = MagicMock(spec=FeishuChannel)
        self.feishu_mock.is_configured.return_value = False
        self.feishu_mock.ws_status.return_value = {"configured": False, "ws_connected": False}
        self.engine = AgyHubEngine(
            config_loader=lambda: {"ui_mode": "island", "hub_enabled": True, "feishu_enabled": False},
            secrets_loader=lambda: {},
            dispatch_island_fn=MagicMock(return_value=True),
            dismiss_island_event_fn=MagicMock(return_value=True),
            reload_island_fn=MagicMock(return_value=True),
            resolve_approval_fn=MagicMock(return_value={"ok": True, "method": "bg_rpc_submit"}),
            check_pending_fn=MagicMock(return_value={"pending": True, "status": "pending"}),
            feishu_factory=lambda _c, _s: self.feishu_mock,
            poll_interval_sec=60.0,
            async_dispatch=False,
        )
        self.server, self.thread, self.token = start_hub_server(
            "127.0.0.1", 0, token="unit-test-token-123", engine=self.engine
        )
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.engine.stop()
        self.server.shutdown()
        self.server.server_close()

    def test_auth_console_and_sse_round_trip(self):
        # 1. Public /health and / console HTML
        with urllib.request.urlopen(f"{self.base}/health", timeout=2.0) as r:
            self.assertEqual(r.status, 200)
            self.assertEqual(json.loads(r.read().decode("utf-8"))["status"], "ok")

        with urllib.request.urlopen(f"{self.base}/", timeout=2.0) as r:
            html = r.read().decode("utf-8")
            self.assertEqual(r.status, 200)
            self.assertIn("AGY Hub", html)

        # 2. Protected /api/approvals rejects invalid token with 401
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(f"{self.base}/api/approvals", timeout=2.0)
        self.assertEqual(ctx.exception.code, 401)
        ctx.exception.close()

        req_bearer = urllib.request.Request(
            f"{self.base}/api/approvals",
            headers={"Authorization": f"Bearer {self.token}"},
        )
        with urllib.request.urlopen(req_bearer, timeout=2.0) as r:
            self.assertEqual(r.status, 200)

        # 3. Connect SSE stream, ingest event, resolve via HTTP, dismiss another
        sse_events = []
        sse_connected = threading.Event()

        def read_sse():
            req_sse = urllib.request.Request(f"{self.base}/api/events?token={self.token}")
            with urllib.request.urlopen(req_sse, timeout=5.0) as stream:
                sse_connected.set()
                cur_ev = ""
                for raw_line in stream:
                    line = raw_line.decode("utf-8", "replace").rstrip("\r\n")
                    if line.startswith("event: "):
                        cur_ev = line[7:]
                    elif line.startswith("data: "):
                        sse_events.append((cur_ev, json.loads(line[6:])))
                        if len(sse_events) >= 3:
                            break

        t_sse = threading.Thread(target=read_sse, daemon=True)
        t_sse.start()
        self.assertTrue(sse_connected.wait(timeout=2.0))

        # POST /api/events
        ev_req = urllib.request.Request(
            f"{self.base}/api/events",
            data=json.dumps({
                "type": "approval",
                "title": "SSE Approval",
                "message": "Delete test.txt",
                "conversation_id": "cid-sse",
            }).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Hub-Token": self.token},
            method="POST",
        )
        with urllib.request.urlopen(ev_req, timeout=2.0) as r:
            ev_id = json.loads(r.read().decode("utf-8"))["event_id"]

        # POST /api/approvals/<id>/resolve
        res_req = urllib.request.Request(
            f"{self.base}/api/approvals/{ev_id}/resolve",
            data=json.dumps({"action": "submit", "source": "web"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Hub-Token": self.token},
            method="POST",
        )
        with urllib.request.urlopen(res_req, timeout=2.0) as r:
            res_body = json.loads(r.read().decode("utf-8"))
            self.assertTrue(res_body["ok"])
            self.assertEqual(res_body["event"]["resolved_by"], "web")

        t_sse.join(timeout=3.0)
        names = [name for name, _ in sse_events]
        self.assertIn("snapshot", names)
        self.assertIn("event_created", names)
        self.assertIn("event_resolved", names)


class HubAndFeishuCliTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.temp = Path(self.stack.enter_context(tempfile.TemporaryDirectory(dir=WORK)))
        self.cfg_path = self.temp / "config.json"
        self.sec_path = self.temp / "agy_feishu_secrets.json"
        self.pc_sec_path = self.temp / "agy_pushcut_secrets.json"
        self.hub_state = self.temp / "agy_hub_state.json"
        self.stack.enter_context(patch.object(agy, "CONFIG_PATH", self.cfg_path))
        self.stack.enter_context(patch.object(agy, "FEISHU_SECRETS_PATH", self.sec_path))
        self.stack.enter_context(patch.object(agy, "PUSHCUT_SECRETS_PATH", self.pc_sec_path))
        self.stack.enter_context(patch.object(agy, "HUB_STATE_PATH", self.hub_state))

    def test_feishu_setup_separates_secrets_and_masks_output(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = agy.main([
                "feishu-setup",
                "--app-id", "cli_test_app_123",
                "--app-secret", "super_secret_abcd",
                "--receive-id", "ou_target_999",
                "--enable", "true",
            ])
        self.assertEqual(rc, 0)
        printed = buf.getvalue()
        self.assertNotIn("super_secret_abcd", printed)
        out_json = json.loads(printed)
        self.assertEqual(out_json["app_secret"], "***abcd")
        self.assertTrue(out_json["feishu_enabled"])
        self.assertEqual(agy.read_json(self.sec_path)["app_secret"], "super_secret_abcd")
        self.assertNotIn("app_secret", agy.read_json(self.cfg_path))

    def test_config_cli_updates_hub_and_feishu_flags(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = agy.main([
                "config",
                "--hub-enabled", "true",
                "--hub-bind", "0.0.0.0",
                "--hub-port", "51525",
                "--feishu-enabled", "true",
                "--feishu-allow-high-risk", "false",
            ])
        self.assertEqual(rc, 0)
        cfg = agy.read_json(self.cfg_path)
        self.assertEqual(cfg["hub_bind_host"], "0.0.0.0")
        self.assertEqual(cfg["hub_port"], 51525)
        self.assertTrue(cfg["feishu_enabled"])
        self.assertFalse(cfg["feishu_allow_high_risk_remote"])

    def test_resolve_event_fallback_when_hub_down_and_blocks_on_already_resolved(self):
        with patch.object(agy, "is_hub_running", return_value=(False, 0, "")), \
             patch.object(agy, "resolve_approval_cdp", return_value={"ok": True, "method": "fallback"}) as m_cdp:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = agy.main(["resolve-event", "--event-id", "ev-1", "--conversation-id", "cid-1"])
            self.assertEqual(rc, 0)
            m_cdp.assert_called_once()

        with patch.object(agy, "resolve_hub_event", return_value={"ok": False, "error": "already_resolved"}), \
             patch.object(agy, "resolve_approval_cdp") as m_cdp2:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = agy.main(["resolve-event", "--event-id", "ev-1", "--conversation-id", "cid-1"])
            self.assertEqual(rc, 1)
            m_cdp2.assert_not_called()


class PushcutChannelAndCliTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.temp = Path(self.stack.enter_context(tempfile.TemporaryDirectory(dir=WORK)))
        self.cfg_path = self.temp / "config.json"
        self.feishu_sec = self.temp / "agy_feishu_secrets.json"
        self.pc_sec = self.temp / "agy_pushcut_secrets.json"
        self.hub_state = self.temp / "agy_hub_state.json"
        self.stack.enter_context(patch.object(agy, "CONFIG_PATH", self.cfg_path))
        self.stack.enter_context(patch.object(agy, "FEISHU_SECRETS_PATH", self.feishu_sec))
        self.stack.enter_context(patch.object(agy, "PUSHCUT_SECRETS_PATH", self.pc_sec))
        self.stack.enter_context(patch.object(agy, "HUB_STATE_PATH", self.hub_state))

    def test_build_pushcut_payload_actions_redaction_and_high_risk_policy(self):
        ev = {
            "event_id": "ev-pc-1",
            "type": "approval",
            "conversation_title": "Watch Deploy",
            "message": "Run external cleanup",
            "meta": {
                "risk_level": "high",
                "reason": "删除外部目录",
                "targets": [{"path": "P:/tmp/old.log", "exists": True, "size_str": "12 KB"}],
                "command": "curl -H 'Authorization: Bearer secret_tok_999' https://example.com",
            },
        }
        p_open = build_pushcut_payload(
            ev,
            public_base_url="https://relay.example.com/",
            hub_token="hub_tok_abc",
            allow_high_risk_remote=True,
        )
        self.assertEqual(p_open["title"], "🔴 AGY 高危审批")
        self.assertTrue(p_open["isTimeSensitive"])
        self.assertNotIn("secret_tok_999", p_open["text"])
        self.assertIn("12 KB", p_open["text"])
        action_names = [a["name"] for a in p_open["actions"]]
        self.assertEqual(action_names, ["✅ 允许", "❌ 拒绝", "🌐 控制台"])
        self.assertEqual(p_open["actions"][0]["urlBackgroundOptions"]["httpMethod"], "POST")
        expected_submit_tok = make_action_token("hub_tok_abc", "ev-pc-1", "submit")
        self.assertIn(
            f"/api/approvals/ev-pc-1/resolve?action=submit&source=pushcut&action_token={expected_submit_tok}",
            p_open["actions"][0]["url"],
        )
        self.assertNotIn("hub_tok_abc", json.dumps(p_open))

        p_locked = build_pushcut_payload(
            ev,
            public_base_url="https://relay.example.com",
            hub_token="hub_tok_abc",
            allow_high_risk_remote=False,
        )
        self.assertEqual([a["name"] for a in p_locked["actions"]], ["🌐 控制台"])

    def test_pushcut_channel_send_event_mocked_and_errors(self):
        unconfigured = PushcutChannel(webhook_url="")
        self.assertFalse(unconfigured.is_configured())
        self.assertEqual(unconfigured.send_event({"title": "t"})["error"], "not_configured")

        ch = PushcutChannel(
            webhook_url="https://api.pushcut.io/secretKeyAbcd1234/notifications/AGY",
            public_base_url="https://relay.example.com",
            hub_token="tok_123",
        )
        self.assertEqual(mask_pushcut_url(ch.webhook_url), "https://api.pushcut.io/***1234/notifications/AGY")

        fake_resp = MagicMock()
        fake_resp.status = 200
        fake_resp.read.return_value = b'{"message":"ok"}'
        fake_resp.__enter__.return_value = fake_resp
        with patch("agy_notify_core.channels.pushcut.urllib.request.urlopen", return_value=fake_resp) as m_open:
            res = ch.send_event({"event_id": "e1", "type": "info", "title": "Hi", "message": "Done"})
        self.assertTrue(res["ok"])
        sent_req = m_open.call_args[0][0]
        self.assertEqual(sent_req.full_url, ch.webhook_url)
        body = json.loads(sent_req.data.decode("utf-8"))
        self.assertEqual(body["title"], "Hi")

        with patch("agy_notify_core.channels.pushcut.urllib.request.urlopen", side_effect=OSError("timeout")):
            err = ch.send_event({"event_id": "e2", "type": "info", "title": "Hi", "message": "Fail"})
        self.assertFalse(err["ok"])
        self.assertIn("timeout", err["error"])

    def test_http_get_resolve_for_pushcut_auth_and_mutex(self):
        resolved_calls = []
        engine = AgyHubEngine(
            config_loader=lambda: dict(agy.DEFAULTS),
            secrets_loader=lambda: {},
            pushcut_secrets_loader=lambda: {},
            dispatch_island_fn=lambda *a, **k: True,
            dismiss_island_event_fn=lambda *a, **k: True,
            reload_island_fn=lambda: True,
            show_toast_fn=lambda *a, **k: None,
            resolve_approval_fn=lambda conversation_id="", action="submit", caller_hwnd=0, expected_command="": (
                resolved_calls.append((conversation_id, action)) or {"ok": True, "method": "bg_rpc"}
            ),
            check_pending_fn=lambda *a, **k: {"pending": True},
            async_dispatch=False,
        )
        server, thread, tok = start_hub_server("127.0.0.1", 0, token="pc-test-token", engine=engine)
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}"
            ev_id = engine.ingest_event({
                "type": "approval",
                "conversation_id": "cid-watch-1",
                "message": "Approve watch test",
            })["event_id"]

            # Unauthorized GET fails with 401
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"{base}/api/approvals/{ev_id}/resolve?action=submit", timeout=2.0)
            self.assertEqual(ctx.exception.code, 401)
            ctx.exception.close()

            # Scoped action_token resolves GET/POST /resolve, but cannot hit admin routes
            atok = make_action_token(tok, ev_id, "submit")
            with self.assertRaises(urllib.error.HTTPError) as ctx_adm:
                urllib.request.urlopen(f"{base}/api/approvals?token={atok}", timeout=2.0)
            self.assertEqual(ctx_adm.exception.code, 401)
            ctx_adm.exception.close()

            # Unauthenticated /health hides sensitive metadata; authenticated exposes status
            with urllib.request.urlopen(f"{base}/health", timeout=2.0) as hresp:
                pub_h = json.loads(hresp.read().decode("utf-8"))
            self.assertEqual(pub_h, {"status": "ok"})

            with urllib.request.urlopen(
                f"{base}/api/approvals/{ev_id}/resolve?action=submit&source=pushcut&action_token={atok}",
                timeout=2.0,
            ) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(data["ok"])
            self.assertEqual(data["event"]["resolved_by"], "pushcut")
            self.assertEqual(resolved_calls, [("cid-watch-1", "submit")])

            # Duplicate GET hits mutual-exclusion 409
            with self.assertRaises(urllib.error.HTTPError) as ctx2:
                urllib.request.urlopen(
                    f"{base}/api/approvals/{ev_id}/resolve?action=skip&source=pushcut&token={tok}",
                    timeout=2.0,
                )
            self.assertEqual(ctx2.exception.code, 409)
            ctx2.exception.close()
        finally:
            engine.stop()
            server.shutdown()
            server.server_close()

    def test_pushcut_cli_configure_status_and_test(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = agy.main([
                "pushcut", "configure",
                "--webhook-url", "https://api.pushcut.io/mySuperSecret9876/notifications/AGY",
                "--public-url", "https://relay.example.com/",
                "--enable",
            ])
        self.assertEqual(rc, 0)
        printed = buf.getvalue()
        self.assertNotIn("mySuperSecret9876", printed)
        cfg_out = json.loads(printed)
        self.assertEqual(cfg_out["webhook_url"], "https://api.pushcut.io/***9876/notifications/AGY")
        self.assertEqual(cfg_out["public_base_url"], "https://relay.example.com")
        self.assertTrue(cfg_out["pushcut_enabled"])
        self.assertEqual(agy.read_json(self.pc_sec)["webhook_url"], "https://api.pushcut.io/mySuperSecret9876/notifications/AGY")
        self.assertNotIn("webhook_url", agy.read_json(self.cfg_path))

        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = agy.main(["pushcut", "status"])
        self.assertEqual(rc2, 0)
        st = json.loads(buf2.getvalue())
        self.assertTrue(st["configured"])
        self.assertTrue(st["enabled"])
        self.assertNotIn("mySuperSecret9876", buf2.getvalue())

        with patch.object(agy._pushcut.PushcutChannel, "send_event", return_value={"ok": True, "status": 200}) as m_send:
            buf3 = io.StringIO()
            with redirect_stdout(buf3):
                rc3 = agy.main(["pushcut", "test"])
        self.assertEqual(rc3, 0)
        m_send.assert_called_once()

    def test_http_get_latest_approval_for_watch_shortcut(self):
        resolved_calls = []
        engine = AgyHubEngine(
            config_loader=lambda: dict(agy.DEFAULTS) | {"public_base_url": "https://relay.example.com/"},
            secrets_loader=lambda: {},
            pushcut_secrets_loader=lambda: {},
            dispatch_island_fn=lambda *a, **k: True,
            dismiss_island_event_fn=lambda *a, **k: True,
            reload_island_fn=lambda: True,
            show_toast_fn=lambda *a, **k: None,
            resolve_approval_fn=lambda conversation_id="", action="submit", caller_hwnd=0, expected_command="": (
                resolved_calls.append((conversation_id, action)) or {"ok": True, "method": "bg_rpc"}
            ),
            check_pending_fn=lambda *a, **k: {"pending": True},
            async_dispatch=False,
        )
        server, thread, tok = start_hub_server("127.0.0.1", 0, token="watch-tok-1", engine=engine)
        try:
            local_base = f"http://127.0.0.1:{server.server_address[1]}"

            # Unauthorized returns 401
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"{local_base}/api/approvals/latest", timeout=2.0)
            self.assertEqual(ctx.exception.code, 401)
            ctx.exception.close()

            # No pending approval
            with urllib.request.urlopen(f"{local_base}/api/approvals/latest?token={tok}", timeout=2.0) as r:
                empty_res = json.loads(r.read().decode("utf-8"))
            self.assertTrue(empty_res["ok"])
            self.assertFalse(empty_res["has_pending"])
            self.assertEqual(empty_res["pending_count"], 0)
            self.assertEqual(empty_res["approve_url"], "")

            # Ingest approval event
            ev_id = engine.ingest_event({
                "type": "approval",
                "conversation_id": "cid-watch-shortcut",
                "conversation_title": "Watch Shortcuts",
                "message": "Delete temp files",
                "meta": {
                    "risk_level": "high",
                    "reason": "工作区外删除",
                    "targets": [{"path": "P:/tmp/a.log", "exists": True, "size_str": "4 KB"}],
                    "command": "curl -H 'Authorization: Bearer topsecret_999' https://x.test",
                },
            })["event_id"]

            with urllib.request.urlopen(f"{local_base}/api/approvals/latest?token={tok}", timeout=2.0) as r:
                latest = json.loads(r.read().decode("utf-8"))
            self.assertTrue(latest["has_pending"])
            self.assertEqual(latest["pending_count"], 1)
            self.assertEqual(latest["event_id"], ev_id)
            self.assertNotIn("topsecret_999", latest["summary"])
            self.assertIn("4 KB", latest["summary"])
            expected_submit = make_action_token(tok, ev_id, "submit")
            expected_skip = make_action_token(tok, ev_id, "skip")
            self.assertEqual(
                latest["approve_url"],
                f"https://relay.example.com/api/approvals/{ev_id}/resolve?action=submit&source=watch&action_token={expected_submit}",
            )
            self.assertEqual(
                latest["skip_url"],
                f"https://relay.example.com/api/approvals/{ev_id}/resolve?action=skip&source=watch&action_token={expected_skip}",
            )
            self.assertNotIn(tok, latest["approve_url"])

            # High-risk remote policy blocks submit server-side (403) and omits approve_url
            with engine._lock:
                engine._config["pushcut_allow_high_risk_remote"] = False
            with urllib.request.urlopen(f"{local_base}/api/approvals/latest?token={tok}", timeout=2.0) as r_blk:
                blocked_latest = json.loads(r_blk.read().decode("utf-8"))
            self.assertEqual(blocked_latest["approve_url"], "")
            self.assertTrue(blocked_latest["skip_url"].endswith(expected_skip))
            with self.assertRaises(urllib.error.HTTPError) as ctx_forbid:
                urllib.request.urlopen(f"{local_base}{latest['approve_url'].replace('https://relay.example.com', '')}", timeout=2.0)
            self.assertEqual(ctx_forbid.exception.code, 403)
            ctx_forbid.exception.close()

            # Spoofing source=web with an action_token must still be treated as remote and return 403
            spoof_path = latest["approve_url"].replace("https://relay.example.com", "")
            spoof_req = urllib.request.Request(
                f"{local_base}{spoof_path}",
                data=json.dumps({"action": "submit", "source": "web"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_spoof:
                urllib.request.urlopen(spoof_req, timeout=2.0)
            self.assertEqual(ctx_spoof.exception.code, 403)
            ctx_spoof.exception.close()

            with engine._lock:
                engine._config["pushcut_allow_high_risk_remote"] = True

            # Hit the returned approve path locally and confirm resolved_by == "watch"
            approve_path = latest["approve_url"].replace("https://relay.example.com", "")
            with urllib.request.urlopen(f"{local_base}{approve_path}", timeout=2.0) as r:
                res_body = json.loads(r.read().decode("utf-8"))
            self.assertTrue(res_body["ok"])
            self.assertEqual(res_body["event"]["resolved_by"], "watch")
            self.assertEqual(resolved_calls, [("cid-watch-shortcut", "submit")])

            # Subsequent latest call returns has_pending: False
            with urllib.request.urlopen(f"{local_base}/api/approvals/latest?token={tok}", timeout=2.0) as r:
                after = json.loads(r.read().decode("utf-8"))
            self.assertFalse(after["has_pending"])
        finally:
            engine.stop()
            server.shutdown()
            server.server_close()

    def test_console_html_responsive_motion_and_dismiss_fixes(self):
        from agy_notify_core import hub_server

        html = hub_server._CONSOLE_HTML
        self.assertIn("overflow-wrap: anywhere", html)
        self.assertIn("word-break: break-all", html)
        self.assertIn("font-variant-numeric: tabular-nums", html)
        self.assertIn('<details class="target-more"><summary>等共 ${allTargets.length} 项 · 展开全部</summary>', html)
        self.assertIn("input:focus-visible, button:focus-visible", html)
        self.assertIn("transition: opacity 150ms ease-out, scale 150ms ease-out;", html)
        self.assertIn("button:not(:disabled):active { scale: 0.96; }", html)
        self.assertIn("@media (prefers-reduced-motion: reduce)", html)
        self.assertIn("let lastRenderSig = null;", html)
        self.assertIn("if (sig === lastRenderSig) return;", html)
        self.assertIn("alert((data && data.error) || '隐藏失败');", html)
        self.assertNotIn("text-transform: uppercase", html)
        self.assertIn("ui-monospace, SFMono-Regular, Menlo, Consolas, monospace", html)

    def test_ensure_island_daemon_passes_sys_executable_and_hub_status_reads_authed_health(self):
        import sys
        from agy_notify_core.channels import island
        from agy_notify_core.hub_server import hub_status

        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            tmp_path = Path(tmp)
            state_checks = iter([(False, 0, ""), (False, 0, ""), (True, 51521, "tok")])
            spawned_cmds = []

            def fake_popen(cmd, **kwargs):
                spawned_cmds.append(cmd)
                return MagicMock()

            with patch.object(island.subprocess, "Popen", side_effect=fake_popen):
                ok, port, tok = island.ensure_island_daemon(
                    state_path=tmp_path / "island_state.json",
                    lock_path=tmp_path / "island.lock",
                    island_script=tmp_path / "agy_island.ps1",
                    is_running_fn=lambda: next(state_checks, (True, 51521, "tok")),
                )
            self.assertTrue(ok)
            self.assertEqual(port, 51521)
            self.assertEqual(tok, "tok")
            self.assertEqual(len(spawned_cmds), 1)
            idx = spawned_cmds[0].index("-PythonExe")
            self.assertEqual(spawned_cmds[0][idx + 1], sys.executable)

        engine = AgyHubEngine(
            config_loader=lambda: {"hub_enabled": True, "feishu_enabled": False, "pushcut_enabled": False},
            secrets_loader=lambda: {},
            pushcut_secrets_loader=lambda: {},
        )
        server, _, tok = start_hub_server(bind_host="127.0.0.1", port=0, token="hub-status-tok", engine=engine)
        try:
            port = server.server_address[1]
            with tempfile.TemporaryDirectory(dir=WORK) as tmp:
                state_path = Path(tmp) / "hub_state.json"
                state_path.write_text(json.dumps({"port": port, "token": tok, "bind_host": "127.0.0.1", "pid": 123}), encoding="utf-8")
                status = hub_status(state_path=state_path, is_running_fn=lambda: (True, port, tok))
            self.assertIn("pid", status.get("health", {}))
            self.assertEqual(status["health"]["port"], port)
        finally:
            engine.stop()
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
