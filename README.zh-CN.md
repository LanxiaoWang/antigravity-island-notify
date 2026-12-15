# Antigravity Island Notify · 桌面灵动岛与多端协同审批中枢

[English](README.md) | [简体中文](README.zh-CN.md)

**面向 Windows 端 Antigravity IDE 的无焦点桌面灵动岛与跨端互斥协同审批中枢。**

Antigravity Island Notify 会自动捕获 Agent 回合结束、提问、异常与工具权限审批事件，并同步分发到以下终端：
- **Windows WPF 桌面灵动岛**（`scripts/agy_island.ps1`）：顶部居中悬浮胶囊/卡片，基于 `WS_EX_NOACTIVATE` + `WM_MOUSEACTIVATE` 防抢焦、多屏 DPI 自适应、队列角标（`+N`）与风险分级一键审批。
- **本地 / 局域网 / Tailscale HTTP+SSE Web 控制台**（`src/agy_notify_core/hub_server.py`）：暗黑响应式浏览器看板，通过 Server-Sent Events（`GET /api/events`）实时推送，并支持 Token 鉴权（`X-Hub-Token` / `Authorization: Bearer` / `?token=`）。
- **飞书（Lark）交互卡片机器人**（`src/agy_notify_core/channels/feishu.py`）：基于 `lark-oapi` WebSocket 长连接出站推卡与卡片内一键批准/跳过回调，无需公网 IP 或入站 Webhook 地址。
- **Pushcut Pro（Apple Watch / iOS）**（`src/agy_notify_core/channels/pushcut.py`）：高优先级 Webhook 推送，支持手表/手机一键后台允许或拒绝（使用单事件/单动作限域 HMAC 签名 `action_token`），并附带可选 SSH 反向隧道守护脚本（`scripts/agy_relay_tunnel.ps1`）。
- **Windows 原生 Winotify Toast 兜底**（`src/agy_notify_core/channels/toast.py`）：系统级通知搭配 `winmm` 提示音与 `agy-focus://` 协议切回对应会话窗口。

![Antigravity 桌面灵动岛实机渲染：紧凑胶囊、留意级审批（+1 队列）与高危拦截卡片](docs/demo-island.png)

<details>
<summary>展开查看动态切换演示（GIF）</summary>

![Antigravity 桌面灵动岛动态切换演示](docs/demo-island.gif)

</details>

---

## 1. 架构概览

```text
Antigravity Hooks (PreInvocation / PreToolUse / Stop) / CLI
  │
  ▼  scripts/agy_notify.py（Hook 与 CLI 兼容入口）
  │
  ▼  agy_hub HTTP+SSE 中枢（默认监听 127.0.0.1:51520，可切换 0.0.0.0 供局域网/Tailscale 访问）
  ├──▶ [桌面端]   scripts/agy_island.ps1 顶部无焦点 WPF 灵动岛（/event, /dismiss-event）
  ├──▶ [浏览器]   暗黑响应式 Web 控制台（GET / + SSE /api/events）
  ├──▶ [移动端]   飞书企业自建应用 Bot（lark-oapi WebSocket 长连接交互卡片）
  ├──▶ [手表端]   Pushcut Pro Webhook + /api/approvals/{id}/resolve（限域 action_token）
  ├──▶ [系统兜底] Windows 原生 Winotify Toast + winmm 提示音 + agy-focus:// 协议
  │
  └──▶ [跨端全局互斥仲裁 resolve_event]
         ├── 任一端点击批准/跳过后立即锁定事件（重复提交返回 409）
         ├── 调用后台 CDP bg_rpc 静默审批（不切窗、不抢前台焦点）
         ├── 通知桌面灵动岛关闭对应事件（/dismiss-event）
         ├── Patch 更新飞书卡片状态并撤回交互按钮
         ├── SSE 广播 `event_resolved` 至所有已连接浏览器控制台
         └── 每 1.5s 轮询 CDP 检查待审批状态（连续 2 次确认已在 IDE 内处理后自动跨端消卡）
```

---

