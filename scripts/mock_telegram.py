"""Local stand-in for the Telegram Bot API, for isolated tests (TELEGRAM_API_BASE=http://127.0.0.1:8099).

Records every sendPhoto / sendMessage to a JSON-lines file and answers like Telegram. Optional
fault injection per chat: MOCK_FAIL="<chat_id>:<status>[:<retry_after>]" (comma separated), e.g.
"2:429:3" makes chat 2 get HTTP 429 with retry_after=3 on its first attempt of every message.
Nothing leaves the machine. Binds to 127.0.0.1 only.
"""
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = os.environ.get("MOCK_LOG", "mock_telegram.jsonl")
FAIL = {}
for part in filter(None, os.environ.get("MOCK_FAIL", "").split(",")):
    chat, status, *ra = part.split(":")
    FAIL[chat] = (int(status), int(ra[0]) if ra else None)
seen: dict = {}
msg_id = [0]


def _form(handler) -> dict:
    n = int(handler.headers.get("Content-Length") or 0)
    body = handler.rfile.read(n)
    ctype = handler.headers.get("Content-Type", "")
    out = {}
    if "multipart" in ctype:
        for chunk in body.split(b"Content-Disposition: form-data; name=\"")[1:]:
            name = chunk.split(b"\"", 1)[0].decode()
            if name == "photo":
                out["photo_bytes"] = len(chunk)
                continue
            val = chunk.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0]
            out[name] = val.decode(errors="replace")
    else:
        from urllib.parse import parse_qs
        out = {k: v[0] for k, v in parse_qs(body.decode()).items()}
    return out


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _reply(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if "/getUpdates" in self.path:
            time.sleep(25)
            return self._reply(200, {"ok": True, "result": []})
        self._reply(404, {"ok": False, "description": "not found"})

    def do_POST(self):
        method = self.path.rsplit("/", 1)[-1]
        f = _form(self)
        chat = f.get("chat_id", "")
        key = (chat, f.get("caption", f.get("text", ""))[:60])
        attempt = seen[key] = seen.get(key, 0) + 1
        rec = {"t": time.time(), "method": method, "chat_id": chat, "attempt": attempt,
               "text": (f.get("caption") or f.get("text") or "")[:120], "photo_bytes": f.get("photo_bytes")}
        if chat in FAIL and attempt == 1 and method in ("sendPhoto", "sendMessage"):
            status, ra = FAIL[chat]
            rec["result"] = status
            open(LOG, "a").write(json.dumps(rec) + "\n")
            return self._reply(status, {"ok": False, "error_code": status, "description": "mock failure",
                                        **({"parameters": {"retry_after": ra}} if ra else {})})
        msg_id[0] += 1
        rec["result"] = 200
        open(LOG, "a").write(json.dumps(rec) + "\n")
        self._reply(200, {"ok": True, "result": {"message_id": msg_id[0]}})


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
