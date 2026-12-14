"""Windows focus management, URI protocol registration, UIA activation, and hardware audio."""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import wave
import winreg

from .config_state import PROTOCOL_KEY, SCRIPT, SOUND_FILES


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", wt.UINT),
        ("flags", wt.UINT),
        ("showCmd", wt.UINT),
        ("ptMinPosition", wt.POINT),
        ("ptMaxPosition", wt.POINT),
        ("rcNormalPosition", wt.RECT),
    ]


class Windows:
    _parse_focus_uri_fn = None
    _activate_cdp_fn = None
    _activate_uia_fn = None

    def __init__(
        self,
        *,
        parse_focus_uri_fn=None,
        activate_cdp_fn=None,
        activate_uia_fn=None,
    ):
        self._parse_focus_uri_fn = parse_focus_uri_fn
        self._activate_cdp_fn = activate_cdp_fn
        self._activate_uia_fn = activate_uia_fn
        # Explicit pointer-sized signatures are essential on 64-bit Windows.
        self.u = ctypes.windll.user32
        self.k = ctypes.windll.kernel32
        self.callback_type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        signatures = [
            (self.u.GetForegroundWindow, [], wt.HWND),
            (self.u.GetWindowTextW, [wt.HWND, wt.LPWSTR, ctypes.c_int], ctypes.c_int),
            (self.u.GetWindowThreadProcessId, [wt.HWND, ctypes.POINTER(wt.DWORD)], wt.DWORD),
            (self.k.OpenProcess, [wt.DWORD, wt.BOOL, wt.DWORD], wt.HANDLE),
            (self.k.QueryFullProcessImageNameW,
             [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)], wt.BOOL),
            (self.k.CloseHandle, [wt.HANDLE], wt.BOOL),
            (self.k.GetCurrentThreadId, [], wt.DWORD),
            (self.u.EnumWindows, [self.callback_type, wt.LPARAM], wt.BOOL),
            (self.u.IsWindowVisible, [wt.HWND], wt.BOOL),
            (self.u.GetWindow, [wt.HWND, wt.UINT], wt.HWND),
            (self.u.GetWindowRect, [wt.HWND, ctypes.POINTER(wt.RECT)], wt.BOOL),
            (self.u.ShowWindow, [wt.HWND, ctypes.c_int], wt.BOOL),
            (self.u.IsIconic, [wt.HWND], wt.BOOL),
            (self.u.IsZoomed, [wt.HWND], wt.BOOL),
            (self.u.GetWindowPlacement, [wt.HWND, ctypes.POINTER(WINDOWPLACEMENT)], wt.BOOL),
            (self.u.SetWindowPos,
             [wt.HWND, ctypes.c_ssize_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT], wt.BOOL),
            (self.u.SetForegroundWindow, [wt.HWND], wt.BOOL),
            (self.u.BringWindowToTop, [wt.HWND], wt.BOOL),
            (self.u.AttachThreadInput, [wt.DWORD, wt.DWORD, wt.BOOL], wt.BOOL),
            (self.u.keybd_event, [wt.BYTE, wt.BYTE, wt.DWORD, ctypes.c_size_t], None),
            (self.u.GetAsyncKeyState, [ctypes.c_int], wt.SHORT),
        ]
        for fn, args, result in signatures:
            fn.argtypes, fn.restype = args, result

    def _restore_if_minimized(self, hwnd: int) -> None:
        if not self.u.IsIconic(hwnd):
            return
        wp = WINDOWPLACEMENT()
        wp.length = ctypes.sizeof(WINDOWPLACEMENT)
        if self.u.GetWindowPlacement(hwnd, ctypes.byref(wp)):
            if (wp.flags & 0x0002) or wp.showCmd == 3:
                self.u.ShowWindow(hwnd, 3)
                return
        self.u.ShowWindow(hwnd, 9)

    _restore_minimized_window = _restore_if_minimized

    def describe(self, hwnd) -> dict:
        title = ctypes.create_unicode_buffer(2048)
        self.u.GetWindowTextW(hwnd, title, len(title))
        pid = wt.DWORD()
        thread = self.u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        executable = ""
        handle = self.k.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
        if handle:
            try:
                image = ctypes.create_unicode_buffer(32768)
                length = wt.DWORD(len(image))
                if self.k.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(length)):
                    executable = image.value
            finally:
                self.k.CloseHandle(handle)
        return {
            "hwnd": hwnd or 0,
            "pid": pid.value,
            "thread_id": thread,
            "title": title.value,
            "executable": executable,
            "is_antigravity": Path(executable).name.casefold() == "antigravity.exe",
        }

    def foreground(self) -> dict:
        return self.describe(self.u.GetForegroundWindow())

    def main_windows(self) -> list[dict]:
        windows = []

        @self.callback_type
        def visit(hwnd, _):
            if self.u.IsWindowVisible(hwnd) and not self.u.GetWindow(hwnd, 4):  # GW_OWNER
                info = self.describe(hwnd)
                if info["is_antigravity"] and info["title"]:
                    rect = wt.RECT()
                    self.u.GetWindowRect(hwnd, ctypes.byref(rect))
                    info["area"] = (rect.right - rect.left) * (rect.bottom - rect.top)
                    windows.append(info)
            return True

        self.u.EnumWindows(visit, 0)
        return sorted(windows, key=lambda info: info["area"], reverse=True)

    def focus(self, uri: str | None = None) -> bool:
        conv_id, conv_title = self._parse_focus_uri_fn(uri) if self._parse_focus_uri_fn else ("", "")
        cdp = (
            self._activate_cdp_fn(conv_id, conv_title)
            if (self._activate_cdp_fn and (uri or conv_id or conv_title))
            else {}
        )
        candidates = self.main_windows()
        if not candidates:
            return bool(cdp.get("ok"))
        target = candidates[0]
        match_title = str(cdp.get("title") or conv_title or "").strip()
        if match_title:
            title_cf = match_title.casefold()
            for win in candidates:
                win_title = str(win.get("title", "")).casefold()
                if win_title.startswith(title_cf) or title_cf in win_title:
                    target = win
                    break
        fg_first = self.foreground()
        need_switch = not fg_first.get("is_antigravity") or (
            bool(match_title) and fg_first.get("hwnd") not in (None, target.get("hwnd"))
        )
        if not need_switch and not conv_id and not conv_title:
            return True
        if need_switch:
            current = self.k.GetCurrentThreadId()
            front = self.foreground()["thread_id"]
            attached = []
            # Release only a synthetic Alt press; never release the user's held key.
            alt_pressed = not (self.u.GetAsyncKeyState(0x12) & 0x8000)
            try:
                if alt_pressed:
                    self.u.keybd_event(0x12, 0, 0, 0)
                    self.u.keybd_event(0x12, 0, 2, 0)
                for thread in dict.fromkeys((front, target["thread_id"])):
                    if thread and thread != current and self.u.AttachThreadInput(current, thread, True):
                        attached.append(thread)
                hwnd = target["hwnd"]
                self._restore_if_minimized(hwnd)
                self.u.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0013)
                self.u.SetWindowPos(hwnd, -2, 0, 0, 0, 0, 0x0013)
                self.u.BringWindowToTop(hwnd)
                self.u.SetForegroundWindow(hwnd)
            finally:
                for thread in reversed(attached):
                    self.u.AttachThreadInput(current, thread, False)
        focused = self.foreground()["is_antigravity"]
        if (conv_id or conv_title) and not cdp.get("ok") and self._activate_uia_fn:
            for win in ([target] + [w for w in candidates if w["hwnd"] != target["hwnd"]]):
                if self._activate_uia_fn(win["hwnd"], conv_id, conv_title):
                    if win["hwnd"] != target["hwnd"]:
                        self._restore_if_minimized(win["hwnd"])
                        self.u.BringWindowToTop(win["hwnd"])
                        self.u.SetForegroundWindow(win["hwnd"])
                    break
        return focused or bool(cdp.get("ok"))

    def restore_foreground(self, target_hwnd: int) -> bool:
        """Restore foreground to a non-Antigravity window without flashing AGY."""
        if not target_hwnd or not self.u.IsWindowVisible(target_hwnd):
            return False
        target_info = self.describe(target_hwnd)
        if not target_info.get("hwnd") or target_info.get("is_antigravity"):
            return False
        fg_now = self.foreground()
        if fg_now.get("hwnd") == target_hwnd:
            return True
        current = self.k.GetCurrentThreadId()

        def _attempt(front_tid: int, with_alt_unlock: bool = False) -> bool:
            attached = []
            alt_pressed = with_alt_unlock and not (self.u.GetAsyncKeyState(0x12) & 0x8000)
            try:
                if alt_pressed:
                    self.u.keybd_event(0x12, 0, 0, 0)
                    self.u.keybd_event(0x12, 0, 2, 0)
                for thread in dict.fromkeys((front_tid, target_info.get("thread_id"))):
                    if thread and thread != current and self.u.AttachThreadInput(current, thread, True):
                        attached.append(thread)
                if with_alt_unlock:
                    self.u.SetWindowPos(target_hwnd, -1, 0, 0, 0, 0, 0x0013)
                    self.u.SetWindowPos(target_hwnd, -2, 0, 0, 0, 0, 0x0013)
                self.u.BringWindowToTop(target_hwnd)
                self.u.SetForegroundWindow(target_hwnd)
            finally:
                for thread in reversed(attached):
                    self.u.AttachThreadInput(current, thread, False)
            return self.u.GetForegroundWindow() == target_hwnd

        if _attempt(fg_now.get("thread_id"), with_alt_unlock=False):
            return True
        fg_retry = self.foreground()
        return _attempt(fg_retry.get("thread_id"), with_alt_unlock=True)