## 2. 核心工程特性

1. **零抢焦后台审批（`WS_EX_NOACTIVATE` + Win32 前台窗口保护）**
   - 在桌面灵动岛点击 **批准** 或 **跳过** 时不会从当前编辑器、终端或浏览器抢走输入焦点（`WM_MOUSEACTIVATE -> MA_NOACTIVATE`）。
   - 后台 CDP RPC（`src/agy_notify_core/cdp_bridge.py` 中的 `findCascadeRpcContext` / `handleCascadeUserInteraction`）不调用 `Page.bringToFront` 即可完成审批，且通过 `restore_foreground()`（`src/agy_notify_core/win_focus.py`）在 Antigravity 试图切前台时还原原调用窗口。
   - 仅当你主动点击 **切回 AGY**（`agy-focus://focus/<conversation_id>`）时才会激活 Antigravity 窗口。

2. **风险分级远程治理、限域签名凭证与自动脱敏**
   - 桌面端支持三种直批模式：`all`（按风险分色：高危绯红 `#DC2626`、留意琥珀 `#D97706`、低危蓝色 `#2F7CF6`）、`safe`（仅低危允许直批）与 `off`（仅展示与跳回 IDE）。
   - 远程通道（`feishu_allow_high_risk_remote`、`pushcut_allow_high_risk_remote`）支持服务端硬拦截高危远程审批（返回 `403 high_risk_remote_disabled`），关闭时高危操作必须回到本地桌面复核。
   - Pushcut 审批动作链接采用绑定单一 `event_id` 与 `action` 的 HMAC-SHA256 `action_token`（仅可用于 `/api/approvals/{id}/resolve`），绝不暴露总控制台 `hub_token`；未鉴权的 `/health` 探活仅返回最简 `{"status": "ok"}`。
   - 外发命令预览会自动将 `Bearer`、`Authorization:`、`token=`、`password=`、`secret=`、`api_key=` 替换为 `***` 并截断至 `<=1200` 字符。
   - 各渠道密钥独立保存在 `config.json` 与 Git 仓库之外（`~/.gemini/antigravity/scratch/agy_feishu_secrets.json`、`~/.gemini/antigravity/scratch/agy_pushcut_secrets.json`，支持通过 `AGY_FEISHU_SECRETS_PATH` / `AGY_PUSHCUT_SECRETS_PATH` 环境变量覆盖）。

3. **智能回合耗时过滤与去重**
   - 通过 `PreInvocation` Hook 记录回合启动时间戳（`active_session.json`），开启 `smart_stop_enabled` 后可过滤短回合（`min_duration_sec` 默认 `45s`）或在 Antigravity 已处前台时抑制打扰通知。

---

## 3. 目录结构

```text
antigravity-island-notify/
├── README.md                          # 英文主文档
├── README.zh-CN.md                    # 简体中文文档
├── SKILL.md                           # Agent Skill 说明文档
├── LICENSE                            # MIT 开源协议
├── pyproject.toml                     # Python 包配置与可选依赖
├── config.example.json                # 安全配置模板（真实 config.json 已加入 .gitignore）
├── examples/
│   └── hooks.example.json             # Antigravity hooks.json 示例模板
├── scripts/
│   ├── agy_notify.py                  # Hook / CLI 入口与外观层
│   ├── agy_island.ps1                 # Windows WPF 无焦点悬浮灵动岛
│   ├── agy_relay_tunnel.ps1           # 可选：反向 SSH 隧道计划任务管理脚本
│   ├── agy_relay_tunnel_hidden.vbs    # 静默无窗口启动脚本
│   └── test_agy_notify.py             # 核心 CLI、CDP、Toast、Focus 与 PS AST 测试
├── src/agy_notify_core/
│   ├── config_state.py                # 路径解析、默认配置与原子状态锁
│   ├── win_focus.py                   # agy-focus:// 协议、Win32 防抢焦还原、winmm 音频
│   ├── cdp_bridge.py                  # Antigravity DevTools / React Fiber bg_rpc 桥接
│   ├── hub_server.py                  # AgyHubEngine 互斥仲裁器 + HTTP/SSE + Web 控制台
│   └── channels/
│       ├── island.py                  # WPF 灵动岛进程守护与 HTTP 控制桥
│       ├── toast.py                   # Winotify Toast 兜底渠道
│       ├── feishu.py                  # 飞书交互卡片构造 + lark-oapi WebSocket 回调
│       └── pushcut.py                 # Pushcut Pro Webhook 载荷构造与限域 HMAC 发送
└── tests/
    ├── fixtures/test_node_dom.js      # 内层审批卡片 DOM 定位 Node 验证夹具
    └── test_hub_and_feishu.py         # Hub 互斥、SSE、飞书卡片与 Pushcut 集成测试
```

