#!/usr/bin/env python3
"""Numenor ERP (:8030) and MES (:8040) Coming Soon Portals Server.
Multithreaded HTTP server with keep-alive and HEAD support.
"""
import http.server
import os
import threading
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
UI_DIR = BASE_DIR / "ui"
STATIC_DIR = UI_DIR / "static"


class PortalHandler(http.server.SimpleHTTPRequestHandler):
    portal_type = "erp"  # "erp" or "mes"
    def _get_response_data(self):
        try:
            # Serve static assets (/static/...)
            if self.path.startswith("/static/"):
                rel_path = self.path[len("/static/"):].split("?")[0]
                file_path = STATIC_DIR / rel_path
                if file_path.is_file():
                    content = file_path.read_bytes()
                    mime = "text/plain"
                    if file_path.suffix == ".css":
                        mime = "text/css; charset=utf-8"
                    elif file_path.suffix in (".jpg", ".jpeg"):
                        mime = "image/jpeg"
                    elif file_path.suffix == ".png":
                        mime = "image/png"
                    elif file_path.suffix == ".svg":
                        mime = "image/svg+xml"
                    elif file_path.suffix == ".js":
                        mime = "text/javascript; charset=utf-8"
                    return 200, mime, content, "public, max-age=86400"

            # Serve respective HTML (Numenor ERP Employee Kiosk or MES)
            template_name = "erp.html" if self.portal_type == "erp" else "coming_soon_mes.html"
            html_file = UI_DIR / template_name
            if html_file.is_file():
                content = html_file.read_bytes()
                return 200, "text/html; charset=utf-8", content, "no-cache"
        except Exception as e:
            return 503, "text/plain; charset=utf-8", b"Storage temporarily unavailable. Please retry in a few seconds.", "no-cache"

        return 404, "text/plain", b"Not Found", "no-cache"

    def do_HEAD(self):
        status, mime, content, cache = self._get_response_data()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", cache)
        self.send_header("Connection", "close")
        self.end_headers()

    def do_GET(self):
        status, mime, content, cache = self._get_response_data()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", cache)
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, format, *args):
        # Silence verbose logs or keep minimal
        pass


class ERPHandler(PortalHandler):
    portal_type = "erp"


class MESHandler(PortalHandler):
    portal_type = "mes"


def run_server(handler_cls, port):
    server = http.server.ThreadingHTTPServer(("0.0.0.0", port), handler_cls)
    server.daemon_threads = True
    print(f"[{handler_cls.portal_type.upper()}] Multithreaded server listening on port {port}...")
    server.serve_forever()


if __name__ == "__main__":
    t_erp = threading.Thread(target=run_server, args=(ERPHandler, 8030), daemon=True)
    t_mes = threading.Thread(target=run_server, args=(MESHandler, 8040), daemon=True)

    t_erp.start()
    t_mes.start()

    t_erp.join()
    t_mes.join()
