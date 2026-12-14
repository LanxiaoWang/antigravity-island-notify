"""Chrome DevTools Protocol (CDP) and React background RPC bridge for silent approval resolution."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import socket
import time
import urllib.request

from .config_state import DEVTOOLS_PORT_FILE
from .win_focus import Windows


def _ws_send(sock: socket.socket, payload: str) -> None:
    data = payload.encode("utf-8")
    mask = os.urandom(4)
    header = bytearray([0x81])
    n = len(data)
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header.extend(n.to_bytes(2, "big"))
    else:
        header.append(0x80 | 127)
        header.extend(n.to_bytes(8, "big"))
    header.extend(mask)
    sock.sendall(header + bytearray(b ^ mask[i % 4] for i, b in enumerate(data)))


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionResetError("Socket closed while reading bytes")
        buf.extend(chunk)
    return bytes(buf)


def _ws_recv(sock: socket.socket) -> dict:
    while True:
        hdr = _recv_exact(sock, 2)
        b1, b2 = hdr[0], hdr[1]
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            length = int.from_bytes(_recv_exact(sock, 2), "big")
        elif length == 127:
            length = int.from_bytes(_recv_exact(sock, 8), "big")
        mask_key = _recv_exact(sock, 4) if masked else b""
        payload = _recv_exact(sock, length) if length > 0 else b""
        if masked and mask_key:
            payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))

        if opcode == 0x9:  # Ping -> reply Pong
            pong_hdr = bytearray([0x8A])
            p_len = len(payload)
            p_mask = os.urandom(4)
            if p_len < 126:
                pong_hdr.append(0x80 | p_len)
            elif p_len < 65536:
                pong_hdr.append(0x80 | 126)
                pong_hdr.extend(p_len.to_bytes(2, "big"))
            else:
                pong_hdr.append(0x80 | 127)
                pong_hdr.extend(p_len.to_bytes(8, "big"))
            pong_hdr.extend(p_mask)
            try:
                sock.sendall(pong_hdr + bytearray(b ^ p_mask[i % 4] for i, b in enumerate(payload)))
            except Exception:
                pass
            continue
        elif opcode == 0xA:  # Pong
            continue
        elif opcode == 0x8:  # Close
            return {}
        elif opcode == 0x1:  # Text frame
            return json.loads(payload.decode("utf-8", "replace") or "{}")
        else:
            try:
                return json.loads(payload.decode("utf-8", "replace") or "{}")
            except Exception:
                continue


def _ws_recv_reply(sock: socket.socket, target_id: int = 1, ws_recv_fn=None) -> dict:
    recv = ws_recv_fn or _ws_recv
    for _ in range(16):
        msg = recv(sock)
        if not isinstance(msg, dict) or not msg:
            return msg
        if msg.get("id") == target_id or ("id" not in msg and "method" not in msg):
            return msg
    return {}


_JS_FIND_INNERMOST_APPROVAL_CARD = """
function findInnermostApprovalCard(doc) {
  const isPermCard = (el, pText) => {
    if (!el) return false;
    if (typeof el.querySelector === 'function' && el.querySelector(
      '[data-testid="permission-target-editor"], [data-testid="permission-download-details"], [data-testid="permission-app-header"], [data-command-plugin-state]'
    )) {
      return true;
    }
    if (/\\bYes,\\s*(?:and\\s+)?(?:always\\s+)?allow\\b|\\bYes,\\s*save\\s+rule\\b|\\ballow\\s+this\\s+(?:time|download)\\b/i.test(pText)) {
      return true;
    }
    const hasWriteInHint = Array.from(el.querySelectorAll('textarea')).some(
      ta => (ta.placeholder || '').toLowerCase().includes('tell the agent')
    );
    return (pText.includes('always allow') && (pText.includes('No (tell the agent') || hasWriteInHint));
  };

  const takeoverCards = [];
  const containers = Array.from(doc.querySelectorAll('[data-testid="interaction-takeover-card"], .no-focus-agent-input'));
  for (const box of containers) {
    if (box.querySelectorAll('[data-cascade-id]').length > 1) continue;
    const btns = Array.from(box.querySelectorAll('button, [role="button"]'));
    const sBtn = box.querySelector('button[data-testid="interaction-continue-button"], [data-testid="interaction-continue-button"]')
      || btns.find(b => {
        const t = (b.innerText || b.textContent || '').trim().toLowerCase();
        return t === 'submit' || t.startsWith('submit');
      });
    const kBtn = box.querySelector('button[data-testid="interaction-skip-button"], [data-testid="interaction-skip-button"]')
      || btns.find(b => {
        const t = (b.innerText || b.textContent || '').trim().toLowerCase();
        return t === 'skip' || t.startsWith('skip');
      });
    if (!sBtn || !kBtn) continue;
    const pText = box.innerText || box.textContent || '';
    if (isPermCard(box, pText)) {
      const outerTakeover = typeof box.closest === 'function' ? box.closest('[data-testid="interaction-takeover-card"]') : null;
      const cardEl = (outerTakeover && outerTakeover.querySelectorAll('[data-cascade-id]').length <= 1) ? outerTakeover : box;
      if (!takeoverCards.some(c => c.card === cardEl)) {
        takeoverCards.push({ card: cardEl, submitBtn: sBtn, skipBtn: kBtn });
      }
    }
  }
  if (takeoverCards.length) {
    return takeoverCards[takeoverCards.length - 1];
  }

  const allButtons = Array.from(doc.querySelectorAll('button, [role="button"]'));
  const submitButtons = allButtons.filter(b => {
    const t = (b.innerText || b.textContent || '').trim().toLowerCase();
    const tid = b.getAttribute ? b.getAttribute('data-testid') : '';
    return tid === 'interaction-continue-button' || t === 'submit' || t.startsWith('submit');
  });
  const cards = [];
  for (const sBtn of submitButtons) {
    let parent = sBtn.parentElement;
    while (parent && parent !== doc.body && parent !== doc.documentElement) {
      if (parent.querySelectorAll('[data-cascade-id]').length > 1) {
        break;
      }
      const buttons = Array.from(parent.querySelectorAll('button, [role="button"]'));
      const skipsAll = buttons.filter(b => {
        const t = (b.innerText || b.textContent || '').trim().toLowerCase();
        const tid = b.getAttribute ? b.getAttribute('data-testid') : '';
        return tid === 'interaction-skip-button' || t === 'skip' || t.startsWith('skip');
      });
      const skips = skipsAll.filter(b => !skipsAll.some(o => o !== b && o.contains(b)));
      const submitsAll = buttons.filter(b => {
        const t = (b.innerText || b.textContent || '').trim().toLowerCase();
        const tid = b.getAttribute ? b.getAttribute('data-testid') : '';
        return tid === 'interaction-continue-button' || t === 'submit' || t.startsWith('submit');
      });
      const submits = submitsAll.filter(b => !submitsAll.some(o => o !== b && o.contains(b)));
      const pText = parent.innerText || parent.textContent || '';
      if (skips.length === 1 && submits.length >= 1 && submits.length <= 2 && isPermCard(parent, pText)) {
        const allowMatches = (pText.match(/allow this time/gi) || []).length;
        if (allowMatches <= 3) {
          let cardEl = parent;
          const outerCard = typeof parent.closest === 'function'
            ? parent.closest('[data-testid="interaction-takeover-card"], .no-focus-agent-input')
            : null;
          if (outerCard && outerCard.querySelectorAll('[data-cascade-id]').length <= 1) {
            const outerBtns = Array.from(outerCard.querySelectorAll('button, [role="button"]'));
            const outerSkips = outerBtns.filter(b => {
              const t = (b.innerText || b.textContent || '').trim().toLowerCase();
              const tid = b.getAttribute ? b.getAttribute('data-testid') : '';
              return tid === 'interaction-skip-button' || t === 'skip' || t.startsWith('skip');
            });
            const outerSubs = outerBtns.filter(b => {
              const t = (b.innerText || b.textContent || '').trim().toLowerCase();
              const tid = b.getAttribute ? b.getAttribute('data-testid') : '';
              return tid === 'interaction-continue-button' || t === 'submit' || t.startsWith('submit');
            });
            if (outerSkips.length === 1 && outerSubs.length >= 1 && outerSubs.length <= 2) {
              cardEl = outerCard;
            }
          }
          cards.push({ card: cardEl, submitBtn: sBtn, skipBtn: skips[0] });
          break;
        }
      }
      parent = parent.parentElement;
    }
  }
  return cards.length ? cards[cards.length - 1] : null;
}
"""


_JS_BACKGROUND_CASCADE_RPC = """
function findCascadeRpcContext() {
  const root = document.getElementById('root') || (document.body && document.body.firstElementChild);
  if (!root) return null;
  const rk = Object.keys(root).find(k => k.startsWith('__reactContainer') || k.startsWith('__reactFiber'));
  if (!rk) return null;
  const visited = new Set();
  const stack = [root[rk]];
  while (stack.length && visited.size < 4000) {
    const f = stack.pop();
    if (!f || visited.has(f)) continue;
    visited.add(f);
    const p = f.memoizedProps;
    if (p && typeof p === 'object' && p.value && typeof p.value === 'object' &&
        typeof p.value.handleCascadeUserInteraction === 'function' &&
        typeof p.value.getCascadeTrajectory === 'function') {
      return p.value;
    }
    if (f.sibling) stack.push(f.sibling);
    if (f.child) stack.push(f.child);
  }
  return null;
}

