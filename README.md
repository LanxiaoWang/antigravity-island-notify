# Antigravity Island Notify

[English](README.md) | [简体中文](README.zh-CN.md)

**A non-focus-stealing Windows Dynamic Island overlay and mutually-exclusive cross-device approval hub for Antigravity IDE.**

Antigravity Island Notify captures agent turn-end events, questions, errors, and tool-approval prompts, routing them simultaneously to:
- **Windows WPF Dynamic Island** (`scripts/agy_island.ps1`): A top-center floating pill/card with `WS_EX_NOACTIVATE` + `WM_MOUSEACTIVATE` focus protection, DPI-aware multi-monitor positioning, event queueing (`+N`), and risk-graded one-click approvals.
- **Local / LAN / Tailscale HTTP+SSE Web Console** (`src/agy_notify_core/hub_server.py`): A responsive dark-mode browser dashboard with real-time Server-Sent Events (`GET /api/events`) and token authentication (`X-Hub-Token` / `Authorization: Bearer` / `?token=`).
- **Feishu (Lark) Interactive Bot Cards** (`src/agy_notify_core/channels/feishu.py`): Outbound `lark-oapi` WebSocket long-connection delivery and in-card approve/skip callbacks—no public IP or inbound webhook URL required.
- **Pushcut Pro (Apple Watch / iOS)** (`src/agy_notify_core/channels/pushcut.py`): Time-sensitive webhook notifications with one-tap background approve/skip actions signed with per-event/per-action HMAC tokens (`action_token`) and an optional SSH reverse relay tunnel (`scripts/agy_relay_tunnel.ps1`).
- **Windows Winotify Toast Fallback** (`src/agy_notify_core/channels/toast.py`): Native toast notifications with `winmm` audio cues and `agy-focus://` deep-link window restoration.

![Antigravity Dynamic Island — Compact Pill, Warn Approval (+1 Queue), and High-Risk Guard](docs/demo-island.png)

<details>
<summary>Animated state transition preview (GIF)</summary>

![Antigravity Dynamic Island Animated Demo](docs/demo-island.gif)

</details>

---

## 1. Architecture

```text
Antigravity Hooks (PreInvocation / PreToolUse / Stop) / CLI
  │
  ▼  scripts/agy_notify.py (hook & CLI facade)
  │
  ▼  agy_hub HTTP+SSE Engine (default 127.0.0.1:51520; optional 0.0.0.0 for LAN/Tailscale)
  ├──▶ [Desktop Overlay]  scripts/agy_island.ps1 (WPF Dynamic Island: /event, /dismiss-event)
  ├──▶ [Browser / Tablet] Responsive Dark Web Console (GET / + SSE /api/events)
  ├──▶ [Mobile (Feishu)]  lark-oapi WebSocket Bot + Interactive Cards
  ├──▶ [Watch / iOS]      Pushcut Pro Webhook + /api/approvals/{id}/resolve (scoped action_token)
  ├──▶ [Toast Fallback]   Windows Winotify + winmm audio + agy-focus:// protocol
  │
  └──▶ [Global Mutual-Exclusion Arbitration (resolve_event)]
         ├── Locks the event across all connected surfaces (409 on duplicate resolution)
         ├── Executes background CDP bg_rpc approval without stealing window focus
         ├── Dismisses the desktop Dynamic Island card (/dismiss-event)
         ├── Patches the Feishu card header/body & strips action buttons
         ├── Broadcasts `event_resolved` over SSE to all connected Web Consoles
         └── 1.5s CDP poller auto-dismisses after 2 consecutive in-IDE confirmations
```

---

## 2. Key Engineering Highlights

1. **Zero Focus Stealing (`WS_EX_NOACTIVATE` + Win32 Foreground Guard)**
   - Clicking **Approve** or **Skip** on the Dynamic Island never pulls focus away from your active editor, terminal, or browser (`WM_MOUSEACTIVATE -> MA_NOACTIVATE`).
   - Background CDP RPC (`findCascadeRpcContext` / `handleCascadeUserInteraction` in `src/agy_notify_core/cdp_bridge.py`) resolves pending permission cards without calling `Page.bringToFront`, and `restore_foreground()` (`src/agy_notify_core/win_focus.py`) restores the caller window if Antigravity attempts to claim focus.
   - Only explicitly clicking **Switch to AGY** (`agy-focus://focus/<conversation_id>`) activates the Antigravity window.