def activate_conversation_uia(hwnd: int, conversation_id: str = "", title: str = "") -> bool:
    """Use .NET UIAutomationClient to activate the target conversation row in AGY sidebar."""
    if not hwnd or (not conversation_id and not title):
        return False
    ps_script = r"""
param([long]$Hwnd, [string]$ConvId, [string]$Title)
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$Hwnd)
if (-not $root) { exit 1 }
$cond = [System.Windows.Automation.Condition]::TrueCondition
$all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
$matched = $null
foreach ($el in $all) {
    if ($ConvId) {
        $val = $el.GetCurrentPropertyValue([System.Windows.Automation.ValuePatternIdentifiers]::ValueProperty)
        if ($val -is [string] -and $val -match ("/c/" + [regex]::Escape($ConvId))) {
            $matched = $el
            break
        }
    }
    if (-not $matched -and $Title) {
        $name = [string]$el.Current.Name
        if ($name -and $name.IndexOf($Title, [System.StringComparison]::OrdinalIgnoreCase) -ge 0 -and
            $el.Current.ControlType -in @([System.Windows.Automation.ControlType]::Hyperlink, [System.Windows.Automation.ControlType]::ListItem, [System.Windows.Automation.ControlType]::TreeItem, [System.Windows.Automation.ControlType]::Button)) {
            $matched = $el
            break
        }
    }
}
if (-not $matched) { exit 2 }
$inv = $null
if ($matched.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$inv)) {
    $inv.Invoke()
    exit 0
}
$sel = $null
if ($matched.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$sel)) {
    $sel.Select()
    exit 0
}
$rect = $matched.Current.BoundingRectangle
if ($rect.Width -gt 0 -and $rect.Height -gt 0) {
    Add-Type -MemberDefinition '[DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y); [DllImport("user32.dll")] public static extern void mouse_event(int f, int dx, int dy, int d, int i);' -Name Win32Mouse -Namespace Agy -PassThru | Out-Null
    $x = [int]($rect.Left + $rect.Width / 2)
    $y = [int]($rect.Top + $rect.Height / 2)
    [Agy.Win32Mouse]::SetCursorPos($x, $y) | Out-Null
    [Agy.Win32Mouse]::mouse_event(0x02, 0, 0, 0, 0)
    [Agy.Win32Mouse]::mouse_event(0x04, 0, 0, 0, 0)
    exit 0
}
exit 3
"""
    try:
        cid_safe = conversation_id.replace("'", "''")
        title_safe = title.replace("'", "''")
        encoded = base64.b64encode(
            f"& {{{ps_script}}} -Hwnd {int(hwnd)} -ConvId '{cid_safe}' -Title '{title_safe}'".encode("utf-16-le")
        ).decode("ascii")
        res = subprocess.run(
            ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=3.5,
        )
        return res.returncode == 0
    except Exception:
        return False