async function findCascadeWaitingPermission(ctx, cid) {
  const traj = await ctx.getCascadeTrajectory({ cascadeId: cid });
  const tObj = traj && traj.trajectory ? traj.trajectory : null;
  if (!tObj || !Array.isArray(tObj.steps)) return { loaded: false, found: false };
  const steps = tObj.steps;
  for (let i = steps.length - 1; i >= 0; i--) {
    const s = steps[i];
    if (s && s.status === 9 && s.requestedInteraction && s.requestedInteraction.interaction &&
        s.requestedInteraction.interaction.case === 'permission') {
      const spec = s.requestedInteraction.interaction.value || {};
      const res = spec.resource || {};
      const stepIdx = (s.metadata && s.metadata.sourceTrajectoryStepInfo &&
        typeof s.metadata.sourceTrajectoryStepInfo.stepIndex === 'number')
        ? s.metadata.sourceTrajectoryStepInfo.stepIndex : i;
      const cmdLine = (s.step && s.step.value && s.step.value.commandLine) ? String(s.step.value.commandLine) : '';
      return {
        loaded: true,
        found: true,
        trajId: String(tObj.trajectoryId || ''),
        stepIndex: stepIdx,
        target: String(res.target || ''),
        commandLine: cmdLine
      };
    }
  }
  return { loaded: true, found: false };
}
"""


def check_pending_approval_cdp(
    conversation_id: str = "",
    *,
    devtools_port_file: Path | None = None,
    ws_send_fn=None,
    ws_recv_reply_fn=None,
) -> dict:
    port_file = devtools_port_file if devtools_port_file is not None else DEVTOOLS_PORT_FILE
    send_fn = ws_send_fn or _ws_send
    recv_reply_fn = ws_recv_reply_fn or _ws_recv_reply
    try:
        if not port_file.is_file():
            return {"pending": None, "status": "error", "reason": "no_port_file"}
        lines = port_file.read_text(encoding="utf-8", errors="replace").splitlines()
        if not lines or not lines[0].strip().isdigit():
            return {"pending": None, "status": "error", "reason": "invalid_port"}
        port = int(lines[0].strip())
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=1.5) as resp:
            targets = json.loads(resp.read().decode("utf-8", "replace"))
        pages = [
            t for t in targets
            if isinstance(t, dict) and t.get("type") == "page"
            and str(t.get("url", "")).startswith(("https://127.0.0.1:", "http://127.0.0.1:"))
            and t.get("webSocketDebuggerUrl")
        ]
        if not pages:
            return {"pending": None, "status": "error", "reason": "no_hub_page"}

        if conversation_id:
            pages.sort(key=lambda p: conversation_id in str(p.get("url", "")), reverse=True)

        checked_any_active = False
        for page in pages:
            ws_url = str(page["webSocketDebuggerUrl"])
            ws_path = "/" + ws_url.split("/", 3)[3]
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
                    key = base64.b64encode(os.urandom(16)).decode("ascii")
                    handshake = (
                        f"GET {ws_path} HTTP/1.1\r\n"
                        f"Host: 127.0.0.1:{port}\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\n"
                        "Sec-WebSocket-Version: 13\r\n\r\n"
                    )
                    sock.sendall(handshake.encode("ascii"))
                    sock.recv(4096)
                    expr = f"""(async () => {{
                      const cid = {json.dumps(conversation_id or "")};
                      {_JS_BACKGROUND_CASCADE_RPC}

                      if (cid) {{
                        const onTarget = location.pathname === "/c/" + cid || location.pathname.startsWith("/c/" + cid + "/");
                        if (!onTarget) {{
                          try {{
                            const rpcCtx = findCascadeRpcContext();
                            if (rpcCtx) {{
                              const hit = await findCascadeWaitingPermission(rpcCtx, cid);
                              if (hit && hit.loaded) {{
                                return {{
                                  active: true,
                                  pending: Boolean(hit.found),
                                  status: hit.found ? "pending" : "resolved",
                                  conversation_id: cid
                                }};
                              }}
                            }}
                          }} catch (e) {{}}
                          return {{ active: false }};
                        }}
                      }}

                      {_JS_FIND_INNERMOST_APPROVAL_CARD}

                      const found = findInnermostApprovalCard(document);
                      return {{
                        active: true,
                        pending: Boolean(found),
                        status: found ? "pending" : "resolved",
                        conversation_id: cid
                      }};
                    }})()"""
                    send_fn(sock, json.dumps({
                        "id": 1,
                        "method": "Runtime.evaluate",
                        "params": {"expression": expr, "returnByValue": True, "awaitPromise": True},
                    }))
                    msg = recv_reply_fn(sock, 1)
                    res_obj = msg.get("result") or {}
                    if msg.get("error") or res_obj.get("exceptionDetails"):
                        continue
                    val = (res_obj.get("result") or {}).get("value")
                    if not isinstance(val, dict):
                        continue
                    if val.get("active") is False:
                        continue
                    if not isinstance(val.get("pending"), bool):
                        continue
                    checked_any_active = True
                    return {
                        "pending": bool(val.get("pending")),
                        "status": str(val.get("status") or ("pending" if val.get("pending") else "resolved")),
                        "conversation_id": conversation_id,
                    }
            except Exception:
                continue

        if conversation_id and not checked_any_active:
            return {"pending": None, "status": "not_active"}
        return {"pending": None, "status": "error", "reason": "eval_error"}
    except Exception as exc:
        return {"pending": None, "status": "error", "error": str(exc)}


def resolve_approval_cdp(
    conversation_id: str = "",
    title: str = "",
    action: str = "submit",
    caller_hwnd: int = 0,
    expected_command: str = "",
    *,
    devtools_port_file: Path | None = None,
    ws_send_fn=None,
    ws_recv_reply_fn=None,
    windows_cls=None,
) -> dict:
    port_file = devtools_port_file if devtools_port_file is not None else DEVTOOLS_PORT_FILE
    send_fn = ws_send_fn or _ws_send
    recv_reply_fn = ws_recv_reply_fn or _ws_recv_reply
    win_factory = windows_cls or Windows
    try:
        win = None
        restore_hwnd = 0
        try:
            win = win_factory()
            cand_hwnd = int(caller_hwnd or 0)
            if cand_hwnd:
                cand_info = win.describe(cand_hwnd)
                if cand_info.get("hwnd") and not cand_info.get("is_antigravity") and win.u.IsWindowVisible(cand_hwnd):
                    restore_hwnd = cand_hwnd
            if not restore_hwnd:
                fg_before = win.foreground()
                if fg_before.get("hwnd") and not fg_before.get("is_antigravity"):
                    restore_hwnd = int(fg_before["hwnd"])
        except Exception:
            win = None
            restore_hwnd = 0

        def _guard_no_focus_steal() -> None:
            if not (win and restore_hwnd):
                return
            try:
                for delay in (0.0, 0.05, 0.09, 0.14, 0.20, 0.28):
                    if delay:
                        time.sleep(delay)
                    fg_cur = win.foreground()
                    if fg_cur.get("is_antigravity"):
                        win.restore_foreground(restore_hwnd)
            except Exception:
                pass

        if not port_file.is_file():
            return {"ok": False, "reason": "no_port_file"}
        lines = port_file.read_text(encoding="utf-8", errors="replace").splitlines()
        if not lines or not lines[0].strip().isdigit():
            return {"ok": False, "reason": "invalid_port"}
        port = int(lines[0].strip())
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=1.5) as resp:
            targets = json.loads(resp.read().decode("utf-8", "replace"))
        pages = [
            t for t in targets
            if isinstance(t, dict) and t.get("type") == "page"
            and str(t.get("url", "")).startswith(("https://127.0.0.1:", "http://127.0.0.1:"))
            and t.get("webSocketDebuggerUrl")
        ]
        if not pages:
            return {"ok": False, "reason": "no_hub_page"}

        if conversation_id:
            pages.sort(key=lambda p: conversation_id in str(p.get("url", "")), reverse=True)

        last_failure = None
        for page in pages:
            ws_url = str(page["webSocketDebuggerUrl"])
            ws_path = "/" + ws_url.split("/", 3)[3]
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=2.5) as sock:
                    key = base64.b64encode(os.urandom(16)).decode("ascii")
                    handshake = (
                        f"GET {ws_path} HTTP/1.1\r\n"
                        f"Host: 127.0.0.1:{port}\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\n"
                        "Sec-WebSocket-Version: 13\r\n\r\n"
                    )
                    sock.sendall(handshake.encode("ascii"))
                    sock.recv(4096)
                    expr = f"""(async () => {{
                      const cid = {json.dumps(conversation_id or "")};
                      const action = {json.dumps(action or "submit")};
                      const expCmd = {json.dumps(expected_command or "")};

                      try {{
                        if (!window.__agyNotifyFocusHooked) {{
                          window.__agyNotifyFocusHooked = true;
                          const origWinFocus = typeof window.focus === 'function' ? window.focus.bind(window) : null;
                          window.focus = function(...args) {{
                            if (Date.now() < (window.__agyNotifySilentUntil || 0)) return;
                            return origWinFocus ? origWinFocus(...args) : undefined;
                          }};
                          if (typeof HTMLElement !== 'undefined' && HTMLElement.prototype && typeof HTMLElement.prototype.focus === 'function') {{
                            const origElFocus = HTMLElement.prototype.focus;
                            HTMLElement.prototype.focus = function(...args) {{
                              if (Date.now() < (window.__agyNotifySilentUntil || 0)) return;
                              return origElFocus.apply(this, args);
                            }};
                          }}
                        }}
                        window.__agyNotifySilentUntil = Date.now() + 1500;
                      }} catch (e) {{}}

                      if (cid) {{
                        const onTarget = location.pathname === "/c/" + cid || location.pathname.startsWith("/c/" + cid + "/");
                        if (!onTarget) {{
                          {_JS_BACKGROUND_CASCADE_RPC}
                          try {{
                            const rpcCtx = findCascadeRpcContext();
                            if (rpcCtx) {{
                              const hit = await findCascadeWaitingPermission(rpcCtx, cid);
                              if (!hit || !hit.found) {{
                                return {{ ok: false, reason: "card_not_found", method: "bg_rpc", path: location.pathname }};
                              }}
                              if (expCmd) {{
                                const normExp = expCmd.replace(/\\s+/g, ' ').trim();
                                const rpcText = ((hit.target || '') + ' ' + (hit.commandLine || '')).replace(/\\s+/g, ' ').trim();
                                if (normExp && !rpcText.includes(normExp)) {{
                                  return {{ ok: false, reason: "card_mismatch", method: "bg_rpc" }};
                                }}
                              }}
                              if (action !== "submit" && action !== "skip") {{
                                return {{ ok: false, reason: "unknown_action", method: "bg_rpc" }};
                              }}
                              await rpcCtx.handleCascadeUserInteraction(cid, {{
                                trajectoryId: hit.trajId,
                                stepIndex: hit.stepIndex,
                                interaction: {{
                                  case: "permission",
                                  value: {{
                                    allow: action === "submit",
                                    scope: 1,
                                    userDenyInstruction: ""
                                  }}
                                }}
                              }});
                              return {{ ok: true, action, method: "bg_rpc" }};
                            }}
                          }} catch (rpcErr) {{
                            return {{ ok: false, reason: "bg_rpc_error", error: String(rpcErr) }};
                          }}
                          return {{ ok: false, reason: "conversation_not_active" }};
                        }}
                      }}

                      {_JS_FIND_INNERMOST_APPROVAL_CARD}

                      const found = findInnermostApprovalCard(document);
                      if (!found) {{
                        const allBtns = Array.from(document.querySelectorAll('button, [role="button"]'));
                        const subCnt = allBtns.filter(b => (b.getAttribute && b.getAttribute('data-testid') === 'interaction-continue-button') || (b.innerText || b.textContent || '').trim().toLowerCase().startsWith('submit')).length;
                        const skipCnt = allBtns.filter(b => (b.getAttribute && b.getAttribute('data-testid') === 'interaction-skip-button') || (b.innerText || b.textContent || '').trim().toLowerCase().startsWith('skip')).length;
                        const takeovers = document.querySelectorAll('[data-testid="interaction-takeover-card"]').length;
                        return {{ ok: false, reason: "card_not_found", path: location.pathname, subCnt, skipCnt, takeovers }};
                      }}

                      const targetCard = found.card;
                      const submitBtn = found.submitBtn;
                      const skipBtn = found.skipBtn;

                      if (expCmd) {{
                        const normExp = expCmd.replace(/\\s+/g, ' ').trim();
                        const taText = Array.from(targetCard.querySelectorAll('textarea, input')).map(el => el.value || '').join(' ');
                        const cardText = ((targetCard.innerText || targetCard.textContent || '') + ' ' + taText).replace(/\\s+/g, ' ').trim();
                        if (normExp && !cardText.includes(normExp)) {{
                          return {{ ok: false, reason: "card_mismatch" }};
                        }}
                      }}

                      if (action === "submit") {{
                        const opt1 = typeof targetCard.querySelector === 'function' ? targetCard.querySelector('label[data-testid="ask-question-option"]') : null;
                        const choice = opt1 || Array.from(targetCard.querySelectorAll('input[type="radio"], label, [role="radio"], button, div, span'))
                          .find(e => {{
                            const t = (e.innerText || e.textContent || '').trim();
                            return t.includes('Yes, allow') || t.includes('Allow this time');
                          }});
                        if (choice) {{
                          if (choice.tagName === 'INPUT') {{
                            if (!choice.checked) choice.click();
                          }} else {{
                            const radio = choice.querySelector('input[type="radio"]');
                            if (radio) {{
                              if (!radio.checked) radio.click();
                            }} else {{
                              choice.click();
                            }}
                          }}
                        }}
                        if (submitBtn) {{
                          if (submitBtn.disabled) {{
                            await new Promise(r => setTimeout(r, 40));
                          }}
                          if (submitBtn.disabled) {{
                            return {{ ok: false, reason: "submit_disabled" }};
                          }}
                          submitBtn.click();
                          if (document.activeElement && typeof document.activeElement.blur === 'function') {{
                            document.activeElement.blur();
                          }}
                          return {{ ok: true, action: "submit" }};
                        }}
                        return {{ ok: false, reason: "submit_button_not_found" }};
                      }} else if (action === "skip") {{
                        if (skipBtn) {{
                          skipBtn.click();
                          if (document.activeElement && typeof document.activeElement.blur === 'function') {{
                            document.activeElement.blur();
                          }}
                          return {{ ok: true, action: "skip" }};
                        }}
                        return {{ ok: false, reason: "skip_button_not_found" }};
                      }}
                      return {{ ok: false, reason: "unknown_action" }};
                    }})()"""
                    send_fn(sock, json.dumps({
                        "id": 1,
                        "method": "Runtime.evaluate",
                        "params": {"expression": expr, "returnByValue": True, "awaitPromise": True},
                    }))
                    msg = recv_reply_fn(sock, 1)
                    val = (((msg.get("result") or {}).get("result") or {}).get("value")) or {}
                    if isinstance(val, dict) and val:
                        if val.get("ok"):
                            _guard_no_focus_steal()
                            return val
                        if val.get("reason") in ("conversation_not_active", "card_not_found"):
                            last_failure = val
                            continue
                        _guard_no_focus_steal()
                        return val
            except Exception:
                continue

        if last_failure is not None:
            _guard_no_focus_steal()
            return last_failure
        if conversation_id:
            return {"ok": False, "reason": "conversation_not_active"}
        return {"ok": False, "reason": "no_page_matched"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def activate_conversation_cdp(
    conversation_id: str = "",
    title: str = "",
    *,
    devtools_port_file: Path | None = None,
    ws_send_fn=None,
    ws_recv_fn=None,
) -> dict:
    """Use Antigravity's local DevToolsActivePort to bring page to front and jump to conversation."""
    port_file = devtools_port_file if devtools_port_file is not None else DEVTOOLS_PORT_FILE
    send_fn = ws_send_fn or _ws_send
    recv_fn = ws_recv_fn or _ws_recv
    try:
        if not port_file.is_file():
            return {"ok": False, "reason": "no_port_file"}
        lines = port_file.read_text(encoding="utf-8", errors="replace").splitlines()
        if not lines or not lines[0].strip().isdigit():
            return {"ok": False, "reason": "invalid_port"}
        port = int(lines[0].strip())
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=1.5) as resp:
            targets = json.loads(resp.read().decode("utf-8", "replace"))
        pages = [
            t for t in targets
            if isinstance(t, dict) and t.get("type") == "page"
            and str(t.get("url", "")).startswith(("https://127.0.0.1:", "http://127.0.0.1:"))
            and t.get("webSocketDebuggerUrl")
        ]
        if not pages:
            return {"ok": False, "reason": "no_hub_page"}
        for idx, page in enumerate(pages):
            ws_url = str(page["webSocketDebuggerUrl"])
            ws_path = "/" + ws_url.split("/", 3)[3]
            with socket.create_connection(("127.0.0.1", port), timeout=1.5) as sock:
                key = base64.b64encode(os.urandom(16)).decode("ascii")
                handshake = (
                    f"GET {ws_path} HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{port}\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Key: {key}\r\n"
                    "Sec-WebSocket-Version: 13\r\n\r\n"
                )
                sock.sendall(handshake.encode("ascii"))
                sock.recv(4096)
                allow_fallback = idx == len(pages) - 1
                expr = f"""(() => {{
                  const cid = {json.dumps(conversation_id or "")};
                  const title = {json.dumps(title or "")};
                  const allowFallback = {json.dumps(allow_fallback)};
                  if (!cid && !title) {{
                    window.focus();
                    return {{ ok: true, method: "focus_only", title: document.title, url: location.href }};
                  }}
                  if (cid && (location.pathname === "/c/" + cid || location.pathname.startsWith("/c/" + cid + "/"))) {{
                    window.focus();
                    return {{ ok: true, method: "already_active", title: document.title, url: location.href }};
                  }}
                  if (cid) {{
                    const link = document.querySelector(`[data-cascade-id="${{cid}}"] a`) || document.querySelector(`a[href^="/c/${{cid}}"]`);
                    if (link) {{
                      window.focus();
                      link.scrollIntoView({{ block: "nearest" }});
                      link.click();
                      return {{ ok: true, method: "dom_click", title: document.title, url: location.href }};
                    }}
                  }}
                  if (title) {{
                    const t = title.toLowerCase();
                    const links = Array.from(document.querySelectorAll("[data-cascade-id] a"));
                    const match = links.find(a => (a.innerText || "").trim().toLowerCase().includes(t));
                    if (match) {{
                      window.focus();
                      match.scrollIntoView({{ block: "nearest" }});
                      match.click();
                      return {{ ok: true, method: "title_click", title: document.title, url: location.href }};
                    }}
                  }}
                  if (cid && allowFallback) {{
                    window.focus();
                    window.history.pushState(null, "", "/c/" + cid);
                    window.dispatchEvent(new PopStateEvent("popstate"));
                    return {{ ok: true, method: "popstate", title: document.title, url: location.href }};
                  }}
                  return {{ ok: false, title: document.title, url: location.href }};
                }})()"""
                send_fn(sock, json.dumps({
                    "id": 1,
                    "method": "Runtime.evaluate",
                    "params": {"expression": expr, "returnByValue": True},
                }))
                msg = recv_fn(sock)
                val = (((msg.get("result") or {}).get("result") or {}).get("value")) or {}
                if isinstance(val, dict) and val.get("ok"):
                    send_fn(sock, json.dumps({"id": 2, "method": "Page.bringToFront"}))
                    recv_fn(sock)
                    return val
        return {"ok": False, "reason": "not_matched"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
