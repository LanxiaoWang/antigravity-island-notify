"""Multi-device AGY Hub HTTP+SSE server, event store, mutual-exclusion arbiter, and daemon client."""
from __future__ import annotations

from collections import OrderedDict
import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import queue
import secrets
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request
import uuid

from .cdp_bridge import check_pending_approval_cdp, resolve_approval_cdp
from .channels.feishu import FeishuChannel, _format_target, _redact_text
from .channels.island import dispatch_island_event, dismiss_island_event, reload_island_config
from .channels.pushcut import PushcutChannel, make_action_token
from .channels.toast import show_toast_winotify
from .config_state import (
    FEISHU_SECRETS_PATH,
    FOCUS_URI,
    HUB_LOCK_PATH,
    HUB_STATE_PATH,
    PUSHCUT_SECRETS_PATH,
    SCRIPT,
    load_config,
    load_feishu_secrets,
    load_pushcut_secrets,
    read_json,
    write_json,
)


_CONSOLE_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
  <title>AGY Hub · 多端控制台</title>
  <style>
    :root {
      --bg: #0b0d12;
      --surface: #141821;
      --surface-2: #1b212e;
      --border: rgba(255,255,255,0.09);
      --text: #f3f6fc;
      --muted: #98a2b3;
      --blue: #2f7cf6;
      --red: #dc2626;
      --amber: #d97706;
      --green: #10b981;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 16px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
      background: radial-gradient(circle at top center, #182032 0%, var(--bg) 60%);
      color: var(--text);
      min-height: 100vh;
    }
    .wrap { max-width: 760px; margin: 0 auto; }
    header {
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
      gap: 10px; margin-bottom: 16px; padding-bottom: 12px; border-bottom: 1px solid var(--border);
    }
    .brand { font-size: 18px; font-weight: 700; letter-spacing: 0.2px; }
    .pill {
      display: inline-flex; align-items: center; gap: 6px; padding: 5px 11px;
      border-radius: 999px; font-size: 12px; background: var(--surface-2); border: 1px solid var(--border);
    }
    .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--muted); }
    .dot.live { background: var(--green); box-shadow: 0 0 8px var(--green); }
    .dot.err { background: var(--red); }
    .auth-box {
      background: var(--surface); border: 1px solid var(--border); border-radius: 14px;
      padding: 14px; margin-bottom: 16px; display: none;
    }
    .auth-row { display: flex; gap: 8px; margin-top: 8px; }
    input[type=password], input[type=text] {
      flex: 1; min-width: 0; padding: 10px 12px; border-radius: 10px;
      border: 1px solid var(--border); background: #0f131b; color: var(--text); font-size: 14px;
    }
    input:focus-visible, button:focus-visible, summary:focus-visible {
      outline: 2px solid var(--blue);
      outline-offset: 2px;
    }
    button {
      cursor: pointer; border: none; border-radius: 10px; font-weight: 600; font-size: 14px;
      padding: 10px 16px; min-height: 44px; color: #fff; background: var(--surface-2);
      transition: opacity 150ms ease-out, scale 150ms ease-out;
    }
    button:not(:disabled):active { scale: 0.96; }
    button:disabled { opacity: 0.45; cursor: not-allowed; }
    .btn-primary { background: var(--blue); }
    .btn-danger { background: var(--red); }
    .btn-ghost { background: var(--surface-2); border: 1px solid var(--border); color: var(--muted); }
    h2 { font-size: 14px; letter-spacing: 0.4px; color: var(--muted); margin: 18px 0 10px; }
    .card {
      background: var(--surface); border: 1px solid var(--border); border-left: 4px solid var(--blue);
      border-radius: 14px; padding: 14px 16px; margin-bottom: 12px; box-shadow: 0 8px 24px rgba(0,0,0,0.32);
    }
    .card.risk-high { border-left-color: var(--red); }
    .card.risk-warn { border-left-color: var(--amber); }
    .card.resolved { border-left-color: var(--green); opacity: 0.78; }
    .card-top { display: flex; justify-content: space-between; gap: 8px; align-items: flex-start; }
    .card-top > div { min-width: 0; }
    .card-title { font-size: 15px; font-weight: 700; margin: 0 0 4px; overflow-wrap: anywhere; }
    .badge {
      font-size: 11px; padding: 3px 8px; border-radius: 999px; background: var(--surface-2);
      color: var(--muted); white-space: nowrap;
    }
    .badge.high { background: rgba(220,38,38,0.2); color: #fca5a5; }
    .badge.warn { background: rgba(217,119,6,0.2); color: #fcd34d; }
    .badge.low { background: rgba(47,124,246,0.2); color: #93c5fd; }
    .meta { font-size: 13px; color: var(--muted); margin: 4px 0 8px; line-height: 1.45; overflow-wrap: anywhere; }
    pre, code {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }
    .meta code {
      overflow-wrap: anywhere;
      word-break: break-all;
      font-variant-numeric: tabular-nums;
      display: inline-block;
      max-width: 100%;
    }
    .target-more { margin-top: 6px; }
    .target-more summary {
      cursor: pointer; color: var(--blue); font-size: 12px; user-select: none;
      display: inline-flex; align-items: center; min-height: 28px;
    }
    .target-extra { margin-top: 6px; display: flex; flex-direction: column; gap: 4px; }
    pre {
      margin: 8px 0; padding: 10px 12px; border-radius: 10px; background: #0b0e14;
      border: 1px solid var(--border); overflow-x: auto; font-size: 12px; line-height: 1.45;
      white-space: pre-wrap; word-break: break-all; overflow-wrap: anywhere; color: #dbe5f5;
    }
    .actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
    .empty {
      text-align: center; color: var(--muted); padding: 26px 12px; background: var(--surface);
      border-radius: 14px; border: 1px dashed var(--border); font-size: 14px;
    }
    @media (prefers-reduced-motion: reduce) {
      button {
        transition: opacity 150ms ease-out;
      }
      button:not(:disabled):active {
        scale: 1;
      }
    }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="brand">AGY Hub · 多端审批控制台</div>
      <div class="pill">
        <span id="conn-dot" class="dot"></span>
        <span id="conn-text">连接中</span>
      </div>
    </header>

    <div id="auth-box" class="auth-box">
      <div style="font-size:13px;color:var(--muted);">请输入 Hub 访问令牌（可在电脑运行 <code>hub-status</code> 查看）</div>
      <div class="auth-row">
        <input id="token-input" type="password" placeholder="X-Hub-Token" />
        <button class="btn-primary" onclick="saveToken()">连接</button>
      </div>
    </div>

    <h2>待处理审批 (<span id="pending-count">0</span>)</h2>
    <div id="pending-list"></div>

    <h2>最近动态</h2>
    <div id="history-list"></div>
  </div>

<script>
(() => {
  const qs = new URLSearchParams(location.search);
  let token = qs.get('token') || localStorage.getItem('agy_hub_token') || '';
  if (qs.get('token')) {
    localStorage.setItem('agy_hub_token', token);
    if (history.replaceState) {
      history.replaceState(null, '', location.pathname);
    }
  }
  let eventsMap = new Map();
  let sse = null;
  let lastRenderSig = null;

  function setStatus(ok, label) {
    const dot = document.getElementById('conn-dot');
    dot.className = 'dot ' + (ok ? 'live' : 'err');
    document.getElementById('conn-text').textContent = label;
  }

  function showAuthBox(show) {
    document.getElementById('auth-box').style.display = show ? 'block' : 'none';
  }

  window.saveToken = () => {
    const v = document.getElementById('token-input').value.trim();
    if (!v) return;
    token = v;
    localStorage.setItem('agy_hub_token', token);
    showAuthBox(false);
    bootstrap();
  };

  function esc(s) {
    return String(s || '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  }

  function fmtTarget(t) {
    if (t && typeof t === 'object') {
      const p = String(t.path || t.target || '').trim();
      if (!p) return JSON.stringify(t);
      const tags = [];
      if (t.is_dir) tags.push('目录');
      const sz = String(t.size_str || '').trim();
      if (sz && !(t.exists === false && (sz === '0 B' || sz === '0B'))) tags.push(sz);
      if (t.exists === false) tags.push('不存在');
      return tags.length ? `${p} (${tags.join(', ')})` : p;
    }
    return String(t || '');
  }

  function render() {
    const items = Array.from(eventsMap.values()).sort((a, b) => (b.created_at || 0) - (a.created_at || 0));
    const pending = items.filter(e => e.type === 'approval' && e.status === 'pending');
    const history = items.filter(e => !(e.type === 'approval' && e.status === 'pending')).slice(0, 25);

    const sig = JSON.stringify({
      p: pending.map(e => [e.event_id, e.status, e.title, e.conversation_title, e.conversation_id, e.message, e.meta]),
      h: history.map(e => [e.event_id, e.status, e.resolved_action, e.resolved_by, e.level, e.type, e.created_at, e.title, e.conversation_title, e.message]),
    });
    if (sig === lastRenderSig) return;
    lastRenderSig = sig;

    document.getElementById('pending-count').textContent = String(pending.length);
    const pEl = document.getElementById('pending-list');
    if (!pending.length) {
      pEl.innerHTML = '<div class="empty">当前没有待批准的操作</div>';
    } else {
      pEl.innerHTML = pending.map(ev => {
        const meta = ev.meta || {};
        const risk = (meta.risk_level || 'low').toLowerCase();
        const allTargets = Array.isArray(meta.targets) ? meta.targets : [];
        const targets = allTargets.slice(0, 5);
        const extraTargets = allTargets.slice(5);
        const conv = ev.conversation_title || (ev.conversation_id ? ev.conversation_id.slice(0, 8) : '当前会话');
        const btnCls = risk === 'high' ? 'btn-danger' : 'btn-primary';
        const targetOverflow = extraTargets.length
          ? `<details class="target-more"><summary>等共 ${allTargets.length} 项 · 展开全部</summary><div class="target-extra">${extraTargets.map(t => `<div><code>${esc(fmtTarget(t))}</code></div>`).join('')}</div></details>`
          : '';
        return `
          <div class="card risk-${esc(risk)}" id="card-${esc(ev.event_id)}">
            <div class="card-top">
              <div>
                <div class="card-title">${esc(ev.title || '待批准操作')}</div>
                <div class="meta">会话：${esc(conv)}</div>
              </div>
              <span class="badge ${esc(risk)}">${esc(risk.toUpperCase())}</span>
            </div>
            ${meta.reason ? `<div class="meta">原因：${esc(meta.reason)}</div>` : ''}
            ${ev.message ? `<div class="meta">${esc(ev.message)}</div>` : ''}
            ${targets.length ? `<div class="meta">目标：${targets.map(t => '<code>' + esc(fmtTarget(t)) + '</code>').join(', ')}${targetOverflow}</div>` : ''}
            ${meta.command ? `<pre>${esc(meta.command)}</pre>` : ''}
            <div class="actions">
              <button class="${btnCls}" data-ev="${esc(ev.event_id)}" onclick="actBtn(this,'submit')">✓ 批准 (Submit)</button>
              <button class="btn-ghost" data-ev="${esc(ev.event_id)}" onclick="actBtn(this,'skip')">⏭ 跳过 (Skip)</button>
              <button class="btn-ghost" data-ev="${esc(ev.event_id)}" onclick="dismissBtn(this)">隐藏</button>
            </div>
          </div>`;
      }).join('');
    }

    const hEl = document.getElementById('history-list');
    if (!history.length) {
      hEl.innerHTML = '<div class="empty">暂无最近记录</div>';
    } else {
      hEl.innerHTML = history.map(ev => {
        const stateText = ev.status === 'resolved'
          ? `已处理 (${ev.resolved_action || ''}${ev.resolved_by ? ' · ' + ev.resolved_by : ''})`
          : (ev.status === 'dismissed' ? '已忽略' : (ev.level || ev.type || 'info'));
        const tStr = ev.created_at ? new Date(ev.created_at * 1000).toLocaleTimeString() : '';
        return `
          <div class="card ${ev.status === 'resolved' ? 'resolved' : ''}">
            <div class="card-top">
              <div class="card-title">${esc(ev.title)}</div>
              <span class="badge">${esc(stateText)}</span>
            </div>
            <div class="meta">${esc(ev.conversation_title || '')} · ${esc(tStr)}</div>
            ${ev.message ? `<div class="meta">${esc(ev.message)}</div>` : ''}
          </div>`;
      }).join('');
    }
  }

  window.act = async (id, action, btn) => {
    btn.disabled = true;
    try {
      const r = await fetch(`/api/approvals/${encodeURIComponent(id)}/resolve`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Hub-Token': token},
        body: JSON.stringify({action, source: 'web'})
      });
      const data = await r.json();
      if (data && data.event) {
        eventsMap.set(id, data.event);
        render();
      } else if (!r.ok) {
        alert(data.error || '操作失败');
        btn.disabled = false;
      }
    } catch (e) {
      alert('请求失败: ' + e);
      btn.disabled = false;
    }
  };

  window.actBtn = (btn, action) => window.act(btn.dataset.ev || '', action, btn);
  window.dismissBtn = (btn) => window.dismissEv(btn.dataset.ev || '', btn);
  window.dismissEv = async (id, btn) => {
    btn.disabled = true;
    try {
      const r = await fetch(`/api/approvals/${encodeURIComponent(id)}/dismiss`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Hub-Token': token},
        body: JSON.stringify({source: 'web'})
      });
      let data = null;
      try { data = await r.json(); } catch {}
      if (!r.ok || !data || !data.event) {
        alert((data && data.error) || '隐藏失败');
        btn.disabled = false;
        return;
      }
      eventsMap.set(id, data.event);
      render();
    } catch (e) {
      alert('请求失败: ' + e);
      btn.disabled = false;
    }
  };

  async function bootstrap() {
    if (!token) {
      showAuthBox(true);
      setStatus(false, '未输入令牌');
      return;
    }
    try {
      const r = await fetch('/api/approvals', {headers: {'X-Hub-Token': token}});
      if (r.status === 401) {
        showAuthBox(true);
        setStatus(false, '令牌无效');
        return;
      }
      const data = await r.json();
      eventsMap.clear();
      for (const ev of (data.events || [])) {
        eventsMap.set(ev.event_id, ev);
      }
      showAuthBox(false);
      render();
      connectSse();
    } catch (e) {
      setStatus(false, '连接失败');
      setTimeout(bootstrap, 3000);
    }
  }

  function connectSse() {
    if (sse) sse.close();
    sse = new EventSource(`/api/events?token=${encodeURIComponent(token)}`);
    sse.onopen = () => setStatus(true, '实时在线');
    sse.onerror = () => setStatus(false, '重连中...');
    const upsert = (e) => {
      try {
        const payload = JSON.parse(e.data);
        if (payload && payload.event) {
          eventsMap.set(payload.event.event_id, payload.event);
          render();
        }
      } catch {}
    };
    sse.addEventListener('snapshot', (e) => {
      try {
        const payload = JSON.parse(e.data);
        eventsMap.clear();
        for (const ev of (payload.events || [])) {
          eventsMap.set(ev.event_id, ev);
        }
        render();
      } catch {}
    });
    sse.addEventListener('event_created', upsert);
    sse.addEventListener('event_resolved', upsert);
    sse.addEventListener('event_dismissed', upsert);
  }

  bootstrap();
})();
</script>
</body>
</html>
"""


class AgyHubEngine:
    """Thread-safe hub state, cross-channel mutual-exclusion resolver, and background AGY poller."""

    def __init__(
        self,
        *,
        config_loader: Callable[[], dict] = load_config,
        secrets_loader: Callable[[], dict] = load_feishu_secrets,
        dispatch_island_fn: Callable[[str, dict], bool] = dispatch_island_event,
        dismiss_island_event_fn: Callable[[str], bool] = dismiss_island_event,
        reload_island_fn: Callable[[], bool] = reload_island_config,
        show_toast_fn: Callable[..., None] = show_toast_winotify,
        resolve_approval_fn: Callable[..., dict] = resolve_approval_cdp,
        check_pending_fn: Callable[..., dict] = check_pending_approval_cdp,
        feishu_factory: Callable[[dict, dict], FeishuChannel] | None = None,
        pushcut_secrets_loader: Callable[[], dict] = load_pushcut_secrets,
        pushcut_factory: Callable[[dict, dict, str], PushcutChannel] | None = None,
        poll_interval_sec: float = 1.5,
        poll_grace_sec: float = 2.5,
        async_dispatch: bool = True,
    ):
        self._config_loader = config_loader
        self._secrets_loader = secrets_loader
        self._pushcut_secrets_loader = pushcut_secrets_loader
        self._dispatch_island_fn = dispatch_island_fn
        self._dismiss_island_event_fn = dismiss_island_event_fn
        self._reload_island_fn = reload_island_fn
        self._show_toast_fn = show_toast_fn
        self._resolve_approval_fn = resolve_approval_fn
        self._check_pending_fn = check_pending_fn
        self._feishu_factory = feishu_factory
        self._pushcut_factory = pushcut_factory
        self._poll_interval_sec = float(poll_interval_sec)
        self._poll_grace_sec = float(poll_grace_sec)
        self._async_dispatch = bool(async_dispatch)

        self._lock = threading.RLock()
        self._events: OrderedDict[str, dict] = OrderedDict()
        self._sse_clients: list[queue.Queue] = []
        self._stop_event = threading.Event()
        self._poll_thread: threading.Thread | None = None
        self._feishu: FeishuChannel | None = None
        self._pushcut: PushcutChannel | None = None
        self._config: dict = {}
        self._secrets: dict = {}
        self._pushcut_secrets: dict = {}
        self._hub_token: str = ""
        self.pid = os.getpid()
        self.started_at = time.time()
        self.reload_config(start_ws_if_enabled=False)

    def _build_feishu(self, cfg: dict, sec: dict) -> FeishuChannel:
        if self._feishu_factory is not None:
            return self._feishu_factory(cfg, sec)
        return FeishuChannel(
            app_id=str(sec.get("app_id") or ""),
            app_secret=str(sec.get("app_secret") or ""),
            receive_id=str(sec.get("receive_id") or ""),
            receive_id_type=str(sec.get("receive_id_type") or "open_id"),
            domain=str(sec.get("domain") or "https://open.feishu.cn"),
            allow_high_risk_remote=bool(cfg.get("feishu_allow_high_risk_remote", True)),
        )

    def _build_pushcut(self, cfg: dict, sec: dict, hub_token: str = "") -> PushcutChannel:
        if self._pushcut_factory is not None:
            return self._pushcut_factory(cfg, sec, hub_token)
        return PushcutChannel(
            webhook_url=str(sec.get("webhook_url") or ""),
            public_base_url=str(cfg.get("public_base_url") or sec.get("public_base_url") or ""),
            hub_token=str(hub_token or ""),
            allow_high_risk_remote=bool(cfg.get("pushcut_allow_high_risk_remote", True)),
            sound=str(sec.get("sound") or "system"),
        )

    def set_hub_token(self, token: str) -> None:
        with self._lock:
            self._hub_token = str(token or "")
            self._pushcut = self._build_pushcut(self._config, self._pushcut_secrets, self._hub_token)

    def start_background(self) -> None:
        self._stop_event.clear()
        with self._lock:
            if self._poll_thread is None or not self._poll_thread.is_alive():
                self._poll_thread = threading.Thread(
                    target=self._poll_loop, daemon=True, name="agy-hub-poller"
                )
                self._poll_thread.start()
            if self._config.get("feishu_enabled") and self._feishu and self._feishu.is_configured():
                self._feishu.start_ws(
                    lambda eid, act, src, mid="": self.resolve_event(
                        eid, act, source=src, feishu_message_id=mid
                    ),
                    lookup_event_fn=self.get_event,
                )

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            feishu = self._feishu
            clients = list(self._sse_clients)
        if feishu is not None:
            feishu.stop_ws()
        for q in clients:
            try:
                q.put_nowait(None)
            except Exception:
                pass

    def reload_config(self, start_ws_if_enabled: bool = True) -> dict:
        cfg = self._config_loader()
        sec = self._secrets_loader()
        pc_sec = self._pushcut_secrets_loader()
        new_feishu = self._build_feishu(cfg, sec)
        with self._lock:
            old_feishu = self._feishu
            hub_tok = self._hub_token
            new_pushcut = self._build_pushcut(cfg, pc_sec, hub_tok)
            self._config = cfg
            self._secrets = sec
            self._pushcut_secrets = pc_sec
            self._feishu = new_feishu
            self._pushcut = new_pushcut
        if old_feishu is not None:
            old_feishu.stop_ws()
        if start_ws_if_enabled and cfg.get("feishu_enabled") and new_feishu.is_configured():
            new_feishu.start_ws(
                lambda eid, act, src, mid="": self.resolve_event(
                    eid, act, source=src, feishu_message_id=mid
                ),
                lookup_event_fn=self.get_event,
            )
        try:
            self._reload_island_fn()
        except Exception:
            pass
        return self.status()

    def status(self) -> dict:
        with self._lock:
            feishu_st = (
                self._feishu.ws_status()
                if self._feishu is not None
                else {"configured": False, "ws_connected": False}
            )
            pushcut_st = (
                self._pushcut.status()
                if self._pushcut is not None
                else {"configured": False, "webhook_url": "", "public_base_url": ""}
            )
            pending_count = sum(
                1 for ev in self._events.values()
                if ev.get("type") == "approval" and ev.get("status") == "pending"
            )
            return {
                "pid": self.pid,
                "started_at": self.started_at,
                "total_events": len(self._events),
                "pending_count": pending_count,
                "feishu_enabled": bool(self._config.get("feishu_enabled")),
                "feishu": feishu_st,
                "pushcut_enabled": bool(self._config.get("pushcut_enabled")),
                "pushcut": pushcut_st,
            }

    def list_events(self) -> list[dict]:
        with self._lock:
            return [dict(ev) for ev in self._events.values()]

    def get_event(self, event_id: str) -> dict | None:
        with self._lock:
            ev = self._events.get(event_id)
            return dict(ev) if ev is not None else None

    def subscribe_sse(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=64)
        with self._lock:
            self._sse_clients.append(q)
        return q

    def unsubscribe_sse(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._sse_clients:
                self._sse_clients.remove(q)

    def _broadcast_sse(self, event_name: str, data: dict) -> None:
        payload = {"name": event_name, "data": data}
        with self._lock:
            clients = list(self._sse_clients)
        dead: list[queue.Queue] = []
        for q in clients:
            try:
                q.put_nowait(payload)
            except queue.Full:
                dead.append(q)
        if dead:
            with self._lock:
                for q in dead:
                    if q in self._sse_clients:
                        self._sse_clients.remove(q)

    def _prune_events_locked(self) -> None:
        while len(self._events) > 200:
            victim = next(
                (eid for eid, ev in self._events.items() if ev.get("status") != "pending"),
                None,
            )
            if victim is not None:
                self._events.pop(victim, None)
            else:
                self._events.popitem(last=False)

    def _build_resolved_info(self, ev: dict) -> dict:
        return {
            "action": ev.get("resolved_action") or "resolved",
            "source": ev.get("resolved_by") or "unknown",
            "at": ev.get("resolved_at"),
            "detail": ev.get("resolve_detail") or "",
        }

    def ingest_event(self, payload: dict) -> dict:
        now = time.time()
        ev_type = str(payload.get("type") or payload.get("level") or "info")
        cid = str(payload.get("conversation_id") or "")
        message = str(payload.get("message") or "")
        title = str(payload.get("title") or "Antigravity")
        level = str(payload.get("level") or ("question" if ev_type == "approval" else "info"))
        meta = dict(payload.get("meta") or {}) if isinstance(payload.get("meta"), dict) else {}

        with self._lock:
            if ev_type == "approval":
                for existing in reversed(list(self._events.values())):
                    if (
                        existing.get("type") == "approval"
                        and existing.get("status") == "pending"
                        and existing.get("conversation_id") == cid
                        and existing.get("message") == message
                        and 0 <= now - float(existing.get("created_at") or 0) <= 3.0
                    ):
                        return {
                            "ok": True,
                            "event_id": existing["event_id"],
                            "deduped": True,
                            "event": dict(existing),
                        }

            event_id = str(payload.get("event_id") or "").strip() or uuid.uuid4().hex[:16]
            while event_id in self._events:
                event_id = uuid.uuid4().hex[:16]

            ev = {
                "event_id": event_id,
                "type": ev_type,
                "title": title,
                "message": message,
                "level": level,
                "conversation_id": cid,
                "conversation_title": str(payload.get("conversation_title") or ""),
                "uri": str(payload.get("uri") or FOCUS_URI),
                "meta": meta,
                "sound": payload.get("sound"),
                "duration": payload.get("duration"),
                "created_at": float(payload.get("created_at") or now),
                "status": "pending" if ev_type == "approval" else "delivered",
                "resolved_by": None,
                "resolved_action": None,
                "resolved_at": None,
                "resolve_detail": "",
                "resolve_in_progress": False,
                "feishu_message_id": "",
                "_agy_miss_count": 0,
            }
            self._events[event_id] = ev
            self._prune_events_locked()
            cfg = dict(self._config)
            feishu = self._feishu
            pushcut = self._pushcut
            ev_snapshot = dict(ev)

        self._broadcast_sse("event_created", {"event": self._public_event(ev_snapshot)})

        def _deliver_local():
            try:
                if cfg.get("ui_mode", "island") == "island":
                    ok = self._dispatch_island_fn(ev_type, ev_snapshot)
                    if ok:
                        return
                self._show_toast_fn(
                    ev_snapshot["title"],
                    ev_snapshot["message"],
                    ev_snapshot["level"],
                    sound="silent",
                    duration=ev_snapshot.get("duration"),
                    target_uri=ev_snapshot.get("uri") or FOCUS_URI,
                    config=cfg,
                )
            except Exception:
                pass

        def _deliver_feishu():
            if not feishu or not cfg.get("feishu_enabled") or not feishu.is_configured():
                return
            notify_levels = cfg.get("feishu_notify_levels") or ["question", "warn", "error", "urgent"]
            if ev_type != "approval" and level not in notify_levels:
                return
            res = feishu.send_event(ev_snapshot)
            msg_id = str((res or {}).get("message_id") or "")
            if not msg_id:
                return
            already_finished = False
            resolved_info = {}
            ev_copy: dict = {}
            with self._lock:
                cur = self._events.get(event_id)
                if cur is not None:
                    cur["feishu_message_id"] = msg_id
                    if cur.get("status") not in (None, "pending", "delivered"):
                        already_finished = True
                        resolved_info = self._build_resolved_info(cur)
                        ev_copy = dict(cur)
            if already_finished:
                feishu.update_card_resolved(msg_id, ev_copy, resolved_info)

        def _deliver_pushcut():
            if not pushcut or not cfg.get("pushcut_enabled") or not pushcut.is_configured():
                return
            notify_levels = cfg.get("pushcut_notify_levels") or ["question", "warn", "error", "urgent"]
            if ev_type != "approval" and level not in notify_levels:
                return
            pushcut.send_event(ev_snapshot)

        if self._async_dispatch:
            threading.Thread(target=_deliver_local, daemon=True, name=f"hub-local-{event_id[:6]}").start()
            threading.Thread(target=_deliver_feishu, daemon=True, name=f"hub-feishu-{event_id[:6]}").start()
            threading.Thread(target=_deliver_pushcut, daemon=True, name=f"hub-pushcut-{event_id[:6]}").start()
        else:
            _deliver_local()
            _deliver_feishu()
            _deliver_pushcut()

        return {
            "ok": True,
            "event_id": event_id,
            "deduped": False,
            "event": self._public_event(ev_snapshot),
        }

    @staticmethod
    def _public_event(ev: dict) -> dict:
        return {k: v for k, v in ev.items() if not str(k).startswith("_")}

    def resolve_event(
        self,
        event_id: str,
        action: str,
        source: str = "web",
        caller_hwnd: int = 0,
        feishu_message_id: str = "",
    ) -> dict:
        act = (action or "submit").strip().lower()
        if act not in ("submit", "skip"):
            return {"ok": False, "error": "invalid_action"}

        with self._lock:
            ev = self._events.get(event_id)
            if ev is None:
                return {"ok": False, "error": "not_found"}
            if feishu_message_id and not ev.get("feishu_message_id"):
                ev["feishu_message_id"] = feishu_message_id
            if ev.get("status") != "pending":
                return {
                    "ok": False,
                    "error": "already_resolved",
                    "resolved_by": ev.get("resolved_by"),
                    "resolved_action": ev.get("resolved_action"),
                    "event": self._public_event(ev),
                }
            if ev.get("resolve_in_progress"):
                return {
                    "ok": False,
                    "error": "in_progress",
                    "event": self._public_event(ev),
                }
            risk = str((ev.get("meta") or {}).get("risk_level") or "medium").lower()
            if (
                source in ("pushcut", "watch")
                and act == "submit"
                and risk == "high"
                and not bool(self._config.get("pushcut_allow_high_risk_remote", True))
            ):
                return {"ok": False, "error": "high_risk_remote_disabled"}
            ev["resolve_in_progress"] = True
            cid = str(ev.get("conversation_id") or "")
            expected_cmd = str((ev.get("meta") or {}).get("command") or "")

        try:
            cdp_res = self._resolve_approval_fn(
                conversation_id=cid,
                action=act,
                caller_hwnd=int(caller_hwnd or 0),
                expected_command=expected_cmd,
            )
        except Exception as exc:
            cdp_res = {"ok": False, "error": str(exc)}

        with self._lock:
            ev = self._events.get(event_id)
            if ev is None:
                return {"ok": False, "error": "not_found"}
            ev["resolve_in_progress"] = False
            if isinstance(cdp_res, dict) and cdp_res.get("ok"):
                ev["status"] = "resolved"
                ev["resolved_by"] = source
                ev["resolved_action"] = act
                ev["resolved_at"] = time.time()
                ev["resolve_detail"] = str(cdp_res.get("method") or "ok")
                ev_copy = dict(ev)
                msg_id = str(ev.get("feishu_message_id") or feishu_message_id or "")
                feishu = self._feishu
                resolved_info = self._build_resolved_info(ev)
                succeeded = True
            else:
                ev["resolve_detail"] = str(
                    (cdp_res or {}).get("reason") or (cdp_res or {}).get("error") or "resolve_failed"
                )
                ev_copy = dict(ev)
                succeeded = False

        if not succeeded:
            return {
                "ok": False,
                "error": "resolve_failed",
                "detail": cdp_res,
                "event": self._public_event(ev_copy),
            }

        pub = self._public_event(ev_copy)
        self._broadcast_sse("event_resolved", {"event": pub})
        if source != "island":
            try:
                self._dismiss_island_event_fn(event_id)
            except Exception:
                pass
        if msg_id and feishu is not None:
            try:
                feishu.update_card_resolved(msg_id, ev_copy, resolved_info)
            except Exception:
                pass
        return {"ok": True, "event": pub, "cdp": cdp_res}

    def dismiss_event(self, event_id: str, source: str = "api", reason: str = "dismissed") -> dict:
        with self._lock:
            ev = self._events.get(event_id)
            if ev is None:
                return {"ok": False, "error": "not_found"}
            if ev.get("status") == "pending":
                ev["status"] = "dismissed"
                ev["resolved_by"] = source
                ev["resolved_action"] = "dismiss"
                ev["resolved_at"] = time.time()
                ev["resolve_detail"] = reason
            ev_copy = dict(ev)
            msg_id = str(ev.get("feishu_message_id") or "")
            feishu = self._feishu
            resolved_info = self._build_resolved_info(ev)

        pub = self._public_event(ev_copy)
        self._broadcast_sse("event_dismissed", {"event": pub})
        if source != "island":
            try:
                self._dismiss_island_event_fn(event_id)
            except Exception:
                pass
        if msg_id and feishu is not None:
            try:
                feishu.update_card_resolved(msg_id, ev_copy, resolved_info)
            except Exception:
                pass
        return {"ok": True, "event": pub}

    def _poll_once(self) -> None:
        now = time.time()
        with self._lock:
            targets = [
                (eid, str(ev.get("conversation_id") or ""))
                for eid, ev in self._events.items()
                if ev.get("type") == "approval"
                and ev.get("status") == "pending"
                and not ev.get("resolve_in_progress")
                and (now - float(ev.get("created_at") or 0)) >= self._poll_grace_sec
            ]
        if not targets:
            return

        cache: dict[str, dict] = {}
        to_close: list[tuple[dict, dict, FeishuChannel | None]] = []

        for eid, cid in targets:
            if cid not in cache:
                try:
                    cache[cid] = self._check_pending_fn(cid) or {}
                except Exception:
                    cache[cid] = {"pending": None, "status": "error"}
            chk = cache[cid]
            with self._lock:
                ev = self._events.get(eid)
                if ev is None or ev.get("status") != "pending" or ev.get("resolve_in_progress"):
                    continue
                if chk.get("pending") is False and chk.get("status") == "resolved":
                    ev["_agy_miss_count"] = int(ev.get("_agy_miss_count") or 0) + 1
                    if ev["_agy_miss_count"] >= 2:
                        ev["status"] = "resolved"
                        ev["resolved_by"] = "agy"
                        ev["resolved_action"] = "resolved_in_agy"
                        ev["resolved_at"] = time.time()
                        ev["resolve_detail"] = "polled_resolved"
                        to_close.append((dict(ev), self._build_resolved_info(ev), self._feishu))
                else:
                    ev["_agy_miss_count"] = 0

        for ev_copy, resolved_info, feishu in to_close:
            eid = ev_copy["event_id"]
            self._broadcast_sse("event_resolved", {"event": self._public_event(ev_copy)})
            try:
                self._dismiss_island_event_fn(eid)
            except Exception:
                pass
            msg_id = str(ev_copy.get("feishu_message_id") or "")
            if msg_id and feishu is not None:
                try:
                    feishu.update_card_resolved(msg_id, ev_copy, resolved_info)
                except Exception:
                    pass

    def _poll_loop(self) -> None:
        while not self._stop_event.wait(self._poll_interval_sec):
            try:
                self._poll_once()
            except Exception:
                pass


class AgyHubHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address, handler_cls, engine: AgyHubEngine, token: str):
        self.engine = engine
        self.token = token
        super().__init__(server_address, handler_cls)


class HubRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def _send_json(self, status: int, data: dict) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_html(self, status: int, html: str) -> None:
        raw = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        raw = self.rfile.read(min(length, 1024 * 1024))
        try:
            parsed = json.loads(raw.decode("utf-8", "replace"))
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}

    def _is_authorized(self, parsed_url) -> bool:
        expected = self.server.token
        if not expected:
            return True
        hdr_token = (self.headers.get("X-Hub-Token") or "").strip()
        if hdr_token and hmac.compare_digest(hdr_token, expected):
            return True
        auth_hdr = (self.headers.get("Authorization") or "").strip()
        if auth_hdr.lower().startswith("bearer "):
            bearer = auth_hdr[7:].strip()
            if bearer and hmac.compare_digest(bearer, expected):
                return True
        qs = urllib.parse.parse_qs(parsed_url.query)
        q_tok = (qs.get("token") or [""])[0].strip()
        if q_tok and hmac.compare_digest(q_tok, expected):
            return True
        return False

    def _resolve_auth_mode(self, parsed_url, event_id: str, action: str) -> str | None:
        if self._is_authorized(parsed_url):
            return "hub"
        expected = self.server.token
        if not expected:
            return "hub"
        qs = urllib.parse.parse_qs(parsed_url.query)
        a_tok = (qs.get("action_token") or [""])[0].strip()
        expected_action_tok = make_action_token(expected, event_id, action)
        if a_tok and expected_action_tok and hmac.compare_digest(a_tok, expected_action_tok):
            return "action_token"
        return None

    def _is_resolve_authorized(self, parsed_url, event_id: str, action: str) -> bool:
        return self._resolve_auth_mode(parsed_url, event_id, action) is not None

    @staticmethod
    def _resolve_status_code(res: dict) -> int:
        if res.get("ok"):
            return 200
        err = res.get("error")
        if err == "not_found":
            return 404
        if err in ("already_resolved", "in_progress"):
            return 409
        if err == "high_risk_remote_disabled":
            return HTTPStatus.FORBIDDEN
        return 422

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path in ("/health", "/healthz"):
            if self._is_authorized(parsed):
                st = self.server.engine.status()
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "pid": st["pid"],
                        "port": self.server.server_address[1],
                        "pending_count": st["pending_count"],
                        "feishu": st["feishu"],
                        "pushcut": st.get("pushcut"),
                    },
                )
            else:
                self._send_json(200, {"status": "ok"})
            return
        if path == "/":
            self._send_html(200, _CONSOLE_HTML)
            return
        if path.startswith("/api/approvals/") and path.endswith("/resolve"):
            event_id = urllib.parse.unquote(path[len("/api/approvals/") : -len("/resolve")].strip("/"))
            qs = urllib.parse.parse_qs(parsed.query)
            action = (qs.get("action") or ["submit"])[0].strip() or "submit"
            source = (qs.get("source") or ["pushcut"])[0].strip() or "pushcut"
            auth_mode = self._resolve_auth_mode(parsed, event_id, action)
            if auth_mode is None:
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                return
            if auth_mode == "action_token" and source not in ("pushcut", "watch"):
                source = "pushcut"
            res = self.server.engine.resolve_event(
                event_id,
                action,
                source=source,
            )
            self._send_json(self._resolve_status_code(res), res)
            return
        if not self._is_authorized(parsed):
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
            return
        if path == "/api/approvals/latest":
            events = self.server.engine.list_events()
            pending = [e for e in events if e.get("type") == "approval" and e.get("status") == "pending"]
            if not pending:
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "has_pending": False,
                        "pending_count": 0,
                        "event_id": "",
                        "summary": "当前没有待审批操作",
                        "approve_url": "",
                        "skip_url": "",
                    },
                )
                return
            latest = pending[-1]
            ev_id = str(latest.get("event_id") or "")
            meta = latest.get("meta") if isinstance(latest.get("meta"), dict) else {}
            risk = str(meta.get("risk_level") or "medium").lower()
            prefix = "🔴 高危" if risk == "high" else "⚠️ 审批"
            conv = str(latest.get("conversation_title") or "").strip()
            msg = _redact_text(str(latest.get("message") or ""), max_len=120).strip()
            reason = _redact_text(str(meta.get("reason") or ""), max_len=80).strip()
            targets = meta.get("targets") if isinstance(meta.get("targets"), list) else []
            cmd = _redact_text(str(meta.get("command") or ""), max_len=90).strip()
            lines = [f"{prefix} [{conv}]" if conv else prefix]
            if msg:
                lines.append(msg)
            if reason:
                lines.append(f"原因: {reason}")
            if targets:
                t_str = "; ".join(_format_target(t) for t in targets[:2])
                if len(targets) > 2:
                    t_str += f" 等{len(targets)}项"
                lines.append(f"目标: {t_str}")
            if cmd:
                lines.append(f"命令: {cmd}")
            summary = _redact_text("\n".join(lines), max_len=260)
            with self.server.engine._lock:
                pub_base = str(self.server.engine._config.get("public_base_url") or "").strip().rstrip("/")
                allow_high = bool(self.server.engine._config.get("pushcut_allow_high_risk_remote", True))
            if pub_base:
                base = pub_base
            else:
                host_hdr = str(self.headers.get("Host") or f"127.0.0.1:{self.server.server_address[1]}").strip()
                base = f"http://{host_hdr}".rstrip("/")
            enc_id = urllib.parse.quote(ev_id, safe="")
            submit_tok = make_action_token(self.server.token, ev_id, "submit")
            skip_tok = make_action_token(self.server.token, ev_id, "skip")
            submit_qs = f"&action_token={urllib.parse.quote(submit_tok)}" if submit_tok else ""
            skip_qs = f"&action_token={urllib.parse.quote(skip_tok)}" if skip_tok else ""
            approve_url = (
                f"{base}/api/approvals/{enc_id}/resolve?action=submit&source=watch{submit_qs}"
                if (risk != "high" or allow_high)
                else ""
            )
            self._send_json(
                200,
                {
                    "ok": True,
                    "has_pending": True,
                    "pending_count": len(pending),
                    "event_id": ev_id,
                    "title": str(latest.get("title") or "AGY 审批"),
                    "summary": summary,
                    "approve_url": approve_url,
                    "skip_url": f"{base}/api/approvals/{enc_id}/resolve?action=skip&source=watch{skip_qs}",
                },
            )
            return
        if path == "/api/approvals":
            self._send_json(
                200,
                {
                    "ok": True,
                    "events": [self.server.engine._public_event(e) for e in self.server.engine.list_events()],
                    "status": self.server.engine.status(),
                },
            )
            return
        if path == "/api/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            sub = self.server.engine.subscribe_sse()
            try:
                snap = {
                    "events": [self.server.engine._public_event(e) for e in self.server.engine.list_events()]
                }
                self.wfile.write(f"event: snapshot\ndata: {json.dumps(snap, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.flush()
                while not self.server.engine._stop_event.is_set():
                    try:
                        msg = sub.get(timeout=15.0)
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        continue
                    if msg is None:
                        break
                    ev_name = msg["name"]
                    ev_data = json.dumps(msg["data"], ensure_ascii=False)
                    self.wfile.write(f"event: {ev_name}\ndata: {ev_data}\n\n".encode("utf-8"))
                    self.wfile.flush()
            except (OSError, BrokenPipeError, ConnectionResetError):
                pass
            finally:
                self.server.engine.unsubscribe_sse(sub)
            return
        self._send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path.startswith("/api/approvals/") and path.endswith("/resolve"):
            event_id = urllib.parse.unquote(path[len("/api/approvals/") : -len("/resolve")].strip("/"))
            body = self._read_json_body()
            qs = urllib.parse.parse_qs(parsed.query)
            action = str(body.get("action") or (qs.get("action") or ["submit"])[0] or "submit").strip() or "submit"
            source = str(body.get("source") or (qs.get("source") or ["web"])[0] or "web").strip() or "web"
            auth_mode = self._resolve_auth_mode(parsed, event_id, action)
            if auth_mode is None:
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                return
            if auth_mode == "action_token" and source not in ("pushcut", "watch"):
                source = "pushcut"
            res = self.server.engine.resolve_event(
                event_id,
                action,
                source=source,
                caller_hwnd=int(body.get("caller_hwnd") or 0),
            )
            self._send_json(self._resolve_status_code(res), res)
            return
        if not self._is_authorized(parsed):
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
            return
        body = self._read_json_body()
        if path == "/api/events":
            res = self.server.engine.ingest_event(body)
            self._send_json(200, res)
            return
        if path.startswith("/api/approvals/") and path.endswith("/dismiss"):
            event_id = urllib.parse.unquote(path[len("/api/approvals/") : -len("/dismiss")].strip("/"))
            res = self.server.engine.dismiss_event(
                event_id,
                source=str(body.get("source") or "api"),
                reason=str(body.get("reason") or "dismissed"),
            )
            self._send_json(200 if res.get("ok") else 404, res)
            return
        if path == "/api/reload-config":
            st = self.server.engine.reload_config()
            self._send_json(200, {"ok": True, "status": st})
            return
        if path == "/api/shutdown":
            self._send_json(200, {"ok": True})
            self.server.engine.stop()
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        self._send_json(404, {"error": "not_found"})


def start_hub_server(
    bind_host: str = "127.0.0.1",
    port: int = 51520,
    token: str = "",
    engine: AgyHubEngine | None = None,
) -> tuple[AgyHubHTTPServer, threading.Thread, str]:
    tok = token or secrets.token_urlsafe(24)
    eng = engine or AgyHubEngine()
    eng.set_hub_token(tok)
    eng.start_background()
    server = AgyHubHTTPServer((bind_host, int(port)), HubRequestHandler, eng, tok)
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="agy-hub-http")
    thread.start()
    return server, thread, tok


def run_hub_daemon(
    bind_host: str = "",
    port: int = 0,
    *,
    state_path: Path | None = None,
    config_loader: Callable[[], dict] = load_config,
    secrets_loader: Callable[[], dict] = load_feishu_secrets,
    pushcut_secrets_loader: Callable[[], dict] = load_pushcut_secrets,
) -> int:
    target_state = state_path if state_path is not None else HUB_STATE_PATH
    cfg = config_loader()
    host = bind_host or str(cfg.get("hub_bind_host") or "127.0.0.1")
    listen_port = int(port or cfg.get("hub_port") or 51520)
    prev = read_json(target_state)
    tok = str(prev.get("token") or "").strip() or secrets.token_urlsafe(24)
    engine = AgyHubEngine(
        config_loader=config_loader,
        secrets_loader=secrets_loader,
        pushcut_secrets_loader=pushcut_secrets_loader,
    )
    server, thread, tok = start_hub_server(host, listen_port, tok, engine=engine)
    actual_port = server.server_address[1]
    write_json(
        target_state,
        {
            "pid": os.getpid(),
            "bind_host": host,
            "port": actual_port,
            "token": tok,
            "started_at": time.time(),
        },
    )
    try:
        while not engine._stop_event.is_set() and thread.is_alive():
            time.sleep(0.4)
    except KeyboardInterrupt:
        pass
    finally:
        engine.stop()
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass
    return 0


def is_hub_running(state_path: Path | None = None) -> tuple[bool, int, str]:
    target = state_path if state_path is not None else HUB_STATE_PATH
    try:
        if not target.is_file():
            return False, 0, ""
        data = read_json(target)
        port = int(data.get("port") or 0)
        token = str(data.get("token") or "")
        if not port or not token:
            return False, 0, ""
        req = urllib.request.Request(f"http://127.0.0.1:{port}/health", headers={"X-Hub-Token": token})
        with urllib.request.urlopen(req, timeout=0.6) as resp:
            if resp.status == 200:
                return True, port, token
        return False, 0, ""
    except Exception:
        return False, 0, ""


def ensure_hub_daemon(
    *,
    state_path: Path | None = None,
    lock_path: Path | None = None,
    script_path: Path | None = None,
    is_running_fn=None,
) -> tuple[bool, int, str]:
    check = is_running_fn or (lambda: is_hub_running(state_path=state_path))
    running, port, token = check()
    if running:
        return True, port, token

    target_lock = lock_path if lock_path is not None else HUB_LOCK_PATH
    target_script = script_path if script_path is not None else SCRIPT
    target_lock.parent.mkdir(parents=True, exist_ok=True)
    import msvcrt

    try:
        with target_lock.open("a+b") as lock_file:
            lock_file.seek(0, 2)
            if not lock_file.tell():
                lock_file.write(b"\0")
                lock_file.flush()
            deadline = time.monotonic() + 3.0
            locked = False
            while time.monotonic() < deadline:
                lock_file.seek(0)
                try:
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    time.sleep(0.05)
            if not locked:
                return check()
            try:
                running, port, token = check()
                if running:
                    return True, port, token
                interpreter = Path(sys.executable).with_name("pythonw.exe")
                if not interpreter.is_file():
                    interpreter = Path(sys.executable)
                subprocess.Popen(
                    [str(interpreter), str(target_script), "_hub_daemon"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS,
                    close_fds=True,
                )
                wait_deadline = time.monotonic() + 6.0
                while time.monotonic() < wait_deadline:
                    time.sleep(0.1)
                    running, port, token = check()
                    if running:
                        return True, port, token
                return False, 0, ""
            finally:
                lock_file.seek(0)
                try:
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
    except Exception:
        return check()


def dispatch_hub_event(payload: dict, *, ensure_fn=None) -> dict | None:
    try:
        ok, port, token = (ensure_fn or ensure_hub_daemon)()
        if not ok:
            return None
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/events",
            data=data,
            headers={"Content-Type": "application/json; charset=utf-8", "X-Hub-Token": token},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8", "replace"))
        return None
    except Exception:
        return None


def resolve_hub_event(
    event_id: str,
    action: str = "submit",
    source: str = "cli",
    caller_hwnd: int = 0,
    *,
    is_running_fn=None,
) -> dict | None:
    if not event_id:
        return None
    try:
        running, port, token = (is_running_fn or is_hub_running)()
        if not running:
            return None
        data = json.dumps({"action": action, "source": source, "caller_hwnd": caller_hwnd}).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/approvals/{urllib.parse.quote(event_id, safe='')}/resolve",
            data=data,
            headers={"Content-Type": "application/json; charset=utf-8", "X-Hub-Token": token},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as http_err:
            raw = http_err.read().decode("utf-8", "replace")
            try:
                return json.loads(raw)
            except ValueError:
                return {"ok": False, "error": f"http_{http_err.code}"}
    except Exception:
        return None


def dismiss_hub_event(event_id: str, source: str = "api", *, is_running_fn=None) -> bool:
    if not event_id:
        return False
    try:
        running, port, token = (is_running_fn or is_hub_running)()
        if not running:
            return False
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/approvals/{urllib.parse.quote(event_id, safe='')}/dismiss",
            data=json.dumps({"source": source}).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8", "X-Hub-Token": token},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def reload_hub_config(*, is_running_fn=None) -> bool:
    try:
        running, port, token = (is_running_fn or is_hub_running)()
        if not running:
            return False
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/reload-config",
            data=b"{}",
            headers={"Content-Type": "application/json; charset=utf-8", "X-Hub-Token": token},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def stop_hub_daemon(*, is_running_fn=None) -> bool:
    try:
        running, port, token = (is_running_fn or is_hub_running)()
        if not running:
            return False
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/shutdown",
            data=b"{}",
            headers={"Content-Type": "application/json; charset=utf-8", "X-Hub-Token": token},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def _detect_urls(port: int, bind_host: str, token: str) -> list[str]:
    urls = [f"http://127.0.0.1:{port}/?token={token}"]
    if bind_host not in ("0.0.0.0", "::"):
        return urls
    seen = {"127.0.0.1"}
    try:
        for res in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = res[4][0]
            if ip in seen:
                continue
            try:
                addr = ipaddress.IPv4Address(ip)
                if addr.is_loopback or addr.is_link_local:
                    continue
            except ValueError:
                continue
            seen.add(ip)
            urls.append(f"http://{ip}:{port}/?token={token}")
    except Exception:
        pass
    return urls


def hub_status(*, state_path: Path | None = None, is_running_fn=None) -> dict:
    target = state_path if state_path is not None else HUB_STATE_PATH
    running, port, token = (is_running_fn or (lambda: is_hub_running(state_path=target)))()
    data = read_json(target) if target.is_file() else {}
    out: dict[str, Any] = {
        "running": running,
        "port": port,
        "bind_host": data.get("bind_host") or "",
        "pid": data.get("pid") or 0 if running else 0,
    }
    if running and port and token:
        out["console_urls"] = _detect_urls(port, str(data.get("bind_host") or "127.0.0.1"), token)
        try:
            health_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/health",
                headers={"X-Hub-Token": token},
            )
            with urllib.request.urlopen(health_req, timeout=0.8) as resp:
                out["health"] = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception:
            pass
    return out