---

## 4. 快速安装与接入（Windows 10 / 11）

### 环境要求
- **Windows 10 / 11**（内置 Windows PowerShell 5.1+ 或 PowerShell 7 及 .NET WPF 组件）
- **Python 3.10+**（`py -3`）
- **Node.js**（可选，仅运行 DOM 夹具测试时需要；未安装时测试会自动跳过）
- 可选 Python 依赖：
  - `pip install winotify`（用于 Windows Toast 兜底通知）
  - `pip install lark-oapi`（用于飞书 Bot WebSocket 长连接）
  - 或安装全部可选依赖：`pip install -e ".[feishu,toast,dev]"`

### 初始化步骤

1. 复制默认配置模板（可选）、注册 `agy-focus://` 协议（仅写当前用户 `HKCU`，无需管理员权限）并检查环境状态：

```powershell
Copy-Item config.example.json config.json
py -3 scripts\agy_notify.py register-protocol
py -3 scripts\agy_notify.py status
```

2. 接入 Antigravity Hooks：参考 [`examples/hooks.example.json`](examples/hooks.example.json)，将 `PreInvocation`、`PreToolUse`、`Stop` Hook 写入你的 Antigravity `hooks.json`，并把 `<SKILL_DIR>` 替换为本仓库本地路径（例如 `C:/tools/antigravity-island-notify`）。

3. 启动 Hub、发送测试通知，或直接预览桌面 WPF 灵动岛卡片：

```powershell
py -3 scripts\agy_notify.py hub-start
py -3 scripts\agy_notify.py send --title "Build Complete" --message "All unit tests passed" --level success

# 可选：直接预览 WPF 灵动岛卡片效果
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\agy_island.ps1 -TestCard
```

---

## 5. 跨设备互联方案与远程通道（可选）

| 设备 | 推荐通道 | 说明 |
|---|---|---|
| Windows 本机（Antigravity 宿主） | WPF 灵动岛 + `winmm` 提示音 | `WS_EX_NOACTIVATE` + `WM_MOUSEACTIVATE` 不抢前台焦点；仅点击「切回 AGY」才激活 IDE |
| 第二台电脑 / 平板（macOS / 浏览器） | **Tailscale** 或局域网 `http://<IP>:51520/?token=...` | 无需公网暴露；如有代理规则，保持 `*.tailscale.com` 走代理、`100.64.0.0/10` 直连即可稳定互通 |
| 手机（iOS / Android） | **飞书企业自建应用 Bot（WebSocket 长连接）** | 出站长连接免公网 IP / 内网穿透；支持高危/留意/低危分级颜色交互卡片 |
| Apple Watch / iOS | **Pushcut Pro Webhook + 反向隧道** | 表盘推送搭配一键后台允许/拒绝，通过单事件限域 `action_token` 鉴权并受高危策略约束 |

### 启用局域网 / Tailscale Web 控制台

```powershell
# 1. 允许 Hub 监听所有网卡（默认仅绑定 127.0.0.1）
py -3 scripts\agy_notify.py config --hub-bind 0.0.0.0 --hub-port 51520

# 2. 启动并查看带 token 的局域网/Tailscale 访问地址
py -3 scripts\agy_notify.py hub-start
py -3 scripts\agy_notify.py hub-status
```