2. **Risk-Graded Remote Governance, Scoped Tokens & Secret Redaction**
   - Supports three desktop direct-submit modes: `all` (risk-colored buttons: crimson `#DC2626` high, amber `#D97706` warn, blue `#2F7CF6` low), `safe` (low-risk direct submit only), and `off` (display & jump-to-IDE only).
   - Remote surfaces (`feishu_allow_high_risk_remote`, `pushcut_allow_high_risk_remote`) enforce server-side high-risk blocking (`403 high_risk_remote_disabled`) so destructive operations require local desktop confirmation when disabled.
   - Pushcut action URLs use HMAC-SHA256 `action_token`s scoped to a single `event_id` and `action` (valid only on `/api/approvals/{id}/resolve`), never exposing the full `hub_token`; unauthenticated `/health` probes return only `{"status": "ok"}`.
   - Outbound command previews automatically redact `Bearer`, `Authorization:`, `token=`, `password=`, `secret=`, and `api_key=` patterns and truncate safely (`<=1200` chars).
   - Integration secrets live in dedicated local files outside `config.json` and Git (`~/.gemini/antigravity/scratch/agy_feishu_secrets.json`, `~/.gemini/antigravity/scratch/agy_pushcut_secrets.json`, overridable via `AGY_FEISHU_SECRETS_PATH` / `AGY_PUSHCUT_SECRETS_PATH`).

3. **Smart Turn-Duration Filtering & Deduplication**
   - Tracks turn start timestamps via `PreInvocation` hook heartbeats (`active_session.json`) and avoids noisy notifications when turns finish quickly (`min_duration_sec`, default `45s` when `smart_stop_enabled` is enabled) or when Antigravity is already focused.

---

## 3. Repository Layout

```text
antigravity-island-notify/
├── README.md                          # English documentation
├── README.zh-CN.md                    # Simplified Chinese documentation
├── SKILL.md                           # Agent Skill definition
├── LICENSE                            # MIT License
├── pyproject.toml                     # Packaging metadata & optional dependencies
├── config.example.json                # Safe configuration template (config.json is gitignored)
├── examples/
│   └── hooks.example.json             # Antigravity hooks.json example template
├── scripts/
│   ├── agy_notify.py                  # Hook & CLI entry point
│   ├── agy_island.ps1                 # Windows WPF non-focus-stealing Dynamic Island
│   ├── agy_relay_tunnel.ps1           # Optional reverse SSH tunnel task manager
│   ├── agy_relay_tunnel_hidden.vbs    # Windowless WScript launcher for relay tunnel
│   └── test_agy_notify.py             # Core CLI, CDP, Toast, Focus & PS AST tests
├── src/agy_notify_core/
│   ├── config_state.py                # Paths, defaults, atomic file state & locking
│   ├── win_focus.py                   # agy-focus:// protocol, Win32 focus, winmm audio
│   ├── cdp_bridge.py                  # Antigravity DevTools / React Fiber bg_rpc bridge
│   ├── hub_server.py                  # AgyHubEngine mutex + HTTP/SSE + Web Console
│   └── channels/
│       ├── island.py                  # WPF Island process supervisor & HTTP client
│       ├── toast.py                   # Winotify Toast fallback channel
│       ├── feishu.py                  # Feishu interactive cards & lark-oapi WebSocket
│       └── pushcut.py                 # Pushcut Pro webhook payload & scoped HMAC sender
└── tests/
    ├── fixtures/test_node_dom.js      # Node.js DOM innermost approval-card test fixture
    └── test_hub_and_feishu.py         # Hub mutex, SSE, Feishu & Pushcut integration tests
```

---

## 4. Quick Start (Windows 10 / 11)

### Prerequisites
- **Windows 10 / 11** with Windows PowerShell 5.1+ (or PowerShell 7) and .NET WPF assemblies
- **Python 3.10+** (`py -3`)
- **Node.js** (optional; only required to run the DOM test fixtures—tests auto-skip if absent)
- Optional Python packages:
  - `pip install winotify` (for native Windows toast fallback)
  - `pip install lark-oapi` (for Feishu WebSocket bot integration)
  - Or install all optional extras: `pip install -e ".[feishu,toast,dev]"`

### Setup Steps

1. Copy the config template (optional), register the `agy-focus://` URI handler (per-user `HKCU`, no admin required), and check status:

```powershell
Copy-Item config.example.json config.json
py -3 scripts\agy_notify.py register-protocol
py -3 scripts\agy_notify.py status
```

2. Wire Antigravity hooks: copy the definitions from [`examples/hooks.example.json`](examples/hooks.example.json) into your Antigravity `hooks.json` and replace `<SKILL_DIR>` with your local clone path (for example `C:/tools/antigravity-island-notify`).

3. Start the hub, send a test notification, or preview the WPF Dynamic Island directly:

```powershell
py -3 scripts\agy_notify.py hub-start
py -3 scripts\agy_notify.py send --title "Build Complete" --message "All unit tests passed" --level success

# Optional: preview the WPF Dynamic Island card directly
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\agy_island.ps1 -TestCard
```

---

## 5. Cross-Device Matrix & Remote Channels (Optional)

