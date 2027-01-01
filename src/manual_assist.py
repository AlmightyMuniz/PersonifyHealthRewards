"""On-demand noVNC manual assist server for pause-and-resume error recovery.

When an error occurs during a headed Xvfb run, this module attaches x11vnc and
websockify to the live DISPLAY, serves a lightweight control bar wrapping noVNC
on port 6080, and pauses until the user resolves the issue (Retry/Resume, Skip,
Abort, optional auto-detection callback) or the timeout expires.
"""

from __future__ import annotations

import json
import mimetypes
import os
import select
import shutil
import socket
import subprocess
import threading
import time
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from .config import AppConfig

_NOVNC_WEB_ROOT = Path("/usr/share/novnc")
_VNC_PORT = 5900
_INTERNAL_WS_PORT = 6081
_CONTROL_PORT = 6080

_ASSIST_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Personify Health — Manual Assist</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    html, body { height: 100%; overflow: hidden; background: #0f1117; color: #f3f4f6; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
    .bar {
      height: 52px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 0 14px;
      background: #161922;
      border-bottom: 1px solid #2a2f3d;
    }
    .info { display: flex; align-items: center; gap: 10px; min-width: 0; flex: 1; }
    .dot { width: 10px; height: 10px; border-radius: 50%; background: #f59e0b; flex-shrink: 0; animation: pulse 1.6s infinite; }
    .dot.done { background: #10b981; animation: none; }
    .dot.abort { background: #ef4444; animation: none; }
    @keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.4; } }
    .title { font-weight: 600; font-size: 14px; white-space: nowrap; }
    .detail { font-size: 12px; color: #9ca3af; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .controls { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }
    .timer { font-variant-numeric: tabular-nums; font-size: 13px; color: #fbbf24; margin-right: 4px; font-weight: 600; }
    button {
      border: 1px solid transparent;
      border-radius: 6px;
      padding: 7px 13px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
      transition: filter 0.12s ease;
    }
    button:hover:not(:disabled) { filter: brightness(1.12); }
    button:disabled { opacity: 0.5; cursor: not-allowed; }
    .btn-retry { background: #10b981; color: #052e16; }
    .btn-skip { background: #374151; color: #f3f4f6; border-color: #4b5563; }
    .btn-abort { background: #ef4444; color: #fff; }
    iframe { width: 100%; height: calc(100vh - 52px); border: 0; display: block; background: #000; }
    .overlay {
      display: none;
      position: fixed;
      inset: 52px 0 0 0;
      background: rgba(15, 17, 23, 0.88);
      align-items: center;
      justify-content: center;
      flex-direction: column;
      gap: 10px;
      z-index: 10;
      text-align: center;
      padding: 20px;
    }
    .overlay.visible { display: flex; }
    .overlay h2 { font-size: 20px; }
    .overlay p { font-size: 14px; color: #9ca3af; }
  </style>
</head>
<body>
  <div class="bar">
    <div class="info">
      <div class="dot" id="dot"></div>
      <span class="title" id="title">Paused — Loading...</span>
      <span class="detail" id="detail"></span>
    </div>
    <div class="controls">
      <span class="timer" id="timer">--:--</span>
      <button class="btn-retry" id="btnRetry" onclick="sendAction('retry')">Retry &amp; Resume</button>
      <button class="btn-skip" id="btnSkip" onclick="sendAction('skip')" style="display:none;">Skip Step</button>
      <button class="btn-abort" id="btnAbort" onclick="sendAction('abort')">Abort Run</button>
    </div>
  </div>
  <iframe id="vncFrame" src="/vnc.html?autoconnect=true&resize=scale&path=websockify" allow="clipboard-read; clipboard-write"></iframe>
  <div class="overlay" id="overlay">
    <h2 id="overlayTitle">Done</h2>
    <p id="overlayDesc">You can close this tab.</p>
  </div>
  <script>
    const fmt = (sec) => {
      sec = Math.max(0, Math.floor(sec));
      const m = String(Math.floor(sec / 60)).padStart(2, '0');
      const s = String(sec % 60).padStart(2, '0');
      return `${m}:${s}`;
    };

    let finished = false;

    function showOverlay(title, desc, dotClass) {
      finished = true;
      document.getElementById('overlayTitle').textContent = title;
      document.getElementById('overlayDesc').textContent = desc;
      document.getElementById('overlay').classList.add('visible');
      document.getElementById('dot').className = 'dot ' + dotClass;
      ['btnRetry', 'btnSkip', 'btnAbort'].forEach(id => {
        document.getElementById(id).disabled = true;
      });
    }

    async function sendAction(action) {
      if (finished) return;
      ['btnRetry', 'btnSkip', 'btnAbort'].forEach(id => {
        document.getElementById(id).disabled = true;
      });
      try {
        await fetch('/api/action', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ action }),
        });
        const labels = {
          retry: ['Resuming automation...', 'Retrying the failed step now. You can close this tab.', 'done'],
          skip: ['Skipping step...', 'Continuing with the remaining steps. You can close this tab.', 'done'],
          abort: ['Aborting run...', 'Stopping this run. You can close this tab.', 'abort'],
        };
        const [t, d, c] = labels[action] || ['Done', 'You can close this tab.', 'done'];
        showOverlay(t, d, c);
      } catch (err) {
        ['btnRetry', 'btnSkip', 'btnAbort'].forEach(id => {
          document.getElementById(id).disabled = false;
        });
      }
    }

    async function poll() {
      if (finished) return;
      try {
        const res = await fetch('/api/status', { cache: 'no-store' });
        if (!res.ok) throw new Error('status error');
        const st = await res.json();
        document.getElementById('title').textContent = st.title || 'Manual Assist';
        const detailEl = document.getElementById('detail');
        detailEl.textContent = st.detail || '';
        detailEl.title = st.detail || '';
        document.getElementById('timer').textContent = fmt(st.remaining_sec);
        document.getElementById('btnSkip').style.display = st.allow_skip ? 'inline-block' : 'none';
        if (!st.active) {
          if (st.result === 'auto_resolved' || st.result === 'retry') {
            showOverlay('Resolved — Resuming!', 'Automation is continuing now. You can close this tab.', 'done');
          } else if (st.result === 'skip') {
            showOverlay('Step skipped', 'Continuing with the remaining steps. You can close this tab.', 'done');
          } else {
            showOverlay('Session ended (' + (st.result || 'closed') + ')', 'You can close this tab.', 'abort');
          }
          return;
        }
      } catch (err) {
        // Server likely shut down after resuming
        showOverlay('Session closed', 'The automation has resumed or finished. You can close this tab.', 'done');
        return;
      }
      setTimeout(poll, 1000);
    }

    poll();
  </script>
</body>
</html>
"""


@dataclass
class _AssistState:
    title: str
    detail: str
    deadline: float
    allow_skip: bool = True
    active: bool = True
    action: str | None = None
    result: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "active": self.active,
                "title": self.title,
                "detail": self.detail,
                "allow_skip": self.allow_skip,
                "remaining_sec": max(0.0, self.deadline - time.monotonic()),
                "result": self.result,
            }

    def set_action(self, action: str) -> bool:
        with self.lock:
            if not self.active or self.action is not None:
                return False
            self.action = action
            return True

    def finish(self, result: str) -> None:
        with self.lock:
            self.active = False
            self.result = result


def _relay_tcp(client_sock: socket.socket, backend_sock: socket.socket) -> None:
    """Bidirectionally proxy bytes between client and websockify until either closes."""
    sockets = [client_sock, backend_sock]
    try:
        while True:
            readable, _, exceptional = select.select(sockets, [], sockets, 30.0)
            if exceptional:
                break
            if not readable:
                continue
            for sock in readable:
                data = sock.recv(65536)
                if not data:
                    return
                target = backend_sock if sock is client_sock else client_sock
                target.sendall(data)
    except OSError:
        return
    finally:
        for s in sockets:
            try:
                s.close()
            except OSError:
                pass


def _make_handler(state: _AssistState, novnc_root: Path, ws_port: int) -> type[BaseHTTPRequestHandler]:
    class AssistRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Silence per-request polling logs
            return

        def _send_bytes(self, code: int, body: bytes, content_type: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _proxy_websocket(self) -> None:
            try:
                backend = socket.create_connection(("127.0.0.1", ws_port), timeout=5.0)
            except OSError:
                self._send_bytes(HTTPStatus.BAD_GATEWAY, b"websockify unavailable", "text/plain")
                return

            req_lines = [f"{self.command} {self.path} {self.request_version}"]
            for key, val in self.headers.items():
                req_lines.append(f"{key}: {val}")
            raw_req = ("\r\n".join(req_lines) + "\r\n\r\n").encode("latin-1")
            try:
                backend.sendall(raw_req)
            except OSError:
                backend.close()
                self._send_bytes(HTTPStatus.BAD_GATEWAY, b"websockify handshake failed", "text/plain")
                return

            self.close_connection = True
            _relay_tcp(self.connection, backend)

        def _serve_novnc_static(self, rel_path: str) -> None:
            clean = rel_path.lstrip("/")
            if not clean:
                clean = "vnc.html"
            root_resolved = novnc_root.resolve()
            candidate = (root_resolved / clean).resolve()
            try:
                candidate.relative_to(root_resolved)
            except ValueError:
                self._send_bytes(HTTPStatus.FORBIDDEN, b"Forbidden", "text/plain")
                return
            if not candidate.is_file():
                self._send_bytes(HTTPStatus.NOT_FOUND, b"Not found", "text/plain")
                return
            mime, _ = mimetypes.guess_type(str(candidate))
            self._send_bytes(HTTPStatus.OK, candidate.read_bytes(), mime or "application/octet-stream")

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/websockify" or self.headers.get("Upgrade", "").lower() == "websocket":
                self._proxy_websocket()
                return

            if path in ("/", "/assist"):
                self._send_bytes(HTTPStatus.OK, _ASSIST_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return

            if path == "/api/status":
                body = json.dumps(state.snapshot()).encode("utf-8")
                self._send_bytes(HTTPStatus.OK, body, "application/json")
                return

            self._serve_novnc_static(path)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path != "/api/action":
                self._send_bytes(HTTPStatus.NOT_FOUND, b"Not found", "text/plain")
                return
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
                payload = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
            except Exception:
                self._send_bytes(HTTPStatus.BAD_REQUEST, b'{"error":"invalid json"}', "application/json")
                return

            action = str(payload.get("action", "")).strip().lower()
            allowed = {"retry", "abort"} | ({"skip"} if state.allow_skip else set())
            if action not in allowed:
                self._send_bytes(HTTPStatus.BAD_REQUEST, b'{"error":"invalid action"}', "application/json")
                return

            accepted = state.set_action(action)
            body = json.dumps({"ok": accepted, "action": action}).encode("utf-8")
            self._send_bytes(HTTPStatus.OK, body, "application/json")

    return AssistRequestHandler


def is_manual_assist_available(cfg: AppConfig) -> bool:
    """Return True when manual assist is enabled and display/VNC binaries exist."""
    if not cfg.manual_assist_enabled:
        return False
    if not os.environ.get("DISPLAY"):
        return False
    return bool(shutil.which("x11vnc") and shutil.which("websockify"))


def build_assist_url(cfg: AppConfig) -> str:
    """Return the user-facing URL for the manual assist control page."""
    return cfg.novnc_public_url.rstrip("/") or "http://192.168.1.2:6080"


def _terminate_proc(proc: subprocess.Popen[Any] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=3.0)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def wait_for_manual_assist(
    cfg: AppConfig,
    title: str,
    detail: str,
    allow_skip: bool = True,
    auto_detect_fn: Callable[[], bool] | None = None,
    control_port: int = _CONTROL_PORT,
    vnc_port: int = _VNC_PORT,
    ws_port: int = _INTERNAL_WS_PORT,
) -> str:
    """Start on-demand noVNC + control bar and wait for user action or timeout.

    Returns one of: "retry", "skip", "abort", "auto_resolved", "timeout", "unavailable".
    """
    if not is_manual_assist_available(cfg):
        print("[assist] Manual assist unavailable (disabled, no DISPLAY, or missing x11vnc/websockify).")
        return "unavailable"

    timeout_sec = max(1, cfg.manual_assist_timeout_minutes) * 60
    deadline = time.monotonic() + timeout_sec
    state = _AssistState(title=title, detail=detail, deadline=deadline, allow_skip=allow_skip)
    display = os.environ["DISPLAY"]

    x11vnc_proc: subprocess.Popen[Any] | None = None
    ws_proc: subprocess.Popen[Any] | None = None
    server: ThreadingHTTPServer | None = None
    server_thread: threading.Thread | None = None

    try:
        print(f"[assist] Starting x11vnc on {display} (port {vnc_port}) and websockify (127.0.0.1:{ws_port})...")
        x11vnc_proc = subprocess.Popen(
            ["x11vnc", "-display", display, "-forever", "-shared", "-nopw", "-rfbport", str(vnc_port), "-quiet"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        ws_proc = subprocess.Popen(
            ["websockify", f"127.0.0.1:{ws_port}", f"localhost:{vnc_port}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        handler_cls = _make_handler(state, _NOVNC_WEB_ROOT, ws_port)
        server = ThreadingHTTPServer(("0.0.0.0", control_port), handler_cls)
        server.daemon_threads = True
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        assist_url = build_assist_url(cfg)
        print(f"[assist] Waiting up to {cfg.manual_assist_timeout_minutes}m for manual assist at {assist_url}")

        last_auto_check = 0.0
        while time.monotonic() < deadline:
            with state.lock:
                chosen = state.action
            if chosen is not None:
                state.finish(chosen)
                print(f"[assist] User chose action: {chosen}")
                time.sleep(0.5)  # Allow UI poll to observe result
                return chosen

            now = time.monotonic()
            if auto_detect_fn is not None and (now - last_auto_check) >= 2.0:
                last_auto_check = now
                try:
                    if auto_detect_fn():
                        print("[assist] Auto-detection succeeded; resuming automation.")
                        state.finish("auto_resolved")
                        time.sleep(0.5)
                        return "auto_resolved"
                except Exception:
                    pass

            time.sleep(0.5)

        state.finish("timeout")
        print(f"[assist] Timed out after {cfg.manual_assist_timeout_minutes}m waiting for manual assist.")
        return "timeout"
    except Exception as exc:
        print(f"[assist] Error starting manual assist server: {exc}")
        state.finish("unavailable")
        return "unavailable"
    finally:
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        if server_thread is not None:
            server_thread.join(timeout=2.0)
        _terminate_proc(ws_proc)
        _terminate_proc(x11vnc_proc)
        print("[assist] Stopped manual assist VNC services.")