### 飞书自建应用配置指南

1. 登录 [飞书开放平台](https://open.feishu.cn/app) -> **创建企业自建应用** -> 开启 **机器人** 能力。
2. 在 **权限管理** 中开通：
   - `im:message`
   - `im:message:send_as_bot`
   - `im:message:update`（用于跨端消卡时自动撤回卡片按钮并更新处理结果）
3. 在 **事件与回调**：
   - 订阅方式选择 **使用长连接接收事件（WebSocket）**（无需公网回调地址）。
   - 添加回调事件：`card.action.trigger`（卡片回传交互）。
4. **发布应用版本** 使权限生效，在飞书客户端向机器人发送一条任意消息建立会话，并获取你的 `open_id` 或群 `chat_id`。
5. 执行以下命令写入独立本地密钥文件（默认存放于 `~/.gemini/antigravity/scratch/agy_feishu_secrets.json`，支持通过 `AGY_FEISHU_SECRETS_PATH` 覆盖）：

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

安全策略提示：可执行 `config --feishu-allow-high-risk false` 禁用高危操作在飞书侧的「批准」按钮，要求高危命令回到本地桌面复核。

### Pushcut Pro 与可选 SSH 反向隧道（Apple Watch / iOS）

1. 配置 Pushcut Webhook 与公网 HTTPS 反代地址（密钥独立保存于 `~/.gemini/antigravity/scratch/agy_pushcut_secrets.json`，可用 `AGY_PUSHCUT_SECRETS_PATH` 覆盖）：

```powershell
py -3 scripts\agy_notify.py pushcut configure `
  --webhook-url "https://api.pushcut.io/YOUR_PUSHCUT_KEY/notifications/AGY" `
  --public-url "https://relay.example.com" `
  --enable

py -3 scripts\agy_notify.py pushcut test
```

2. 若通过自有 VPS（Caddy/Nginx）终止 HTTPS 并反向代理到本机 Hub 端口，建议反代仅暴露 `/api/approvals/*` 与 `/health` 路径，再使用 `scripts\agy_relay_tunnel.ps1` 注册后台 SSH 反向隧道：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\agy_relay_tunnel.ps1 `
  -TestOnce `
  -RemoteHost "203.0.113.10" `
  -RemoteUser "ubuntu" `
  -PublicUrl "https://relay.example.com" `
  -KeyPath "$env:USERPROFILE\.ssh\relay_ed25519"

# 验证通过后安装开机自启计划任务
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\agy_relay_tunnel.ps1 `
  -InstallTask `
  -RemoteHost "203.0.113.10" `
  -RemoteUser "ubuntu" `
  -PublicUrl "https://relay.example.com" `
  -KeyPath "$env:USERPROFILE\.ssh\relay_ed25519"
```

---

## 6. 常用 CLI 命令速查

```powershell
$CLI = "scripts\agy_notify.py"

# Hub 服务控制
py -3 $CLI hub-start
py -3 $CLI hub-status
py -3 $CLI hub-stop

# 配置开关
py -3 $CLI config --ui-mode island            # island | toast
py -3 $CLI config --direct-submit all         # all | safe | off
py -3 $CLI config --hub-enabled true
py -3 $CLI config --feishu-enabled true
py -3 $CLI config --feishu-allow-high-risk true
py -3 $CLI config --pushcut-enabled true
py -3 $CLI config --pushcut-allow-high-risk true
py -3 $CLI config --smart-stop true --min-duration 45
py -3 $CLI config --mute false

# 灵动岛与协议状态
py -3 $CLI status
py -3 $CLI island-status
py -3 $CLI island-dismiss
py -3 $CLI register-protocol
```

---

## 7. 运行自动化测试

所有单元测试、HTTP/SSE、PowerShell AST 与 Node.js DOM 夹具测试均与用户本地配置完全隔离：

```powershell
py -3 -m pytest scripts/test_agy_notify.py tests/test_hub_and_feishu.py -v --tb=short
```

---

## 8. 开源协议

[MIT License](LICENSE)
