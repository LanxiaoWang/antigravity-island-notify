"""Run with py -3 -m unittest <absolute path to this file>.

All state/config tests are isolated. The live smoke test intentionally sends
one audible Windows toast and ensures the per-user focus protocol exists.
"""
from __future__ import annotations

from contextlib import ExitStack, redirect_stdout
from datetime import datetime, timezone
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, call, patch
import xml.etree.ElementTree as ET

SCRIPT = Path(__file__).resolve().with_name("agy_notify.py")
spec = importlib.util.spec_from_file_location("agy_notify", SCRIPT)
agy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agy)
WORK = Path(__file__).resolve().parents[1]
WORK.mkdir(parents=True, exist_ok=True)


class IsolatedTest(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.temp = Path(self.stack.enter_context(tempfile.TemporaryDirectory(dir=WORK)))
        self.state = self.temp / "state.json"
        self.config = self.temp / "config.json"
        self.brain = self.temp / "brain"
        self.stack.enter_context(patch.object(agy, "STATE_PATH", self.state))
        self.stack.enter_context(patch.object(agy, "ACTIVE_SESSION_PATH", self.temp / "active_session.json"))
        self.stack.enter_context(patch.object(agy, "CONFIG_PATH", self.config))
        self.stack.enter_context(patch.object(agy, "BRAIN_ROOT", self.brain))
        self.stack.enter_context(patch.object(agy, "ISLAND_STATE_PATH", self.temp / "agy_island_state.json"))
        self.stack.enter_context(patch.object(agy, "ISLAND_LOCK_PATH", self.temp / "agy_island_launch.lock"))
        self.stack.enter_context(patch.object(agy, "HUB_STATE_PATH", self.temp / "agy_hub_state.json"))
        self.stack.enter_context(patch.object(agy, "HUB_LOCK_PATH", self.temp / "agy_hub_launch.lock"))
        self.stack.enter_context(patch.object(agy, "FEISHU_SECRETS_PATH", self.temp / "agy_feishu_secrets.json"))
        self.stack.enter_context(patch.object(agy, "PUSHCUT_SECRETS_PATH", self.temp / "agy_pushcut_secrets.json"))
        self.stack.enter_context(patch.object(agy, "dispatch_hub_event", return_value=False))
        self.env = os.environ | {
            "AGY_NOTIFY_STATE_PATH": str(self.state),
            "AGY_ACTIVE_SESSION_PATH": str(self.temp / "active_session.json"),
            "AGY_NOTIFY_CONFIG_PATH": str(self.config),
            "AGY_BRAIN_ROOT": str(self.brain),
            "AGY_ISLAND_STATE_PATH": str(self.temp / "agy_island_state.json"),
            "AGY_ISLAND_LOCK_PATH": str(self.temp / "agy_island_launch.lock"),
            "AGY_HUB_STATE_PATH": str(self.temp / "agy_hub_state.json"),
            "AGY_HUB_LOCK_PATH": str(self.temp / "agy_hub_launch.lock"),
            "AGY_FEISHU_SECRETS_PATH": str(self.temp / "agy_feishu_secrets.json"),
            "AGY_PUSHCUT_SECRETS_PATH": str(self.temp / "agy_pushcut_secrets.json"),
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def configure(self, **updates):
        agy.write_json(self.config, agy.DEFAULTS | updates)

    def cli(self, *arguments, input=b"", timeout=15):
        return subprocess.run([sys.executable, str(SCRIPT), *arguments], input=input,
                              capture_output=True, env=self.env, timeout=timeout)


class HookContractTests(IsolatedTest):
    def test_json_contracts_and_bad_input(self):
        for event, expected in (("pre_invocation", {}),
                                ("pre_tool", {"decision": "allow"}), ("stop", {})):
            for payload in (b"", b"{broken", b"[]", b"null", b"\xef\xbb\xbf{}", b"\xff"):
                with self.subTest(event=event, payload=payload):
                    started = time.monotonic()
                    result = self.cli("hook", event, input=payload, timeout=3)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(result.stdout), expected)
                    self.assertEqual(result.stderr, b"")
                    self.assertLess(time.monotonic() - started, 2)

    def test_actual_pre_invocation_writes_state(self):
        result = self.cli("hook", "pre_invocation", input=json.dumps({
            "invocationNum": 1, "conversationId": "session-a"}).encode())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {})
        state = agy.read_json(self.state)
        self.assertEqual(state["active_key"], "session-a")
        self.assertIn("started_at", state["turns"]["session-a"])

    def test_stalled_stdin_does_not_stall_hook(self):
        started = time.monotonic()
        process = subprocess.Popen([sys.executable, str(SCRIPT), "hook", "pre_tool"],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, env=self.env)
        try:
            # Deliberately leave stdin open. communicate() would close it.
            process.wait(timeout=2)
            self.assertEqual(process.returncode, 0)
            self.assertEqual(json.loads(process.stdout.read()), {"decision": "allow"})
            self.assertEqual(process.stderr.read(), b"")
            self.assertLess(time.monotonic() - started, 2)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdin.close()
            process.stdout.close()
            process.stderr.close()

    def test_slow_or_failed_handler_preserves_contract(self):
        for body in ("time.sleep(4)", "raise OSError('state unavailable')"):
            handler_source = "def handler(*args):\n    " + body
            bootstrap = (
                "import importlib.util,time; "
                f"s=importlib.util.spec_from_file_location('agy',{str(SCRIPT)!r}); "
                "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); "
                f"exec({handler_source!r}); "
                "m.handle_hook=handler; raise SystemExit(m.main(['hook','pre_tool']))"
            )
            with self.subTest(body=body):
                started = time.monotonic()
                result = subprocess.run([sys.executable, "-c", bootstrap], input=b"{}",
                                        capture_output=True, env=self.env, timeout=3)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {"decision": "allow"})
                self.assertEqual(result.stderr, b"")
                self.assertLess(time.monotonic() - started, 2)


class SmartFilterTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.now = 2_000_000_000.0
        self.stack.enter_context(patch.object(agy.time, "time", side_effect=lambda: self.now))
        self.focused = self.stack.enter_context(patch.object(agy, "is_focused", return_value=False))
        self.toast = self.stack.enter_context(patch.object(agy, "spawn_toast"))
        self.show = self.stack.enter_context(patch.object(agy, "show_toast"))
        self.base = {"conversationId": "turn-a"}
        self.stop = self.base | {"fullyIdle": True, "terminationReason": "NO_TOOL_CALL"}
        self.question = self.base | {"toolCall": {
            "name": "ask_question", "args": {"questions": [
                {"question": "选择哪个方案？"}, {"question": "第二个问题"}]}}}
        self.start()

    def start(self):
        agy.handle_hook("pre_invocation", self.base | {"invocationNum": 1})

    def finish(self, seconds=60, **updates):
        self.now += seconds
        agy.handle_hook("stop", self.stop | updates)

    def test_not_idle_suppresses_completion_and_errors(self):
        for reason in ("NO_TOOL_CALL", "ERROR", "MAX_INVOCATIONS"):
            self.finish(60, fullyIdle=False, terminationReason=reason)
        self.toast.assert_not_called()

    def test_cancellation_suppressed(self):
        self.finish(60, terminationReason="USER_CANCELED")
        self.toast.assert_not_called()

    def test_missing_idle_and_unknown_reasons_suppressed(self):
        self.now += 60
        agy.handle_hook("stop", self.base | {"terminationReason": "NO_TOOL_CALL"})
        self.finish(0, terminationReason="TERMINAL_STEP_TYPE")
        self.toast.assert_not_called()

    def test_short_turn_suppressed(self):
        self.configure(smart_stop_enabled=True)
        self.finish(44.999)
        self.toast.assert_not_called()

    def test_exact_threshold_and_duplicate_stop(self):
        self.configure(smart_stop_enabled=True)
        self.finish(45)
        self.toast.assert_called_once_with("Antigravity · 已完成", "耗时 45s · 任务已完成", "success")
        self.finish(30)
        self.toast.assert_called_once()

    def test_long_turn_unfocused_notifies(self):
        self.configure(smart_stop_enabled=True)
        self.finish(58)
        self.toast.assert_called_once_with("Antigravity · 已完成", "耗时 58s · 任务已完成", "success")

    def test_foreground_suppresses_normal_and_error_stop(self):
        self.configure(smart_stop_enabled=True)
        self.focused.return_value = True
        self.finish(60)
        self.finish(0, terminationReason="ERROR")
        self.toast.assert_not_called()

    def test_foreground_gate_can_be_disabled(self):
        self.focused.return_value = True
        self.configure(smart_stop_enabled=True, skip_stop_when_focused=False)
        self.finish(45)
        self.toast.assert_called_once()

    def test_errors_immediate_and_deduplicated(self):
        for reason, level in (("ERROR", "error"), ("MAX_INVOCATIONS", "warn"),
                              ("MAX_TOKEN_BUDGET_EXCEEDED", "warn")):
            with self.subTest(reason=reason):
                self.now += 30
                self.start()
                self.toast.reset_mock()
                self.finish(0, terminationReason=reason, error="需要检查任务")
                self.toast.assert_called_once_with("Antigravity · 任务需要处理", "需要检查任务", level)
                self.finish(30, terminationReason=reason)
                self.toast.assert_called_once()

    def test_explicit_send_suppresses_same_turn_after_window_expires(self):
        self.configure(smart_stop_enabled=True)
        self.now += 1
        result = agy.send("里程碑", "构建完成", "success")
        self.assertTrue(result["sent"])
        self.show.assert_called_once()
        self.finish(60)
        self.toast.assert_not_called()
        self.assertEqual(agy.read_json(self.state)["turns"]["turn-a"]["notified_at"], self.now - 60)

    def test_global_recent_send_suppresses_other_session_stop(self):
        agy.send("里程碑", "已完成")
        self.now += 5
        agy.handle_hook("stop", {"conversationId": "turn-b", "fullyIdle": True,
                                 "terminationReason": "ERROR"})
        self.toast.assert_not_called()
        self.now += 21
        agy.handle_hook("stop", {"conversationId": "turn-b", "fullyIdle": True,
                                 "terminationReason": "ERROR"})
        self.toast.assert_called_once()

    def test_new_turn_resets_dedup_and_later_invocations_do_not_reset_clock(self):
        self.configure(smart_stop_enabled=True)
        agy.send("里程碑", "完成")
        self.now += 30
        self.start()
        self.now += 30
        agy.handle_hook("pre_invocation", self.base | {"invocationNum": 2})
        self.finish(15)
        self.toast.assert_called_once()

    def test_question_uses_first_question_and_notifies_in_foreground(self):
        self.configure(smart_stop_enabled=True)
        self.focused.return_value = True
        agy.handle_hook("pre_tool", self.question)
        self.toast.assert_called_once_with("Antigravity · 需要你确认", "选择哪个方案？", "question")
        self.focused.return_value = False
        self.finish(60)
        self.toast.assert_called_once()

    def test_question_foreground_opt_out(self):
        self.configure(skip_question_when_focused=True)
        self.focused.return_value = True
        agy.handle_hook("pre_tool", self.question)
        self.toast.assert_not_called()

    def test_question_replay_suppressed_but_distinct_question_allowed(self):
        agy.handle_hook("pre_tool", self.question)
        agy.handle_hook("pre_tool", self.question)
        self.toast.assert_called_once()
        self.question["toolCall"]["args"]["questions"][0]["question"] = "继续部署吗？"
        agy.handle_hook("pre_tool", self.question)
        self.assertEqual(self.toast.call_count, 2)

    def test_other_tool_does_not_notify(self):
        self.question["toolCall"]["name"] = "run_command"
        agy.handle_hook("pre_tool", self.question)
        self.toast.assert_not_called()

    def test_muted_suppresses_all_notifications(self):
        self.configure(enabled=False)
        agy.handle_hook("pre_tool", self.question)
        self.finish(60, terminationReason="ERROR")
        self.assertEqual(agy.send("任务", "完成"), {"sent": False, "reason": "muted"})
        self.toast.assert_not_called()
        self.show.assert_not_called()

    def test_smart_stop_disabled_still_allows_errors(self):
        self.assertFalse(agy.load_config()["smart_stop_enabled"])
        self.assertTrue(agy.load_config()["notify_on_question"])
        self.assertTrue(agy.load_config()["notify_on_error"])
        with patch.object(agy, "transcript_info") as transcript:
            self.finish(60)
        transcript.assert_not_called()
        self.toast.assert_not_called()
        self.finish(0, terminationReason="ERROR")
        self.toast.assert_called_once()

    def test_config_smart_stop_true_enables_completion(self):
        result = self.cli("config", "--smart-stop", "true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["smart_stop_enabled"])
        self.finish(60)
        self.toast.assert_called_once_with("Antigravity · 已完成", "耗时 60s · 任务已完成", "success")

    def test_question_and_error_switches(self):
        self.configure(notify_on_question=False, notify_on_error=False)
        agy.handle_hook("pre_tool", self.question)
        self.finish(0, terminationReason="ERROR")
        self.toast.assert_not_called()

    def test_explicit_always_sends_unless_skip_flag(self):
        self.focused.return_value = True
        self.assertTrue(agy.send("任务", "完成")["sent"])
        self.assertEqual(agy.send("任务", "完成", skip_if_focused=True),
                         {"sent": False, "reason": "focused"})
        self.show.assert_called_once()

    def test_failed_explicit_send_releases_dedup_reservation(self):
        self.configure(smart_stop_enabled=True)
        self.show.side_effect = RuntimeError("delivery failed")
        with self.assertRaisesRegex(RuntimeError, "delivery failed"):
            agy.send("任务", "完成")
        self.finish(45)
        self.toast.assert_called_once()

    def test_failed_worker_launch_does_not_mark_turn_notified(self):
        self.configure(smart_stop_enabled=True)
        self.toast.side_effect = OSError("worker unavailable")
        with self.assertRaisesRegex(OSError, "worker unavailable"):
            self.finish(45)
        self.assertNotIn("notified_at", agy.read_json(self.state)["turns"]["turn-a"])

    def test_conversations_keep_separate_timers(self):
        self.configure(smart_stop_enabled=True)
        self.now += 30
        agy.handle_hook("pre_invocation", {"conversationId": "turn-b", "invocationNum": 1})
        self.finish(15)
        self.toast.assert_called_once()
        self.now += 30
        agy.handle_hook("stop", {"conversationId": "turn-b", "fullyIdle": True,
                                 "terminationReason": "NO_TOOL_CALL"})
        self.assertEqual(self.toast.call_count, 2)


class TranscriptAndConfigTests(IsolatedTest):
    def test_transcript_timestamp_fallback_and_summary(self):
        self.configure(smart_stop_enabled=True)
        transcript = self.temp / "transcript.jsonl"
        now = time.time()
        records = [
            {"type": "USER_EXPLICIT", "timestamp": now - 120},
            {"type": "PLANNER_RESPONSE", "content": "旧结果"},
            {"type": "USER_EXPLICIT", "timestamp": datetime.fromtimestamp(now - 58, timezone.utc).isoformat()},
            {"type": "PLANNER_RESPONSE", "content": "## 已完成 **构建**，验证 [结果](https://example.org)\n`全部通过`"},
        ]
        transcript.write_text("\n".join(json.dumps(row) for row in records) + "\n{partial",
                              encoding="utf-8")
        with patch.object(agy.time, "time", return_value=now), \
             patch.object(agy, "is_focused", return_value=False), \
             patch.object(agy, "spawn_toast") as toast:
            agy.handle_hook("stop", {"fullyIdle": True, "terminationReason": "NO_TOOL_CALL",
                                     "transcriptPath": str(transcript)})
        toast.assert_called_once_with("Antigravity · 已完成", "耗时 58s · 已完成 构建，验证 结果 全部通过", "success")

    def test_bounded_tail_and_summary_length(self):
        transcript = self.temp / "large.jsonl"
        transcript.write_text("x" * 300000 + "\n" + json.dumps({
            "type": "PLANNER_RESPONSE", "content": "结果" * 100}), encoding="utf-8")
        started, summary = agy.transcript_info(str(transcript))
        self.assertIsNone(started)
        self.assertEqual(len(summary), 80)
        self.assertEqual(agy.transcript_info(str(self.temp / "missing")), (None, ""))

    def test_prompt_time_new_turn_clears_stale_dedup(self):
        self.configure(smart_stop_enabled=True)
        now = time.time()
        transcript = self.temp / "transcript.jsonl"
        key = agy.session_key({"transcriptPath": str(transcript)})
        agy.write_json(self.state, {"turns": {key: {"started_at": now - 200,
                                                   "notified_at": now - 150}}})
        transcript.write_text(json.dumps({"type": "USER_EXPLICIT", "timestamp": now - 60}), encoding="utf-8")
        with patch.object(agy.time, "time", return_value=now), \
             patch.object(agy, "is_focused", return_value=False), \
             patch.object(agy, "spawn_toast") as toast:
            agy.handle_hook("stop", {"transcriptPath": str(transcript),
                                     "fullyIdle": True, "terminationReason": "NO_TOOL_CALL"})
        toast.assert_called_once()

    def test_config_command_updates_and_preserves_settings(self):
        self.configure(notify_on_error=False)
        result = self.cli("config", "--min-duration", "60", "--mute", "true",
                          "--smart-stop", "false", "--always-notify-question", "false")
        self.assertEqual(result.returncode, 0, result.stderr)
        config = json.loads(result.stdout)
        self.assertEqual(config["min_duration_sec"], 60)
        self.assertFalse(config["enabled"])
        self.assertFalse(config["smart_stop_enabled"])
        self.assertTrue(config["skip_question_when_focused"])
        self.assertFalse(config["notify_on_error"])
        result = self.cli("config", "--mute", "false")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["enabled"])

    def test_negative_threshold_rejected(self):
        result = self.cli("config", "--min-duration", "-1")
        self.assertEqual(result.returncode, 2)
        self.assertFalse(self.config.exists())

    def test_corrupt_state_and_config_recover(self):
        self.state.write_text("{partial", encoding="utf-8")
        self.config.write_text("{partial", encoding="utf-8")
        agy.handle_hook("pre_invocation", {"invocationNum": 1})
        self.assertIn("default", agy.read_json(self.state)["turns"])
        self.assertEqual(agy.load_config(), agy.DEFAULTS)


class ToastTransportTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.configure(ui_mode="toast")
        self.sound_worker = self.stack.enter_context(patch.object(agy, "spawn_sound"))

    def test_levels_overrides_click_targets_and_literal_text(self):
        import winotify
        for level, (sound, duration) in agy.LEVELS.items():
            with self.subTest(level=level), patch.object(agy, "ensure_protocol"), \
                 patch.object(winotify.Notification, "show", autospec=True) as show:
                agy.show_toast("标题", "内容", level)
                notification = show.call_args.args[0]
                self.assertEqual(notification.duration, duration)
                self.assertEqual(notification.launch, agy.FOCUS_URI)
                self.assertIn("切回 AGY", notification.actions[0])
                self.assertIn(agy.FOCUS_URI, notification.actions[0])
                from winotify import audio
                self.assertIn(str(getattr(audio, agy.SOUNDS[sound])), notification.audio)
        with patch.object(agy, "ensure_protocol"), \
             patch.object(winotify.Notification, "show", autospec=True) as show:
            agy.show_toast("任务", "完成", "info", sound="silent", duration="long")
            self.assertEqual(show.call_args.args[0].duration, "long")
            from winotify import audio
            self.assertIs(show.call_args.args[0].audio, audio.Silent)

    def test_conversation_jump_uri_auto_discovery_and_parsing(self):
        import winotify
        conv_id = "166e0b5f-0372-40d6-94b8-1d1f69203d77"
        tf = self.brain / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
        tf.parent.mkdir(parents=True, exist_ok=True)
        tf.write_text(json.dumps({
            "type": "USER_INPUT",
            "content": "<USER_REQUEST>\n测试跳转到当前对话\n</USER_REQUEST>"
        }), encoding="utf-8")
        with patch.object(agy, "ensure_protocol"), \
             patch.object(winotify.Notification, "show", autospec=True) as show:
            agy.show_toast("标题", "内容", "success")
            notification = show.call_args.args[0]
            expected_uri = f"{agy.FOCUS_URI}/{conv_id}"
            self.assertEqual(notification.launch, expected_uri)
            self.assertIn(expected_uri, notification.actions[0])
        parsed_cid, parsed_title = agy.parse_focus_uri(expected_uri)
        self.assertEqual(parsed_cid, conv_id)
        self.assertEqual(parsed_title, "测试跳转到当前对话")

    def test_generated_xml_preserves_ps_special_chars(self):
        message = '价格 $5 & <ok> ]]>' + ' `text` "@\n$(Write-Error boom)'
        scripts = []

        def capture(arguments, **kwargs):
            scripts.append(base64_decode(arguments[-1]))
            return subprocess.CompletedProcess(arguments, 0, b"", b"")

        with patch.object(agy, "ensure_protocol"), patch.object(agy.subprocess, "run", side_effect=capture):
            agy.show_toast("Test $title", message, "info")
        # PowerShell expands backtick-escaped literals before parsing the XML.
        xml = scripts[0].split('$Template = @"', 1)[1].split('\n"@', 1)[0]
        xml = xml.replace("`$", "$").replace("``", "`")
        root = ET.fromstring(xml.strip())
        texts = [element.text for element in root.findall(".//text")]
        expected = "\n".join(" ".join(line.split()) for line in message.splitlines() if line.strip())
        self.assertEqual(texts, ["Test $title", expected])
        self.assertEqual(root.attrib["launch"], agy.FOCUS_URI)
        self.assertEqual(root.find(".//action").attrib["arguments"], agy.FOCUS_URI)

    def test_delivery_failure_returns_cli_error(self):
        with patch.object(agy, "ensure_protocol"), patch.object(
                agy.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, b"", b"WinRT failure")):
            with self.assertRaisesRegex(RuntimeError, "WinRT failure"):
                agy.show_toast("标题", "内容", "error")

    def test_async_worker_has_detached_and_silent_pipes(self):
        with patch.object(agy.subprocess, "Popen") as popen:
            agy.spawn_toast("标题", "内容", "success")
        arguments, = popen.call_args.args
        self.assertEqual(arguments[2], "_toast")
        self.assertIn("pythonw.exe", arguments[0])
        self.assertEqual(popen.call_args.kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(popen.call_args.kwargs["stderr"], subprocess.DEVNULL)
        self.assertTrue(popen.call_args.kwargs["creationflags"] & subprocess.DETACHED_PROCESS)


def base64_decode(value):
    import base64
    return base64.b64decode(value).decode("utf-16-le")


class FocusTests(unittest.TestCase):
    def make_windows(self):
        windows = agy.Windows.__new__(agy.Windows)
        windows.u = MagicMock()
        windows.k = MagicMock()
        windows.k.GetCurrentThreadId.return_value = 10
        windows.u.GetAsyncKeyState.return_value = 0
        windows.u.IsIconic.return_value = True
        windows.u.IsZoomed.return_value = False
        windows.u.GetWindowPlacement.return_value = False
        windows.main_windows = MagicMock(return_value=[{"hwnd": 123, "thread_id": 30}])
        windows.foreground = MagicMock(side_effect=[
            {"is_antigravity": False, "thread_id": 20},
            {"is_antigravity": False, "thread_id": 20},
            {"is_antigravity": True, "thread_id": 30},
        ])
        return windows

    def test_focus_restores_window_and_detaches_both_threads(self):
        windows = self.make_windows()
        self.assertTrue(windows.focus())
        windows.u.ShowWindow.assert_called_once_with(123, 9)
        windows.u.SetForegroundWindow.assert_called_once_with(123)
        self.assertEqual(windows.u.AttachThreadInput.call_args_list, [
            call(10, 20, True), call(10, 30, True),
            call(10, 30, False), call(10, 20, False)])
        self.assertEqual(windows.u.keybd_event.call_args_list,
                         [call(0x12, 0, 0, 0), call(0x12, 0, 2, 0)])

    def test_focus_does_not_call_show_window_or_switch_when_maximized_or_visible(self):
        windows = self.make_windows()
        windows.u.IsIconic.return_value = False
        windows.u.IsZoomed.return_value = True
        self.assertTrue(windows.focus())
        windows.u.ShowWindow.assert_not_called()
        windows.u.SwitchToThisWindow.assert_not_called()
        windows.u.SetForegroundWindow.assert_called_once_with(123)
        self.assertGreater(windows.u.SetWindowPos.call_count, 0)
        for c in windows.u.SetWindowPos.call_args_list:
            flags = c.args[6]
            self.assertEqual(flags, 0x0013)
            self.assertEqual(flags & 0x0040, 0)

    def test_focus_restores_minimized_maximized_window_with_sw_showmaximized(self):
        windows = self.make_windows()
        windows.u.IsIconic.return_value = True

        def fake_placement(hwnd, wp_ref):
            wp = getattr(wp_ref, "_obj", wp_ref)
            wp.flags = 0x0002
            return True

        windows.u.GetWindowPlacement.side_effect = fake_placement
        self.assertTrue(windows.focus())
        windows.u.ShowWindow.assert_called_once_with(123, 3)

    @patch.object(agy, "DEVTOOLS_PORT_FILE")
    @patch("urllib.request.urlopen")
    @patch("socket.create_connection")
    @patch.object(agy, "_ws_send")
    @patch.object(agy, "_ws_recv")
    def test_activate_conversation_cdp_only_brings_matched_page_to_front(
        self, mock_ws_recv, mock_ws_send, mock_connect, mock_urlopen, mock_port_file
    ):
        mock_port_file.is_file.return_value = True
        mock_port_file.read_text.return_value = "9222\n"

        pages = [
            {"type": "page", "url": "http://127.0.0.1:9222/hub", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/page/1"},
            {"type": "page", "url": "http://127.0.0.1:9222/hub", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/page/2"},
        ]
        resp_mock = MagicMock()
        resp_mock.read.return_value = json.dumps(pages).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = resp_mock

        sock1 = MagicMock()
        sock1.recv.return_value = b"HTTP/1.1 101 Switching Protocols\r\n\r\n"
        sock1.__enter__.return_value = sock1
        sock2 = MagicMock()
        sock2.recv.return_value = b"HTTP/1.1 101 Switching Protocols\r\n\r\n"
        sock2.__enter__.return_value = sock2
        mock_connect.side_effect = [sock1, sock2]

        mock_ws_recv.side_effect = [
            {"result": {"result": {"value": {"ok": False}}}},
            {"result": {"result": {"value": {"ok": True, "method": "dom_click"}}}},
            {"id": 2, "result": {}},
        ]

        result = agy.activate_conversation_cdp("conv-123", "Test Title")
        self.assertTrue(result.get("ok"))
        self.assertEqual(result.get("method"), "dom_click")

        send_calls = mock_ws_send.call_args_list
        self.assertEqual(len(send_calls), 3)

        s1, m1_str = send_calls[0].args
        m1 = json.loads(m1_str)
        self.assertIs(s1, sock1)
        self.assertEqual(m1["method"], "Runtime.evaluate")

        s2, m2_str = send_calls[1].args
        m2 = json.loads(m2_str)
        self.assertIs(s2, sock2)
        self.assertEqual(m2["method"], "Runtime.evaluate")

        s3, m3_str = send_calls[2].args
        m3 = json.loads(m3_str)
        self.assertIs(s3, sock2)
        self.assertEqual(m3["method"], "Page.bringToFront")

        sock1_methods = [
            json.loads(c.args[1])["method"]
            for c in send_calls if c.args[0] is sock1
        ]
        self.assertNotIn("Page.bringToFront", sock1_methods)

    def test_focus_failure_still_detaches_threads(self):
        windows = self.make_windows()
        windows.u.SetForegroundWindow.side_effect = OSError("focus failed")
        with self.assertRaisesRegex(OSError, "focus failed"):
            windows.focus()
        self.assertEqual(windows.u.AttachThreadInput.call_args_list[-2:],
                         [call(10, 30, False), call(10, 20, False)])

    def test_held_alt_not_modified(self):
        windows = self.make_windows()
        windows.u.GetAsyncKeyState.return_value = 0x8000
        self.assertTrue(windows.focus())
        windows.u.keybd_event.assert_not_called()

    def test_missing_window_reports_failure(self):
        windows = self.make_windows()
        windows.main_windows.return_value = []
        self.assertFalse(windows.focus())
        windows.u.SetForegroundWindow.assert_not_called()

    def test_protocol_command_uses_windowless_launcher(self):
        command = agy.protocol_command()
        self.assertTrue(command.endswith(f'"{SCRIPT}" focus "%1"'))
        self.assertTrue("pythonw.exe" in command.lower() or "pyw.exe" in command.lower())


class IslandBridgeAndConfigTests(IsolatedTest):
    def test_config_cli_ui_mode_and_direct_submit(self):
        res = self.cli("config", "--ui-mode", "island", "--direct-submit", "all")
        self.assertEqual(res.returncode, 0, res.stderr)
        cfg = json.loads(res.stdout)
        self.assertEqual(cfg["ui_mode"], "island")
        self.assertEqual(cfg["island_direct_submit"], "all")

        res2 = self.cli("config", "--ui-mode", "toast", "--direct-submit", "safe")
        self.assertEqual(res2.returncode, 0, res2.stderr)
        cfg2 = json.loads(res2.stdout)
        self.assertEqual(cfg2["ui_mode"], "toast")
        self.assertEqual(cfg2["island_direct_submit"], "safe")

    @patch.object(agy, "ensure_island_daemon")
    @patch("urllib.request.urlopen")
    def test_dispatch_island_event_healthy_daemon(self, mock_urlopen, mock_ensure):
        mock_ensure.return_value = (True, 51519, "test_token_123")
        resp_mock = MagicMock()
        resp_mock.status = 200
        mock_urlopen.return_value.__enter__.return_value = resp_mock

        ev_payload = {"type": "approval", "title": "Test Title", "message": "Test Message"}
        ok = agy.dispatch_island_event("approval", ev_payload)
        self.assertTrue(ok)

        mock_ensure.assert_called_once()
        req = mock_urlopen.call_args[0][0]
        self.assertEqual(req.full_url, "http://127.0.0.1:51519/event")
        self.assertEqual(req.headers.get("X-island-token"), "test_token_123")
        self.assertEqual(json.loads(req.data.decode("utf-8")), ev_payload)

    @patch.object(agy, "ensure_island_daemon", return_value=(False, 0, ""))
    @patch.object(agy, "show_toast_winotify")
    @patch.object(agy, "spawn_sound")
    def test_dispatch_island_event_fallback_to_toast_when_daemon_unreachable(
        self, mock_sound, mock_toast_winotify, mock_ensure
    ):
        self.configure(ui_mode="island")
        agy.show_toast("Approval Title", "Approval Message", "question")
        mock_toast_winotify.assert_called_once()
        mock_sound.assert_called_once_with("reminder")

    @patch.object(agy, "dispatch_island_event")
    @patch.object(agy, "show_toast_winotify")
    @patch.object(agy, "spawn_sound")
    def test_show_toast_uses_winotify_when_ui_mode_is_toast(
        self, mock_sound, mock_toast_winotify, mock_dispatch
    ):
        self.configure(ui_mode="toast")
        agy.show_toast("Toast Title", "Toast Message", "info")
        mock_dispatch.assert_not_called()
        mock_toast_winotify.assert_called_once()


class CdpApprovalTests(unittest.TestCase):
    @patch.object(agy, "DEVTOOLS_PORT_FILE")
    @patch("urllib.request.urlopen")
    @patch("socket.create_connection")
    @patch.object(agy, "_ws_send")
    @patch.object(agy, "_ws_recv")
    def test_check_pending_approval_cdp(
        self, mock_ws_recv, mock_ws_send, mock_connect, mock_urlopen, mock_port_file
    ):
        mock_port_file.is_file.return_value = True
        mock_port_file.read_text.return_value = "9222\n"

        pages = [
            {"type": "page", "url": "http://127.0.0.1:9222/hub", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/page/1"}
        ]
        resp_mock = MagicMock()
        resp_mock.read.return_value = json.dumps(pages).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = resp_mock

        sock = MagicMock()
        sock.recv.return_value = b"HTTP/1.1 101 Switching Protocols\r\n\r\n"
        sock.__enter__.return_value = sock
        mock_connect.return_value = sock

        mock_ws_recv.return_value = {
            "result": {"result": {"value": {"pending": True, "conversation_id": "conv-456"}}}
        }

        res = agy.check_pending_approval_cdp("conv-456")
        self.assertTrue(res.get("pending"))
        self.assertEqual(res.get("conversation_id"), "conv-456")

        sent_payloads = [json.loads(c.args[1]) for c in mock_ws_send.call_args_list]
        methods = [p.get("method") for p in sent_payloads]
        self.assertNotIn("Page.bringToFront", methods)

    @patch.object(agy, "DEVTOOLS_PORT_FILE")
    @patch("urllib.request.urlopen")
    @patch("socket.create_connection")
    @patch.object(agy, "_ws_send")
    @patch.object(agy, "_ws_recv")
    def test_resolve_approval_cdp_submit_and_skip(
        self, mock_ws_recv, mock_ws_send, mock_connect, mock_urlopen, mock_port_file
    ):
        mock_port_file.is_file.return_value = True
        mock_port_file.read_text.return_value = "9222\n"

        pages = [
            {"type": "page", "url": "http://127.0.0.1:9222/hub", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/page/1"}
        ]
        resp_mock = MagicMock()
        resp_mock.read.return_value = json.dumps(pages).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = resp_mock

        sock = MagicMock()
        sock.recv.return_value = b"HTTP/1.1 101 Switching Protocols\r\n\r\n"
        sock.__enter__.return_value = sock
        mock_connect.return_value = sock

        # Test submit
        mock_ws_recv.return_value = {
            "result": {"result": {"value": {"ok": True, "action": "submit"}}}
        }
        res_sub = agy.resolve_approval_cdp("conv-456", action="submit")
        self.assertTrue(res_sub.get("ok"))
        self.assertEqual(res_sub.get("action"), "submit")

        # Test skip
        mock_ws_recv.return_value = {
            "result": {"result": {"value": {"ok": True, "action": "skip"}}}
        }
        res_skip = agy.resolve_approval_cdp("conv-456", action="skip")
        self.assertTrue(res_skip.get("ok"))
        self.assertEqual(res_skip.get("action"), "skip")

        # Confirm no Page.bringToFront was ever invoked (no focus stealing!)
        sent_payloads = [json.loads(c.args[1]) for c in mock_ws_send.call_args_list]
        methods = [p.get("method") for p in sent_payloads]
        self.assertNotIn("Page.bringToFront", methods)


class LiveSmokeTest(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.configure(ui_mode="toast", hub_enabled=False)

    def test_live_status_reports_registered_app_and_clean_json(self):
        result = self.cli("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        status = json.loads(result.stdout)
        self.assertTrue(status["app_id"]["registered_in_start_apps"])
        self.assertTrue(status["app_id"]["enabled"])
        self.assertIn("is_antigravity", status["foreground"])

    def test_live_toast_via_send(self):
        result = self.cli("send", "--title", "Antigravity · 通知系统已就绪",
                          "--message", "agy-notify 实测通知：提示音已启用，点击此通知或「切回 AGY」可返回 Antigravity。",
                          "--level", "success", timeout=18)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertTrue(json.loads(result.stdout)["sent"])
        self.assertGreater(agy.read_json(self.state)["last_sent_at"], time.time() - 20)
        self.assertTrue(agy.protocol_status()["registered"])




class AuditFindingsAgyNotifyTests(IsolatedTest):
    """Verify Findings 4, 5, 7, 8 in agy_notify.py."""

    @patch.object(agy, "dispatch_island_event")
    def test_show_toast_preserves_approval_type(self, mock_dispatch):
        # Finding 4: Approval flows preserve type="approval" instead of overwriting with meta.kind
        mock_dispatch.return_value = True
        self.configure(ui_mode="island")

        agy.show_toast(
            "Antigravity · 待你批准操作",
            "删除测试",
            "question",
            meta={"kind": "delete_ask", "targets": ["P:/test.pdf"]}
        )

        mock_dispatch.assert_called_once()
        ev_type, payload = mock_dispatch.call_args[0]
        self.assertEqual(ev_type, "approval")
        self.assertEqual(payload["type"], "approval")
        self.assertEqual(payload["meta"]["kind"], "delete_ask")

    @patch.object(agy, "ensure_island_daemon")
    @patch("urllib.request.urlopen")
    def test_island_http_utf8_charset(self, mock_urlopen, mock_ensure):
        # Finding 8: Charset=utf-8 on island HTTP POST headers
        mock_ensure.return_value = (True, 51519, "test-token")
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        # dispatch_island_event
        ok1 = agy.dispatch_island_event("approval", {"msg": "中文测试"})
        self.assertTrue(ok1)
        req1 = mock_urlopen.call_args[0][0]
        self.assertEqual(req1.headers["Content-type"], "application/json; charset=utf-8")

        # dismiss_island_daemon
        with patch.object(agy, "is_island_running", return_value=(True, 51519, "test-token")):
            ok2 = agy.dismiss_island_daemon()
            self.assertTrue(ok2)
            req2 = mock_urlopen.call_args[0][0]
            self.assertEqual(req2.headers["Content-type"], "application/json; charset=utf-8")

    @patch.object(agy, "DEVTOOLS_PORT_FILE")
    @patch("urllib.request.urlopen")
    @patch("socket.create_connection")
    @patch.object(agy, "_ws_send")
    @patch.object(agy, "_ws_recv")
    def test_cdp_await_promise_and_status_contracts(
        self, mock_ws_recv, mock_ws_send, mock_connect, mock_urlopen, mock_port_file
    ):
        # Finding 5: awaitPromise: True and exact status contracts
        mock_port_file.is_file.return_value = True
        mock_port_file.read_text.return_value = "9222\n"

        pages = [
            {"type": "page", "url": "http://127.0.0.1:9222/hub", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/page/1"}
        ]
        resp_mock = MagicMock()
        resp_mock.read.return_value = json.dumps(pages).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = resp_mock

        sock = MagicMock()
        sock.recv.return_value = b"HTTP/1.1 101 Switching Protocols\r\n\r\n"
        sock.__enter__.return_value = sock
        mock_connect.return_value = sock

        # 1. When not active on conversation:
        mock_ws_recv.return_value = {
            "result": {"result": {"value": {"active": False}}}
        }
        res_not_active = agy.check_pending_approval_cdp("conv-999")
        self.assertIsNone(res_not_active.get("pending"))
        self.assertEqual(res_not_active.get("status"), "not_active")

        # 2. When active and no card found -> resolved:
        mock_ws_recv.return_value = {
            "result": {"result": {"value": {"active": True, "pending": False, "status": "resolved"}}}
        }
        res_resolved = agy.check_pending_approval_cdp("conv-999")
        self.assertFalse(res_resolved.get("pending"))
        self.assertEqual(res_resolved.get("status"), "resolved")

        # 3. resolve_approval_cdp passes awaitPromise: True
        mock_ws_recv.return_value = {
            "result": {"result": {"value": {"ok": True, "action": "submit"}}}
        }
        agy.resolve_approval_cdp("conv-999", action="submit")
        sent = [json.loads(c.args[1]) for c in mock_ws_send.call_args_list]
        self.assertTrue(any(s.get("params", {}).get("awaitPromise") is True for s in sent))

    @unittest.skipUnless(shutil.which("node"), "Node.js not installed")
    def test_node_dom_innermost_card_matching(self):
        # Real Node.js DOM fixture test
        node_script = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "test_node_dom.js"
        res = subprocess.run(["node", str(node_script)], capture_output=True, text=True, timeout=10)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("SUCCESS: Innermost card matching perfectly verified", res.stdout)

    @patch.object(agy, "DEVTOOLS_PORT_FILE")
    @patch("urllib.request.urlopen")
    @patch("socket.create_connection")
    @patch.object(agy, "_ws_send")
    @patch.object(agy, "_ws_recv")
    @patch.object(agy, "Windows")
    @patch("time.sleep")
    def test_resolve_approval_restores_non_agy_foreground_only_when_stolen(
        self, mock_sleep, mock_win_cls, mock_ws_recv, mock_ws_send, mock_connect, mock_urlopen, mock_port_file
    ):
        mock_port_file.is_file.return_value = True
        mock_port_file.read_text.return_value = "9222\n"
        pages = [{"type": "page", "url": "http://127.0.0.1:9222/hub", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/page/1"}]
        resp_mock = MagicMock()
        resp_mock.read.return_value = json.dumps(pages).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = resp_mock
        sock = MagicMock()
        sock.recv.return_value = b"HTTP/1.1 101 Switching Protocols\r\n\r\n"
        sock.__enter__.return_value = sock
        mock_connect.return_value = sock
        mock_ws_recv.return_value = {"id": 1, "result": {"result": {"value": {"ok": True, "action": "submit"}}}}

        win = MagicMock()
        mock_win_cls.return_value = win
        edge_fg = {"hwnd": 397588, "is_antigravity": False, "title": "Edge"}
        agy_fg = {"hwnd": 66102, "is_antigravity": True, "title": "Antigravity"}

        # Case 1: caller in Edge, AGY steals focus after submit -> restores Edge once
        win.u.IsWindowVisible.return_value = True
        win.describe.return_value = edge_fg
        win.foreground.side_effect = [agy_fg]
        res = agy.resolve_approval_cdp("conv-1", action="submit", caller_hwnd=397588)
        self.assertTrue(res.get("ok"))
        win.restore_foreground.assert_called_once_with(397588)

        # Case 2: caller already in AGY -> never restores
        win.reset_mock()
        win.foreground.side_effect = None
        win.foreground.return_value = agy_fg
        res2 = agy.resolve_approval_cdp("conv-1", action="submit", caller_hwnd=0)
        self.assertTrue(res2.get("ok"))
        win.restore_foreground.assert_not_called()

        # Case 3: caller in Edge and stays in Edge -> no unnecessary restore
        win.reset_mock()
        win.foreground.return_value = edge_fg
        res3 = agy.resolve_approval_cdp("conv-1", action="skip", caller_hwnd=0)
        self.assertTrue(res3.get("ok"))
        win.restore_foreground.assert_not_called()

    def test_windows_restore_foreground_refuses_antigravity_and_restores_other(self):
        windows = agy.Windows.__new__(agy.Windows)
        windows.u = MagicMock()
        windows.k = MagicMock()
        windows.k.GetCurrentThreadId.return_value = 999
        windows.u.IsWindowVisible.return_value = True
        windows.u.AttachThreadInput.return_value = True

        # Refuses restoring to an Antigravity HWND
        windows.describe = MagicMock(return_value={"hwnd": 200, "is_antigravity": True, "thread_id": 22})
        self.assertFalse(windows.restore_foreground(200))
        windows.u.SetForegroundWindow.assert_not_called()

        # Restores visible non-AGY window cleanly and detaches threads
        windows.describe = MagicMock(return_value={"hwnd": 397588, "is_antigravity": False, "thread_id": 33})
        windows.foreground = MagicMock(return_value={"hwnd": 200, "is_antigravity": True, "thread_id": 22})
        windows.u.GetForegroundWindow.return_value = 397588
        self.assertTrue(windows.restore_foreground(397588))
        windows.u.SetForegroundWindow.assert_called_once_with(397588)
        self.assertEqual(
            [c.args for c in windows.u.AttachThreadInput.call_args_list],
            [(999, 22, True), (999, 33, True), (999, 33, False), (999, 22, False)],
        )

    def test_restore_foreground_alt_unlock_fallback_and_silent_focus_hook(self):
        windows = agy.Windows.__new__(agy.Windows)
        windows.u = MagicMock()
        windows.k = MagicMock()
        windows.k.GetCurrentThreadId.return_value = 999
        windows.u.IsWindowVisible.return_value = True
        windows.u.AttachThreadInput.return_value = True
        windows.u.GetAsyncKeyState.return_value = 0
        windows.describe = MagicMock(return_value={"hwnd": 397588, "is_antigravity": False, "thread_id": 33})
        windows.foreground = MagicMock(return_value={"hwnd": 200, "is_antigravity": True, "thread_id": 22})
        # First attempt fails to take foreground (returns 200), retry with Alt unlock succeeds (returns 397588)
        windows.u.GetForegroundWindow.side_effect = [200, 397588]

        self.assertTrue(windows.restore_foreground(397588))
        self.assertEqual(
            [c.args for c in windows.u.keybd_event.call_args_list],
            [(0x12, 0, 0, 0), (0x12, 0, 2, 0)],
        )
        self.assertEqual(windows.u.SetForegroundWindow.call_count, 2)

        # Delayed AGY focus steal (stolen at 4th probe after 3 clean probes) + JS silent focus hook
        with patch.object(agy, "DEVTOOLS_PORT_FILE") as mock_pf, \
             patch("urllib.request.urlopen") as mock_u, \
             patch("socket.create_connection") as mock_c, \
             patch.object(agy, "_ws_send") as mock_send, \
             patch.object(agy, "_ws_recv_reply") as mock_recv, \
             patch.object(agy, "Windows") as mock_win_cls, \
             patch("time.sleep"):
            mock_pf.is_file.return_value = True
            mock_pf.read_text.return_value = "9222\n"
            resp_mock = MagicMock()
            resp_mock.read.return_value = b"""[{"type": "page", "url": "http://127.0.0.1:9222/hub", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/page/1"}]"""
            mock_u.return_value.__enter__.return_value = resp_mock
            sock = MagicMock()
            sock.recv.return_value = b"HTTP/1.1 101 Switching Protocols\r\n\r\n"
            mock_c.return_value.__enter__.return_value = sock
            mock_recv.return_value = {"id": 1, "result": {"result": {"value": {"ok": True, "action": "submit"}}}}

            w = MagicMock()
            mock_win_cls.return_value = w
            edge_fg = {"hwnd": 397588, "is_antigravity": False, "title": "Edge"}
            agy_fg = {"hwnd": 200, "is_antigravity": True, "title": "Antigravity"}
            w.u.IsWindowVisible.return_value = True
            w.describe.return_value = edge_fg
            w.foreground.side_effect = [edge_fg, edge_fg, edge_fg, agy_fg, edge_fg, edge_fg]

            res = agy.resolve_approval_cdp("conv-1", action="submit", caller_hwnd=397588)
            self.assertTrue(res.get("ok"))
            w.restore_foreground.assert_called_once_with(397588)
            sent_expr = json.loads(mock_send.call_args[0][1])["params"]["expression"]
            self.assertIn("__agyNotifySilentUntil", sent_expr)

    def test_defaults_and_config_loading_island_direct_submit(self):
        self.assertEqual(agy.DEFAULTS["island_direct_submit"], "all")
        cfg = agy.load_config()
        self.assertEqual(cfg["island_direct_submit"], "all")
        self.configure(island_direct_submit="safe")
        self.assertEqual(agy.load_config()["island_direct_submit"], "safe")
        self.configure(island_direct_submit="off")
        self.assertEqual(agy.load_config()["island_direct_submit"], "off")

    def test_ws_recv_fragmented_tcp_and_ping_frame(self):
        s_client, s_server = socket.socketpair()
        try:
            ping_frame = b"\x89\x04ping"
            payload_json = json.dumps({"id": 10, "result": "fragmented_ok"}).encode("utf-8")
            text_frame = bytes([0x81, len(payload_json)]) + payload_json

            import threading

            def sender():
                combined = ping_frame + text_frame
                for i in range(len(combined)):
                    s_server.send(combined[i:i + 1])
                pong = s_server.recv(1024)
                self.assertEqual(pong[0], 0x8A)

            t = threading.Thread(target=sender)
            t.start()
            res = agy._ws_recv(s_client)
            t.join()
            self.assertEqual(res, {"id": 10, "result": "fragmented_ok"})
        finally:
            s_client.close()
            s_server.close()

    @patch.object(agy, "DEVTOOLS_PORT_FILE")
    @patch("urllib.request.urlopen")
    @patch("socket.create_connection")
    def test_ws_recv_reply_skips_unsolicited_events_in_check_approval(
        self, mock_connect, mock_urlopen, mock_port_file
    ):
        mock_port_file.is_file.return_value = True
        mock_port_file.read_text.return_value = "9222\n"

        pages = [
            {"type": "page", "url": "http://127.0.0.1:9222/hub", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/page/1"}
        ]
        resp_mock = MagicMock()
        resp_mock.read.return_value = json.dumps(pages).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = resp_mock

        s_client, s_server = socket.socketpair()
        mock_connect.return_value = s_client

        import threading

        def server_responder():
            # Receive handshake and send 101 Switching Protocols
            s_server.recv(4096)
            s_server.sendall(b"HTTP/1.1 101 Switching Protocols\r\n\r\n")
            # Receive evaluate request
            s_server.recv(4096)
            # Unsolicited CDP event
            ev = json.dumps({"method": "Page.frameNavigated", "params": {}}).encode("utf-8")
            s_server.sendall(bytes([0x81, len(ev)]) + ev)
            # Matched response with id 1
            resp = json.dumps({
                "id": 1,
                "result": {"result": {"value": {"pending": True, "active": True, "status": "pending"}}}
            }).encode("utf-8")
            s_server.sendall(bytes([0x81, len(resp)]) + resp)

        t = threading.Thread(target=server_responder)
        t.start()
        try:
            res = agy.check_pending_approval_cdp("conv-test-event")
            self.assertTrue(res.get("pending"))
            self.assertEqual(res.get("status"), "pending")
            self.assertEqual(res.get("conversation_id"), "conv-test-event")
        finally:
            t.join()
            s_server.close()

    @patch.object(agy, "show_toast")
    @patch.object(agy, "is_focused", return_value=False)
    def test_handle_approval_replay_cooldown(self, mock_focused, mock_show):
        now = 1000.0
        with patch.object(agy.time, "time", side_effect=lambda: now):
            # 1. Initial approval card triggers notification
            res1 = agy.handle_approval("Card Message 1", conversation_id="conv-replay")
            self.assertEqual(res1, 0)
            self.assertEqual(mock_show.call_count, 1)

            # 2. Same message within < 3.0s is deduped
            now += 1.5
            res2 = agy.handle_approval("Card Message 1", conversation_id="conv-replay")
            self.assertEqual(res2, 0)
            self.assertEqual(mock_show.call_count, 1)

            # 3. Same message after > 3.0s triggers again in same turn
            now += 2.0  # now = 1003.5 (> 3s since initial 1000.0)
            res3 = agy.handle_approval("Card Message 1", conversation_id="conv-replay")
            self.assertEqual(res3, 0)
            self.assertEqual(mock_show.call_count, 2)

            # 4. Distinct message triggers immediately
            now += 0.5
            res4 = agy.handle_approval("Different Card Message", conversation_id="conv-replay")
            self.assertEqual(res4, 0)
            self.assertEqual(mock_show.call_count, 3)

    @patch.object(agy, "DEVTOOLS_PORT_FILE")
    @patch("urllib.request.urlopen")
    @patch("socket.create_connection")
    @patch.object(agy, "_ws_send")
    @patch.object(agy, "_ws_recv_reply")
    def test_check_pending_approval_cdp_exception_or_malformed_returns_error(
        self, mock_recv, mock_send, mock_connect, mock_urlopen, mock_port_file
    ):
        mock_port_file.is_file.return_value = True
        mock_port_file.read_text.return_value = "9222\n"
        resp_mock = MagicMock()
        resp_mock.read.return_value = b"""[{"type": "page", "url": "http://127.0.0.1:9222/hub", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/page/1"}]"""
        mock_urlopen.return_value.__enter__.return_value = resp_mock
        sock_mock = MagicMock()
        sock_mock.recv.return_value = b"HTTP/1.1 101 Switching Protocols\r\n\r\n"
        mock_connect.return_value.__enter__.return_value = sock_mock

        # 1. Exception details returned by CDP
        mock_recv.return_value = {"id": 1, "result": {"exceptionDetails": {"text": "Uncaught ReferenceError"}}}
        res_exc = agy.check_pending_approval_cdp("")
        self.assertNotEqual(res_exc.get("status"), "resolved")
        self.assertEqual(res_exc.get("status"), "error")

        # 2. Missing or non-boolean pending value
        mock_recv.return_value = {"id": 1, "result": {"result": {"value": {"active": True, "pending": "invalid"}}}}
        res_mal = agy.check_pending_approval_cdp("")
        self.assertNotEqual(res_mal.get("status"), "resolved")
        self.assertEqual(res_mal.get("status"), "error")

    @patch.object(agy, "DEVTOOLS_PORT_FILE")
    @patch("urllib.request.urlopen")
    @patch("socket.create_connection")
    @patch.object(agy, "_ws_send")
    @patch.object(agy, "_ws_recv_reply")
    def test_resolve_approval_cdp_expected_command_snippet_matching(
        self, mock_recv, mock_send, mock_connect, mock_urlopen, mock_port_file
    ):
        mock_port_file.is_file.return_value = True
        mock_port_file.read_text.return_value = "9222\n"
        resp_mock = MagicMock()
        resp_mock.read.return_value = b"""[{"type": "page", "url": "http://127.0.0.1:9222/hub", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/page/1"}]"""
        mock_urlopen.return_value.__enter__.return_value = resp_mock
        sock_mock = MagicMock()
        sock_mock.recv.return_value = b"HTTP/1.1 101 Switching Protocols\r\n\r\n"
        mock_connect.return_value.__enter__.return_value = sock_mock

        # 1. Card text mismatches expected_command
        mock_recv.return_value = {"id": 1, "result": {"result": {"value": {"ok": False, "reason": "card_mismatch"}}}}
        res_mismatch = agy.resolve_approval_cdp("conv-1", action="submit", expected_command="git reset --hard HEAD~1")
        self.assertFalse(res_mismatch.get("ok"))
        self.assertEqual(res_mismatch.get("reason"), "card_mismatch")
        sent_expr = json.loads(mock_send.call_args[0][1])["params"]["expression"]
        self.assertIn("git reset --hard HEAD~1", sent_expr)
        self.assertIn("card_mismatch", sent_expr)

        # 2. Card text matches expected_command
        mock_recv.return_value = {"id": 1, "result": {"result": {"value": {"ok": True, "action": "submit"}}}}
        res_match = agy.resolve_approval_cdp("conv-1", action="submit", expected_command="git reset --hard HEAD~1")
        self.assertTrue(res_match.get("ok"))
        self.assertEqual(res_match.get("action"), "submit")

    @patch.object(agy, "DEVTOOLS_PORT_FILE")
    @patch("urllib.request.urlopen")
    @patch("socket.create_connection")
    @patch.object(agy, "_ws_send")
    @patch.object(agy, "_ws_recv_reply")
    def test_resolve_approval_cdp_full_command_matching_beyond_60_chars(
        self, mock_recv, mock_send, mock_connect, mock_urlopen, mock_port_file
    ):
        mock_port_file.is_file.return_value = True
        mock_port_file.read_text.return_value = "9222\n"
        resp_mock = MagicMock()
        resp_mock.read.return_value = b"""[{"type": "page", "url": "http://127.0.0.1:9222/hub", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/page/1"}]"""
        mock_urlopen.return_value.__enter__.return_value = resp_mock
        sock_mock = MagicMock()
        sock_mock.recv.return_value = b"HTTP/1.1 101 Switching Protocols\r\n\r\n"
        mock_connect.return_value.__enter__.return_value = sock_mock

        shared_prefix = "Remove-Item -LiteralPath 'C:\\very\\long\\shared\\prefix\\path\\segment\\"
        long_cmd = shared_prefix + "unique-target-alpha\\important.db' -Force"
        self.assertGreater(len(shared_prefix), 60)

        mock_recv.return_value = {"id": 1, "result": {"result": {"value": {"ok": False, "reason": "card_mismatch"}}}}
        res = agy.resolve_approval_cdp("conv-1", action="submit", expected_command=long_cmd)
        self.assertFalse(res.get("ok"))
        self.assertEqual(res.get("reason"), "card_mismatch")
        sent_expr = json.loads(mock_send.call_args[0][1])["params"]["expression"]
        self.assertNotIn("slice(0, 60)", sent_expr)
        self.assertIn("cardText.includes(normExp)", sent_expr)
        self.assertIn("unique-target-alpha", sent_expr)

    @patch.object(agy, "is_island_running", return_value=(True, 51519, "token-reload-test"))
    @patch("urllib.request.urlopen")
    def test_config_direct_submit_safe_calls_reload_config_when_island_running(
        self, mock_urlopen, mock_running
    ):
        resp_mock = MagicMock()
        resp_mock.status = 200
        mock_urlopen.return_value.__enter__.return_value = resp_mock
        ret = agy.main(["config", "--direct-submit", "safe"])
        self.assertEqual(ret, 0)
        mock_urlopen.assert_called_once()
        req = mock_urlopen.call_args[0][0]
        self.assertEqual(req.full_url, "http://127.0.0.1:51519/reload-config")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.headers.get("X-island-token"), "token-reload-test")

    @patch.object(agy, "DEVTOOLS_PORT_FILE")
    @patch("urllib.request.urlopen")
    @patch("socket.create_connection")
    @patch.object(agy, "_ws_send")
    @patch.object(agy, "_ws_recv_reply")
    def test_resolve_approval_cdp_falls_through_pages_on_card_not_found(
        self, mock_recv, mock_send, mock_connect, mock_urlopen, mock_port_file
    ):
        mock_port_file.is_file.return_value = True
        mock_port_file.read_text.return_value = "9222\n"
        pages = [
            {"type": "page", "url": "http://127.0.0.1:9222/c/conv-other", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/page/1"},
            {"type": "page", "url": "http://127.0.0.1:9222/c/conv-1", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/page/2"},
        ]
        resp_mock = MagicMock()
        resp_mock.read.return_value = json.dumps(pages).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = resp_mock
        sock_mock = MagicMock()
        sock_mock.recv.return_value = b"HTTP/1.1 101 Switching Protocols\r\n\r\n"
        mock_connect.return_value.__enter__.return_value = sock_mock

        # Page matching conv-1 checked first returns card_not_found, second page resolves ok
        mock_recv.side_effect = [
            {"id": 1, "result": {"result": {"value": {"ok": False, "reason": "card_not_found"}}}},
            {"id": 1, "result": {"result": {"value": {"ok": True, "action": "submit"}}}},
        ]
        res = agy.resolve_approval_cdp("conv-1", action="submit")
        self.assertTrue(res.get("ok"))
        self.assertEqual(mock_recv.call_count, 2)

    @unittest.skipUnless(shutil.which("node"), "Node.js not installed")
    def test_takeover_card_js_locator_matches_m0c_variants_and_rejects_plain_question(self):
        js_runner = agy._JS_FIND_INNERMOST_APPROVAL_CARD + r"""
class MiniEl {
  constructor(tag, attrs = {}, text = '', children = []) {
    this.tagName = tag.toUpperCase();
    this.attrs = attrs;
    this.value = attrs.value || '';
    this.placeholder = attrs.placeholder || '';
    this._ownText = text;
    this.children = [];
    this.parentElement = null;
    for (const c of children) this.appendChild(c);
    this._syncText();
  }
  appendChild(c) { c.parentElement = this; this.children.push(c); }
  _syncText() {
    let t = this._ownText || '';
    for (const ch of this.children) { ch._syncText(); t += ' ' + (ch.innerText || ''); }
    this.innerText = t.trim();
    this.textContent = this.innerText;
  }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  matches(sel) {
    sel = sel.trim();
    const tagM = sel.match(/^([a-zA-Z0-9_-]+)/);
    let rem = sel;
    if (tagM) {
      if (this.tagName.toLowerCase() !== tagM[1].toLowerCase()) return false;
      rem = sel.slice(tagM[1].length);
    }
    if (rem.startsWith('.')) {
      return (this.attrs.class || '').split(/\s+/).includes(rem.slice(1));
    }
    const attrM = rem.match(/^\[([^=\]]+)(?:="([^"]*)")?\]$/);
    if (attrM) {
      if (attrM[2] !== undefined) return this.attrs[attrM[1]] === attrM[2];
      return attrM[1] in this.attrs;
    }
    return !rem;
  }
  querySelectorAll(selector) {
    const res = [];
    const parts = selector.split(',').map(s => s.trim()).filter(Boolean);
    const walk = n => {
      for (const ch of n.children) {
        if (parts.some(p => ch.matches(p))) res.push(ch);
        walk(ch);
      }
    };
    walk(this);
    return res;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  closest(selector) {
    const parts = selector.split(',').map(s => s.trim()).filter(Boolean);
    let p = this;
    while (p) { if (parts.some(s => p.matches(s))) return p; p = p.parentElement; }
    return null;
  }
  contains(other) {
    let p = other;
    while (p) { if (p === this) return true; p = p.parentElement; }
    return false;
  }
}

function makeDoc(takeoverChildren) {
  const doc = { body: new MiniEl('body', {}, '', takeoverChildren), documentElement: null };
  doc.documentElement = doc.body;
  doc.querySelectorAll = sel => doc.body.querySelectorAll(sel);
  doc.querySelector = sel => doc.body.querySelector(sel);
  return doc;
}

// 1. Multi-line command M0c card where radiogroup alone lacks full command
const multiCmd = "Remove-Item 'P:\\\\tmp\\\\a.ps1'\n$oldLnk = 'C:\\\\demo\\\\Desktop\\\\a.lnk'";
const cmdCard = new MiniEl('div', { 'data-testid': 'interaction-takeover-card', id: 'cmd-card' }, '', [
  new MiniEl('div', { class: 'no-focus-agent-input' }, '', [
    new MiniEl('div', { class: 'header-slot' }, '', [
      new MiniEl('pre', {}, multiCmd),
      new MiniEl('textarea', { 'data-testid': 'permission-target-editor', value: multiCmd }),
    ]),
    new MiniEl('div', { role: 'radiogroup' }, '', [
      new MiniEl('label', { 'data-testid': 'ask-question-option' }, 'Yes, allow this time'),
      new MiniEl('label', { 'data-testid': 'ask-question-option' }, "Yes, and always allow 'Remove-Item ...'"),
      new MiniEl('textarea', { 'data-testid': 'ask-question-writein', placeholder: '(tell the agent what to do instead)' }),
      new MiniEl('button', { 'data-testid': 'interaction-skip-button' }, 'Skip'),
      new MiniEl('button', { 'data-testid': 'interaction-continue-button' }, 'Submit↵'),
    ]),
  ]),
]);
const m1 = findInnermostApprovalCard(makeDoc([cmdCard]));
if (!m1 || m1.card.attrs.id !== 'cmd-card') throw new Error('Case 1 failed: outer takeover card not selected');
if (!m1.card.querySelector('pre').innerText.includes('$oldLnk')) throw new Error('Case 1 failed: header pre missing from card');

// 2. escalate_admin variant ("Yes, allow" without "this time")
const adminCard = new MiniEl('div', { 'data-testid': 'interaction-takeover-card', id: 'admin-card' }, '', [
  new MiniEl('div', { class: 'no-focus-agent-input' }, '', [
    new MiniEl('textarea', { 'data-testid': 'permission-target-editor', value: 'Start-Process pwsh -Verb RunAs' }),
    new MiniEl('label', { 'data-testid': 'ask-question-option' }, 'Yes, allow'),
    new MiniEl('button', { 'data-testid': 'interaction-skip-button' }, 'Skip'),
    new MiniEl('button', { 'data-testid': 'interaction-continue-button' }, 'Submit↵'),
  ]),
]);
const m2 = findInnermostApprovalCard(makeDoc([adminCard]));
if (!m2 || m2.card.attrs.id !== 'admin-card') throw new Error('Case 2 failed: escalate_admin not matched');

// 3. download_url variant ("Yes, allow this download")
const dlCard = new MiniEl('div', { 'data-testid': 'interaction-takeover-card', id: 'dl-card' }, '', [
  new MiniEl('div', { class: 'no-focus-agent-input' }, '', [
    new MiniEl('dl', { 'data-testid': 'permission-download-details' }, 'URL https://example.com/a.zip'),
    new MiniEl('label', { 'data-testid': 'ask-question-option' }, 'Yes, allow this download'),
    new MiniEl('button', { 'data-testid': 'interaction-skip-button' }, 'Skip'),
    new MiniEl('button', { 'data-testid': 'interaction-continue-button' }, 'Submit↵'),
  ]),
]);
const m3 = findInnermostApprovalCard(makeDoc([dlCard]));
if (!m3 || m3.card.attrs.id !== 'dl-card') throw new Error('Case 3 failed: download_url not matched');

// 4. Plain ask_question questionnaire (must NOT match as approval card)
const qCard = new MiniEl('div', { 'data-testid': 'interaction-takeover-card', id: 'q-card' }, '', [
  new MiniEl('div', { class: 'no-focus-agent-input' }, '', [
    new MiniEl('span', {}, 'Which database backend do you prefer?'),
    new MiniEl('label', { 'data-testid': 'ask-question-option' }, 'PostgreSQL'),
    new MiniEl('label', { 'data-testid': 'ask-question-option' }, 'SQLite'),
    new MiniEl('button', { 'data-testid': 'interaction-skip-button' }, 'Skip'),
    new MiniEl('button', { 'data-testid': 'interaction-continue-button' }, 'Submit↵'),
  ]),
]);
const m4 = findInnermostApprovalCard(makeDoc([qCard]));
if (m4 !== null) throw new Error('Case 4 failed: plain ask_question misclassified as approval card');

console.log('TAKEOVER_VARIANTS_OK');
"""
        res = subprocess.run(["node", "-e", js_runner], capture_output=True, text=True, timeout=10)
        self.assertEqual(res.returncode, 0, res.stderr or res.stdout)
        self.assertIn("TAKEOVER_VARIANTS_OK", res.stdout)

    @unittest.skipUnless(shutil.which("node"), "Node.js not installed")
    @patch.object(agy, "DEVTOOLS_PORT_FILE")
    @patch("urllib.request.urlopen")
    @patch("socket.create_connection")
    @patch.object(agy, "_ws_send")
    @patch.object(agy, "_ws_recv_reply")
    def test_background_rpc_resolves_without_navigating_conversation(
        self, mock_recv, mock_send, mock_connect, mock_urlopen, mock_port_file
    ):
        mock_port_file.is_file.return_value = True
        mock_port_file.read_text.return_value = "9222\n"
        resp_mock = MagicMock()
        resp_mock.read.return_value = b"""[{"type": "page", "url": "http://127.0.0.1:9222/c/conv-active", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/page/1"}]"""
        mock_urlopen.return_value.__enter__.return_value = resp_mock
        sock_mock = MagicMock()
        sock_mock.recv.return_value = b"HTTP/1.1 101 Switching Protocols\r\n\r\n"
        mock_connect.return_value.__enter__.return_value = sock_mock

        mock_recv.return_value = {"id": 1, "result": {"result": {"value": {"ok": True, "action": "submit", "method": "bg_rpc"}}}}
        res = agy.resolve_approval_cdp("conv-bg", action="submit", expected_command="Remove-Item P:\\outside\\a.txt")
        self.assertTrue(res.get("ok"))
        self.assertEqual(res.get("method"), "bg_rpc")
        sent_res_expr = json.loads(mock_send.call_args[0][1])["params"]["expression"]
        self.assertIn("findCascadeRpcContext", sent_res_expr)
        self.assertNotIn("link.click()", sent_res_expr)

        mock_recv.return_value = {"id": 1, "result": {"result": {"value": {"active": True, "pending": True, "status": "pending", "conversation_id": "conv-bg"}}}}
        chk = agy.check_pending_approval_cdp("conv-bg")
        self.assertTrue(chk.get("pending"))
        sent_chk_payload = json.loads(mock_send.call_args[0][1])
        self.assertTrue(sent_chk_payload["params"].get("awaitPromise"))
        self.assertIn("findCascadeRpcContext", sent_chk_payload["params"]["expression"])

        js_runner = agy._JS_BACKGROUND_CASCADE_RPC + r"""
let statusVal = 9;
const rpcCtx = {
  getCascadeTrajectory: async ({ cascadeId }) => ({
    trajectory: {
      trajectoryId: 'traj-9',
      steps: [
        { status: 3 },
        {
          status: statusVal,
          metadata: { sourceTrajectoryStepInfo: { stepIndex: 12 } },
          step: { value: { commandLine: 'Remove-Item P:\\outside\\a.txt' } },
          requestedInteraction: {
            interaction: {
              case: 'permission',
              value: { resource: { target: 'Remove-Item P:\\outside\\a.txt' } }
            }
          }
        }
      ]
    }
  }),
  handleCascadeUserInteraction: async () => {}
};
const rootEl = {
  __reactContainer$test: {
    child: { memoizedProps: { value: {} }, sibling: { memoizedProps: { value: rpcCtx } } }
  }
};
global.document = { getElementById: (id) => (id === 'root' ? rootEl : null) };
(async () => {
  const ctx = findCascadeRpcContext();
  if (!ctx) throw new Error('Failed to find rpcCtx');
  const hit = await findCascadeWaitingPermission(ctx, 'conv-bg');
  if (!hit.found || hit.trajId !== 'traj-9' || hit.stepIndex !== 12 || !hit.target.includes('a.txt')) {
    throw new Error('Unexpected waiting hit: ' + JSON.stringify(hit));
  }
  statusVal = 3;
  const doneHit = await findCascadeWaitingPermission(ctx, 'conv-bg');
  if (!doneHit.loaded || doneHit.found) {
    throw new Error('Expected resolved hit when status=3');
  }
  console.log('BG_RPC_OK');
})();
"""
        node_res = subprocess.run(["node", "-e", js_runner], capture_output=True, text=True, timeout=10)
        self.assertEqual(node_res.returncode, 0, node_res.stderr or node_res.stdout)
        self.assertIn("BG_RPC_OK", node_res.stdout)


class AgyIslandAstAndStructuralTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ps_path = Path(__file__).resolve().parent / "agy_island.ps1"
        if not cls.ps_path.is_file():
            cls.ps_path = Path(__file__).resolve().parents[1] / "scripts" / "agy_island.ps1"
        cls.assertTrue(cls.ps_path.is_file(), f"agy_island.ps1 not found at {cls.ps_path}")
        cls.ps_text = cls.ps_path.read_text(encoding="utf-8")

    def test_powershell_ast_parse_zero_errors(self):
        ps_cmd = f"""& {{
            $p = "{str(self.ps_path).replace('\\', '\\\\')}"
            $errs = $null; $toks = $null;
            $ast = [System.Management.Automation.Language.Parser]::ParseFile($p, [ref]$toks, [ref]$errs);
            if ($errs.Count -ne 0) {{
                Write-Error ("AST Parse failed with " + $errs.Count + " errors: " + ($errs | Out-String))
                exit 1
            }}
            Write-Output "AST_OK"
        }}"""
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True, text=True, timeout=10
        )
        self.assertEqual(res.returncode, 0, f"PowerShell AST parse error: {res.stderr}")
        self.assertIn("AST_OK", res.stdout)

    def test_powershell_ast_structural_symbols_and_modes(self):
        ps_cmd = f"""& {{
            $p = "{str(self.ps_path).replace('\\', '\\\\')}"
            $errs = $null; $toks = $null;
            $ast = [System.Management.Automation.Language.Parser]::ParseFile($p, [ref]$toks, [ref]$errs);
            $funcNames = @($ast.FindAll({{ $args[0] -is [System.Management.Automation.Language.FunctionDefinitionAst] }}, $true) | ForEach-Object {{ $_.Name }})
            $varNames = @($ast.FindAll({{ $args[0] -is [System.Management.Automation.Language.VariableExpressionAst] }}, $true) | ForEach-Object {{ $_.VariablePath.UserPath }})
            [pscustomobject]@{{
                HasPositionWindow = $funcNames -contains "PositionWindow"
                HasDipsRect = $funcNames -contains "Get-ScreenDipsRect"
                HasUpdateQueue = $funcNames -contains "UpdateQueueUi"
                HasAdvanceQueue = $funcNames -contains "AdvanceQueueOrHide"
                HasRefreshSubmit = $funcNames -contains "RefreshApprovalSubmitButtonState"
                HasRenderEvent = $funcNames -contains "RenderEvent"
                HasIslandQueue = $varNames -contains "script:IslandQueue"
                HasApprovalMissStreak = $varNames -contains "script:ApprovalMissStreak"
                HasApprovalSeenPending = $varNames -contains "script:ApprovalSeenPending"
                HasDirectSubmitMode = $varNames -contains "global:DirectSubmitMode"
            }} | ConvertTo-Json
        }}"""
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True, text=True, timeout=10
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertTrue(data.get("HasPositionWindow"))
        self.assertTrue(data.get("HasDipsRect"))
        self.assertTrue(data.get("HasUpdateQueue"))
        self.assertTrue(data.get("HasAdvanceQueue"))
        self.assertTrue(data.get("HasRefreshSubmit"))
        self.assertTrue(data.get("HasRenderEvent"))
        self.assertTrue(data.get("HasIslandQueue"))
        self.assertTrue(data.get("HasApprovalMissStreak"))
        self.assertTrue(data.get("HasApprovalSeenPending"))
        self.assertTrue(data.get("HasDirectSubmitMode"))

    def test_structural_button_styling_queue_and_dip_handling(self):
        # 1. 'all' risk button styling in RefreshApprovalSubmitButtonState
        self.assertIn("#DC2626", self.ps_text)
        self.assertIn("✓ 批准高危 (Submit)", self.ps_text)
        self.assertIn("⚠ 高危直批已开启：点击将直接提交", self.ps_text)
        self.assertIn("#D97706", self.ps_text)
        self.assertIn("✓ 批准 (Submit)", self.ps_text)
        self.assertIn("#2F7CF6", self.ps_text)
        self.assertIn("#232731", self.ps_text)
        self.assertIn("🔒 需切回或开直批", self.ps_text)

        # 2. 2.2s grace period / miss streak
        self.assertIn("2.2", self.ps_text)
        self.assertIn("$script:ApprovalMissStreak", self.ps_text)
        self.assertIn("$script:ApprovalSeenPending", self.ps_text)
        self.assertIn("$script:ApprovalMissStreak -ge 2", self.ps_text)
        self.assertIn("$script:ApprovalMissStreak -ge 3", self.ps_text)

        # 3. Notification UI split in RenderEvent
        self.assertIn('$isApproval = ($ev.type -eq "approval")', self.ps_text)
        self.assertIn("$expDirectSubmitBtn.Visibility = [System.Windows.Visibility]::Collapsed", self.ps_text)
        self.assertIn("$expPurposeText.Text = [string]$ev.title", self.ps_text)
        self.assertIn("$expReasonText.Text = [string]$ev.message", self.ps_text)
        self.assertIn("$expTargetsBox.Visibility = [System.Windows.Visibility]::Collapsed", self.ps_text)

        # 4. $script:IslandQueue
        self.assertIn("$script:IslandQueue = New-Object System.Collections.ArrayList", self.ps_text)
        self.assertIn("$script:IslandQueue.Count", self.ps_text)
        self.assertIn("$script:IslandQueue.RemoveAt(0)", self.ps_text)
        self.assertIn("$expQueueText.Text = \"+$qCount\"", self.ps_text)

        # 5. PositionWindow DIP handling
        self.assertIn("function Get-ScreenDipsRect", self.ps_text)
        self.assertIn("function Get-CurrentWindowScale", self.ps_text)
        self.assertIn("TransformToDevice", self.ps_text)
        self.assertIn("PositionWindow", self.ps_text)
        self.assertIn("$dips.Left + 4.0", self.ps_text)
        self.assertIn("$dips.Right - $targetWidth - 4.0", self.ps_text)

    def test_powershell_ast_single_app_run_invocation(self):
        ps_cmd = f"""& {{
            $p = "{str(self.ps_path).replace('\\', '\\\\')}"
            $errs = $null; $toks = $null;
            $ast = [System.Management.Automation.Language.Parser]::ParseFile($p, [ref]$toks, [ref]$errs);
            $runInvocations = @($ast.FindAll({{
                $args[0] -is [System.Management.Automation.Language.InvokeMemberExpressionAst] -and
                $args[0].Member.Extent.Text -eq "Run" -and
                $args[0].Expression.Extent.Text -eq "`$app"
            }}, $true))
            [pscustomobject]@{{
                Errors = $errs.Count
                AppRunCount = $runInvocations.Count
            }} | ConvertTo-Json
        }}"""
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True, text=True, timeout=10
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(data.get("Errors"), 0)
        self.assertEqual(data.get("AppRunCount"), 1)

    def test_audit_fix_key_symbols_present(self):
        required_symbols = [
            "Invoke-IslandTransition",
            "FillBehavior]::Stop",
            "EventGeneration",
            "IsResolvingAction",
            "--expected-command-b64",
            "/reload-config",
            "Get-CurrentWindowScale",
            "$ctx.ConversationId",
            "$ctx.Generation",
            "$isLockedNow",
            "Set-StatusHint",
            "/dismiss-event",
            "resolve-event",
        ]
        for s in required_symbols:
            self.assertIn(s, self.ps_text, f"Symbol {s} missing in agy_island.ps1")

if __name__ == "__main__":
    unittest.main()