class _WAVEFORMATEX(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", wt.WORD), ("nChannels", wt.WORD),
        ("nSamplesPerSec", wt.DWORD), ("nAvgBytesPerSec", wt.DWORD),
        ("nBlockAlign", wt.WORD), ("wBitsPerSample", wt.WORD), ("cbSize", wt.WORD),
    ]


class _WAVEHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_char_p), ("dwBufferLength", wt.DWORD),
        ("dwBytesRecorded", wt.DWORD), ("dwUser", ctypes.c_size_t),
        ("dwFlags", wt.DWORD), ("dwLoops", wt.DWORD),
        ("lpNext", ctypes.c_void_p), ("reserved", ctypes.c_size_t),
    ]


def play_sound_hardware(sound: str) -> None:
    """Play notification WAV directly via winmm waveOutOpen to bypass muted System Sounds."""
    wav_path = SOUND_FILES.get(sound)
    if not wav_path or sound == "silent" or not os.path.isfile(wav_path):
        return
    try:
        with wave.open(wav_path, "rb") as wf:
            ch, sw, fr, nf = wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getnframes()
            data = wf.readframes(nf)
        duration_sec = min(max(nf / float(fr or 44100), 0.3), 4.0)
        winmm = ctypes.windll.winmm
        wfx = _WAVEFORMATEX(1, ch, fr, fr * ch * sw, ch * sw, sw * 8, 0)
        handles = []
        num_devs = winmm.waveOutGetNumDevs()
        for dev_id in range(-1, num_devs):
            h = wt.HANDLE()
            res = winmm.waveOutOpen(ctypes.byref(h), wt.UINT(dev_id & 0xFFFFFFFF), ctypes.byref(wfx), 0, 0, 0)
            if res == 0 and h.value:
                winmm.waveOutSetVolume(h, wt.DWORD(0xFFFFFFFF))
                hdr = _WAVEHDR(data, len(data), 0, 0, 0, 0, None, 0)
                winmm.waveOutPrepareHeader(h, ctypes.byref(hdr), ctypes.sizeof(hdr))
                winmm.waveOutWrite(h, ctypes.byref(hdr), ctypes.sizeof(hdr))
                handles.append((h, hdr))
        if handles:
            time.sleep(duration_sec + 0.12)
            for h, hdr in handles:
                winmm.waveOutUnprepareHeader(h, ctypes.byref(hdr), ctypes.sizeof(hdr))
                winmm.waveOutClose(h)
    except Exception:
        pass


