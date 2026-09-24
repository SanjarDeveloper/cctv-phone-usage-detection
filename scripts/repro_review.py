"""Reproductions of the review findings on the SYNTHETIC fixture (temporary databases only).

    python scripts/repro_review.py
"""
import json
import sqlite3
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from fastapi.testclient import TestClient  # noqa: E402

from analytics_fixture import AS_OF, CAMS, build  # noqa: E402
from app import server  # noqa: E402
from app.analytics.periods import resolve  # noqa: E402
from app.analytics.queries import Access, Reports, Snapshot  # noqa: E402
from app.auth import Auth  # noqa: E402
from app.chat.provider import interpret_rules  # noqa: E402
from app.store import Store  # noqa: E402

tmp = Path(tempfile.mkdtemp())


def core():
    db = tmp / "fx.db"
    build(str(db))
    c = types.SimpleNamespace(
        cfg={"auth": {}, "episode": {"usage_s": 3.0, "pos_ttl_s": 1.2, "end_s": 6.0}, "reporting": {"timezone": "Asia/Tashkent"},
             "assistant": {"roles": ["admin", "superadmin"], "employee_report_roles": ["superadmin", "admin"],
                           "provider": {"name": "rules"}, "rate_per_minute": 1000}, "go2rtc": {}, "video": {}, "judge": {}},
        store=Store(str(db)), mgr=types.SimpleNamespace(session="s1"), tg=types.SimpleNamespace(token=""),
        cams=[types.SimpleNamespace(name=n, alerts=a, vlm=v) for n, a, v in
              (("office2", True, True), ("office3", True, True), ("office1", False, False))])
    c.health = lambda: {"status": "ok"}
    return c


print("== 1. revoked employee-report permission vs saved history")
server._core = core()
server._assistant = server._identity = None
server._auth = Auth(str(tmp / "a.db"))
server._auth.create_user("ops", "ops admin password", "admin")
server._assistant_obj().clock = lambda: AS_OF
c = TestClient(server.app, base_url="http://testserver")
c.post("/api/auth/login", json={"username": "ops", "password": "ops admin password"})
c.headers["X-CSRF-Token"] = c.get("/api/auth/me").json()["csrf"]
cid = c.post("/api/assistant/conversations").json()["id"]
a = c.post("/api/assistant/ask", json={"conversation": cid, "question": "Who used their phone most today?"}).json()
print("  while permitted:", a["headline"])
server._core.cfg["assistant"]["employee_report_roles"] = ["superadmin"]
new = c.post("/api/assistant/ask", json={"conversation": cid, "question": "Who used their phone most today?"}).json()
print("  new request after revocation:", new["notes"][:1])
hist = json.dumps(c.get(f"/api/assistant/conversations/{cid}").json())
print("  history still contains 'Alice':", "Alice" in hist)

print("== 2. latest incidents with > 50 eligible incidents")
p = tmp / "many.db"
Store(str(p))
db = sqlite3.connect(p)
base = AS_OF - 10000
rows = [(i, "office2", 1, base + i * 60, base + i * 60 + 3, base + i * 60 + 30, 30, 20.0, "vlm", f"m-{i}", "final", "s1")
        for i in range(1, 61)]
rows.append((61, "office2", 1, AS_OF - 30, AS_OF - 27, AS_OF - 26, 4, 3.0, "vlm", "m-61", "final", "s1"))   # newest, short
db.executemany("INSERT INTO events(id,camera,track_id,started_at,alert_at,ended_at,duration,active_use_s,judge,episode,"
               "use_status,session) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
db.commit()
with Snapshot(str(p), AS_OF, "s1") as s:
    r = Reports(s, Access("x", "superadmin", ("office2",), True), CAMS, "Asia/Tashkent")
    out = r.find_incidents(resolve({"kind": "today"}, AS_OF), order="latest", limit=5)
print("  latest 5 ids:", [x["key"] for x in out["rows"]], "(newest is #61)")

print("== 3. daily trend for yesterday (midnight interval)")
with Snapshot(str(tmp / "fx.db"), AS_OF, "s1") as s:
    r = Reports(s, Access("x", "superadmin", ("office2", "office3"), True), CAMS, "Asia/Tashkent")
    t = r.get_usage_trend(resolve({"kind": "yesterday"}, AS_OF), "day")
    summ = r.get_usage_summary(resolve({"kind": "yesterday"}, AS_OF))["result"]["supported_s"]
print("  trend buckets:", [(x["bucket"], x["supported_s"]) for x in t["result"]["series"]], " summary:", summ)

print("== 4. LIMIT 20000 truncation")
src = (ROOT / "app/analytics/queries.py").read_text(encoding="utf-8")
print("  LIMIT 20000 occurrences:", src.count("LIMIT 20000"), "; one-day lookback:", "lo - 86400" in src)

print("== 5. interpretation")
for q in ["What is the total time all employees used phone today?",
          "How much phone usage from 2026-09-22 to 2026-09-24?",
          "How much phone usage on office99 today?",
          "Compare iPhone and Samsung"]:
    i = interpret_rules(q, ["office2", "office3"], None)
    print(f"  {q!r} -> {i.model_dump(exclude_none=True, exclude_defaults=True)}")
