---
name: antigravity-island-notify
description: Cross-device notification and mutually-exclusive approval hub for Antigravity on Windows, featuring a non-focus-stealing WPF Dynamic Island, local/LAN/Tailscale HTTP+SSE Web Console, Feishu (Lark) WebSocket interactive cards, Pushcut Pro (Apple Watch / iOS), and Windows Winotify fallback.
---

Replace `<SKILL_DIR>` with the local directory path of this repository (for example, `C:\tools\antigravity-island-notify` or your `~/.gemini/config/skills/antigravity-island-notify` skill folder). Run commands via:

```powershell
py -3 "<SKILL_DIR>\scripts\agy_notify.py" <subcommand>
```

- **Multi-Device Arbitration Hub (`agy_hub`)**:
  - `hub-start` / `hub-stop` / `hub-status`: Manage the background HTTP+SSE notification and approval hub (default `127.0.0.1:51520`). Configure `config --hub-bind 0.0.0.0` to expose the responsive dark-mode Web Console over LAN or Tailscale with `X-Hub-Token` / `?token=` authentication and live SSE updates.
  - `resolve-event --event-id <id> --action submit|skip --source <src>`: Global mutually-exclusive approval entry point shared across the Dynamic Island, Web Console, Feishu cards, and Pushcut. Once any device resolves an event, the hub locks it, executes background CDP `bg_rpc` silent approval without stealing window focus, dismisses the Island (`/dismiss-event`), patches the Feishu card, and broadcasts `event_resolved` over SSE. A 1.5s CDP poller also auto-dismisses cards after 2 consecutive confirmations that the prompt was already resolved inside Antigravity.
- **Windows WPF Dynamic Island (`scripts/agy_island.ps1`)**:
  - Default `ui_mode: island`: top-center floating overlay with `WS_EX_NOACTIVATE` + `WM_MOUSEACTIVATE` non-focus-stealing architecture, dual notification/approval layouts, `+N` event queue, per-monitor DPI awareness, and persisted drag position. Fall back to native toast notifications with `config --ui-mode toast`.
  - **Direct-submit policy (`island_direct_submit`)**: `all` (default; color-coded `high` `#DC2626`, `warn` `#D97706`, `low` `#2F7CF6` one-click approval) | `safe` (only `low` risk allows direct submit) | `off` (display & jump-to-Antigravity only).
- **Feishu (Lark) Bot WebSocket Channel**:
  - Uses `lark-oapi` WebSocket long connection and interactive cards—no public callback URL or inbound port forwarding required.
  - `feishu-setup --app-id <id> --app-secret <secret> --receive-id <open_id|chat_id> [--receive-id-type open_id] [--enable true]`: Stores credentials in `~/.gemini/antigravity/scratch/agy_feishu_secrets.json` (or `AGY_FEISHU_SECRETS_PATH`), outside `config.json` and Git. Run `feishu-test` to send a test card.
  - Redacts `Bearer`, `Authorization:`, `token=`, `password=`, `secret=`, `api_key=` tokens and truncates command previews to `<=1200` chars. Use `config --feishu-allow-high-risk false` to disable remote high-risk approval buttons.
- **Pushcut Pro (Apple Watch / iOS) & Reverse Relay Tunnel**:
  - `pushcut configure --webhook-url <url> --public-url <https://...> --enable`: Stores webhook credentials in `~/.gemini/antigravity/scratch/agy_pushcut_secrets.json` (or `AGY_PUSHCUT_SECRETS_PATH`).
  - `scripts/agy_relay_tunnel.ps1`: Optional autossh-style Windows Scheduled Task wrapper (`-RemoteHost`, `-PublicUrl`) for forwarding the local hub port behind a reverse proxy (prefer exposing only `/api/approvals/*` and `/health` in your proxy config).
- **Notifications & Configuration**:
  - `send --message "All tests passed" --level success` (levels: `info` / `success` / `question` / `warn` / `urgent` / `error`; supports `--title`, `winmm` audio, and `agy-focus://focus/<cid>` click-to-focus).
  - `config` flags: `--mute`, `--smart-stop`, `--min-duration`, `--always-notify-question`, `--always-notify-approval`, `--ui-mode island|toast`, `--direct-submit all|safe|off`, `--hub-enabled`, `--hub-bind`, `--hub-port`, `--feishu-enabled`, `--feishu-allow-high-risk`, `--pushcut-enabled`, `--pushcut-allow-high-risk`, `--public-url`.
  - `status`, `island-status`, `island-dismiss`, `resolve-approval`, `check-approval`, `register-protocol`.