def spawn_sound(sound: str, script_path: Path | None = None) -> None:
    if not sound or sound == "silent":
        return
    interpreter = Path(sys.executable).with_name("pythonw.exe")
    if not interpreter.is_file():
        interpreter = Path(sys.executable)
    subprocess.Popen(
        [str(interpreter), str(script_path or SCRIPT), "_play_sound", "--sound", sound],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS,
        close_fds=True,
    )


def is_focused() -> bool:
    return Windows().foreground()["is_antigravity"]


def protocol_command(script_path: Path | None = None) -> str:
    direct = Path(sys.executable).with_name("pythonw.exe")
    launcher = str(direct) if direct.is_file() else shutil.which("pyw.exe")
    if not launcher:
        raise FileNotFoundError("pythonw.exe / pyw.exe was not found")
    return f'"{launcher}" "{script_path or SCRIPT}" focus "%1"'


def protocol_status(script_path: Path | None = None) -> dict:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, PROTOCOL_KEY) as key:
            winreg.QueryValueEx(key, "URL Protocol")
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, PROTOCOL_KEY + r"\shell\open\command") as key:
            command = winreg.QueryValueEx(key, "")[0]
        return {"registered": command == protocol_command(script_path), "command": command}
    except FileNotFoundError:
        return {"registered": False}


def register_protocol(script_path: Path | None = None) -> dict:
    command = protocol_command(script_path)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, PROTOCOL_KEY) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "URL:Antigravity Focus")
        winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, PROTOCOL_KEY + r"\shell\open\command") as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, command)
    return {"registered": True, "command": command}


def ensure_protocol(script_path: Path | None = None) -> None:
    if not protocol_status(script_path)["registered"]:
        register_protocol(script_path)


def app_id_status(app_id: str) -> dict:
    registry_path = "Software\\Microsoft\\Windows\\CurrentVersion\\Notifications\\Settings\\" + app_id
    enabled = None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, registry_path) as key:
            try:
                enabled = bool(winreg.QueryValueEx(key, "Enabled")[0])
            except FileNotFoundError:
                pass
    except FileNotFoundError:
        pass
    result = subprocess.run(
        [
            "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
            "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
            "@(Get-StartApps | Select-Object -ExpandProperty AppID) | ConvertTo-Json -Compress",
        ],
        capture_output=True, encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW, timeout=10,
    )
    if result.returncode:
        raise RuntimeError("Get-StartApps failed")
    apps = json.loads(result.stdout or "[]")
    return {
        "app_id": app_id,
        "registered_in_start_apps": app_id in apps,
        "enabled_override": enabled,
        "enabled": enabled is not False,
    }
