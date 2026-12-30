from __future__ import annotations

import html
import os
import socket
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional


def get_lan_ip() -> str:
    """Best-effort detection of CardputerZero's primary LAN IP."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


class LogExportServer:
    """Temporary lightweight HTTP server to download ZeroConsole logs/backups over LAN."""

    def __init__(self, log_dir: str, port: int = 8080) -> None:
        self.log_dir = os.path.abspath(log_dir)
        self.port = port
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.running = False
        self.url = ""
        self.last_error = ""

    def start(self) -> bool:
        if self.running:
            return True
        os.makedirs(self.log_dir, exist_ok=True)
        log_dir = self.log_dir

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:  # noqa: A002
                pass

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                path = urllib.parse.unquote(parsed.path)
                if path in ("/", "/index.html"):
                    self._send_index()
                    return
                if path.startswith("/dl/"):
                    fname = os.path.basename(path[4:])
                    full = os.path.abspath(os.path.join(log_dir, fname))
                    if not full.startswith(log_dir + os.sep) or not os.path.isfile(full):
                        self.send_error(404, "File not found")
                        return
                    with open(full, "rb") as f:
                        data = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self.send_error(404, "Not found")

            def _send_index(self) -> None:
                try:
                    files = [
                        fn
                        for fn in sorted(os.listdir(log_dir), reverse=True)
                        if os.path.isfile(os.path.join(log_dir, fn))
                    ]
                except Exception:
                    files = []
                rows = []
                for fn in files:
                    sz = os.path.getsize(os.path.join(log_dir, fn))
                    safe = html.escape(fn)
                    href = urllib.parse.quote(fn)
                    rows.append(
                        f'<tr><td><a href="/dl/{href}">{safe}</a></td>'
                        f'<td class="sz">{sz:,} B</td></tr>'
                    )
                body_rows = (
                    "\n".join(rows)
                    if rows
                    else '<tr><td colspan="2" class="empty">暂无日志或配置备份文件</td></tr>'
                )
                doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ZeroConsole 日志导出</title>
<style>
body{{background:#0d1117;color:#e6edf3;font-family:system-ui,monospace;margin:0;padding:24px}}
.card{{max-width:720px;margin:0 auto;background:#161b22;border:1px solid #30363d;border-radius:10px;padding:18px}}
h1{{margin:0 0 8px;font-size:20px;color:#58a6ff}}
p{{margin:0 0 16px;color:#8b949e;font-size:13px}}
table{{width:100%;border-collapse:collapse}}
td{{padding:9px 8px;border-top:1px solid #21262d;font-size:14px}}
a{{color:#58a6ff;text-decoration:none;word-break:break-all}}
a:hover{{text-decoration:underline}}
.sz{{text-align:right;color:#8b949e;white-space:nowrap}}
.empty{{text-align:center;color:#8b949e;padding:24px}}
</style>
</head>
<body>
<div class="card">
<h1>ZeroConsole 日志 / 配置备份</h1>
<p>点击文件名即可下载。下载完成后可在 CardputerZero 上按 ESC 关闭本服务。</p>
<table>{body_rows}</table>
</div>
</body>
</html>"""
                data = doc.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        # Try default port, fall back to a nearby port if busy
        server = None
        bound_port = self.port
        for p in (self.port, self.port + 1, self.port + 2, 0):
            try:
                server = ThreadingHTTPServer(("0.0.0.0", p), Handler)
                bound_port = server.server_address[1]
                break
            except OSError as exc:
                self.last_error = str(exc)
        if server is None:
            return False

        self._server = server
        self.port = bound_port
        self.url = f"http://{get_lan_ip()}:{bound_port}"
        self.running = True
        self._thread = threading.Thread(target=server.serve_forever, daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self.running = False
        srv = self._server
        self._server = None
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=0.6)
        self._thread = None