| Device | Recommended Channel | Notes |
|---|---|---|
| Windows Host (running Antigravity) | WPF Dynamic Island + `winmm` audio | `WS_EX_NOACTIVATE` + `WM_MOUSEACTIVATE` never steals focus; only clicking **Switch to AGY** activates the IDE |
| Second Laptop / Tablet (macOS / Browser) | **Tailscale** or LAN `http://<IP>:51520/?token=...` | No public exposure needed; keep `*.tailscale.com` proxied and `100.64.0.0/10` direct if using a local proxy |
| Phone (iOS / Android) | **Feishu (Lark) Custom Bot (WebSocket)** | Outbound long connection without public IP or inbound webhook; supports risk-graded interactive cards |
| Apple Watch / iOS | **Pushcut Pro Webhook + Reverse Tunnel** | Wrist notifications with one-tap background approve/skip signed by per-event `action_token` |

### LAN / Tailscale Web Console

```powershell
# 1. Bind the hub to all interfaces (defaults to 127.0.0.1)
py -3 scripts\agy_notify.py config --hub-bind 0.0.0.0 --hub-port 51520

# 2. Start the hub and print tokenized LAN/Tailscale URLs
py -3 scripts\agy_notify.py hub-start
py -3 scripts\agy_notify.py hub-status
```

### Feishu (Lark) Bot Setup

1. Open the [Feishu Open Platform](https://open.feishu.cn/app) -> **Create Custom App** -> enable the **Bot** capability.
2. Under **Permissions & Scopes**, enable:
   - `im:message`
   - `im:message:send_as_bot`
   - `im:message:update` (used to patch cards and strip buttons after cross-device resolution)
3. Under **Events & Callbacks**:
   - Choose **Receive events via persistent connection (WebSocket)** (no public callback URL needed).
   - Add callback: `card.action.trigger`.
4. **Publish** the app version, send any message to the bot in Feishu to initialize the chat, and note your `open_id` or group `chat_id`.
5. Save credentials to the isolated local secrets file (`~/.gemini/antigravity/scratch/agy_feishu_secrets.json`, overridable via `AGY_FEISHU_SECRETS_PATH`):

```powershell
py -3 scripts\agy_notify.py feishu-setup `
  --app-id cli_example_id `
  --app-secret your_app_secret `
  --receive-id ou_example_user `
  --receive-id-type open_id `
  --enable true

py -3 scripts\agy_notify.py hub-start
py -3 scripts\agy_notify.py feishu-test
```

Security note: run `config --feishu-allow-high-risk false` to disable remote high-risk approval buttons on Feishu so destructive commands must be reviewed on the desktop.

### Pushcut Pro & Optional SSH Reverse Relay Tunnel (Apple Watch / iOS)

1. Configure Pushcut webhook and your HTTPS relay URL (secrets are stored in `~/.gemini/antigravity/scratch/agy_pushcut_secrets.json`, overridable via `AGY_PUSHCUT_SECRETS_PATH`):

```powershell
py -3 scripts\agy_notify.py pushcut configure `
  --webhook-url "https://api.pushcut.io/YOUR_PUSHCUT_KEY/notifications/AGY" `
  --public-url "https://relay.example.com" `
  --enable

py -3 scripts\agy_notify.py pushcut test
```

2. If you terminate TLS on your own VPS (Caddy/Nginx) and forward to the local hub port, configure your reverse proxy to expose only `/api/approvals/*` and `/health`, then register the background SSH tunnel with `scripts\agy_relay_tunnel.ps1`:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\agy_relay_tunnel.ps1 `
  -TestOnce `
  -RemoteHost "203.0.113.10" `
  -RemoteUser "ubuntu" `
  -PublicUrl "https://relay.example.com" `
  -KeyPath "$env:USERPROFILE\.ssh\relay_ed25519"

# After -TestOnce succeeds, install the auto-start Scheduled Task
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\agy_relay_tunnel.ps1 `
  -InstallTask `
  -RemoteHost "203.0.113.10" `
  -RemoteUser "ubuntu" `
  -PublicUrl "https://relay.example.com" `
  -KeyPath "$env:USERPROFILE\.ssh\relay_ed25519"
```

---

## 6. CLI Quick Reference

```powershell
$CLI = "scripts\agy_notify.py"

# Hub lifecycle
py -3 $CLI hub-start
py -3 $CLI hub-status
py -3 $CLI hub-stop

# Configuration switches
py -3 $CLI config --ui-mode island            # island | toast
py -3 $CLI config --direct-submit all         # all | safe | off
py -3 $CLI config --hub-enabled true
py -3 $CLI config --feishu-enabled true
py -3 $CLI config --feishu-allow-high-risk true
py -3 $CLI config --pushcut-enabled true
py -3 $CLI config --pushcut-allow-high-risk true
py -3 $CLI config --smart-stop true --min-duration 45
py -3 $CLI config --mute false

# Dynamic Island & protocol status
py -3 $CLI status
py -3 $CLI island-status
py -3 $CLI island-dismiss
py -3 $CLI register-protocol
```

---

## 7. Running Tests

All unit, HTTP/SSE, PowerShell AST, and Node.js DOM fixture tests run completely isolated from user configuration:

```powershell
py -3 -m pytest scripts/test_agy_notify.py tests/test_hub_and_feishu.py -v --tb=short
```

---

## 8. License

[MIT License](LICENSE)
