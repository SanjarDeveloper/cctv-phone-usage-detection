"""Local accounts, sessions and machine keys for the Numenor console.

Security model
--------------
* Passwords: hashlib.scrypt (OpenSSL; n=2**15, r=8, p=1, 16-byte salt), constant-time compare.
* Sessions: 32 random bytes in an HttpOnly cookie; only the SHA-256 of the token is stored, so a DB
  leak does not yield usable sessions. Revocable (logout, password reset, disable), idle + absolute expiry.
* CSRF: every session has its own random token, given to the page by /api/auth/me and required as
  the X-CSRF-Token header on every state-changing request (plus an Origin/Referer same-host check).
* Login throttling: failures per (IP) and per (username) in a sliding window -> HTTP 429.
* Roles: "viewer" (watch, review incidents), "admin" (everything except Settings: live, incidents,
  system status, reviews) and "superadmin" (also Settings, restart, bench/labelling, dataset export).
* Machine keys ("nmk_..."): hashed like sessions, read-only scope, sent as `Authorization: Bearer`.
  Created only from the CLI and shown once on the terminal - never logged.

CLI (run inside the container, interactive, nothing is echoed or logged):
    docker exec -it phonewatch-ds python3 -m app.auth create-superadmin <username>   # Settings + everything
    docker exec -it phonewatch-ds python3 -m app.auth create-admin <username>        # everything except Settings
    docker exec -it phonewatch-ds python3 -m app.auth create-user <username> [--role viewer|admin|superadmin]
    (--allow-weak-password skips the 10-character minimum; use only when the operator decides so)
    docker exec -it phonewatch-ds python3 -m app.auth reset-password <username>
    docker exec -it phonewatch-ds python3 -m app.auth disable <username> | enable <username>
    docker exec -it phonewatch-ds python3 -m app.auth list
    (non-interactive: add --password-stdin and pipe the password in; it is never an argument or logged)
    docker exec -it phonewatch-ds python3 -m app.auth revoke-sessions [<username>]
    docker exec -it phonewatch-ds python3 -m app.auth create-key <name>     # read-only machine key
    docker exec -it phonewatch-ds python3 -m app.auth revoke-key <name>
"""
from __future__ import annotations

import getpass
import hashlib
import hmac
import os
import secrets
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass

SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024, "dklen": 32}
ROLES = ("viewer", "admin", "superadmin")
MIN_PASSWORD = 10


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, **SCRYPT)
    return f"scrypt${SCRYPT['n']}${SCRYPT['r']}${SCRYPT['p']}${salt.hex()}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, dk = stored.split("$")
        if algo != "scrypt":
            return False
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p),
                             maxmem=SCRYPT["maxmem"], dklen=len(dk) // 2)
        return hmac.compare_digest(got.hex(), dk)
    except (ValueError, TypeError):
        return False


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# a fixed dummy hash so an unknown username costs the same time as a wrong password
_DUMMY = hash_password(secrets.token_hex(8))


@dataclass
class Session:
    user_id: int
    username: str
    role: str
    csrf: str
    expires: float
    sid_hash: str


class RateLimiter:
    """Sliding-window failure counter. Blocks after `limit` failures in `window_s`."""

    def __init__(self, limit: int = 5, window_s: float = 300.0):
        self.limit, self.window_s = limit, window_s
        self._f: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def blocked_for(self, key: str, now: float | None = None) -> float:
        now = now or time.time()
        with self._lock:
            ts = [t for t in self._f.get(key, []) if now - t < self.window_s]
            self._f[key] = ts
            if len(ts) >= self.limit:
                return round(self.window_s - (now - ts[0]), 1)
            return 0.0

    def fail(self, key: str, now: float | None = None):
        with self._lock:
            self._f.setdefault(key, []).append(now or time.time())

    def reset(self, key: str):
        with self._lock:
            self._f.pop(key, None)


class Auth:
    def __init__(self, path: str, idle_s: float = 12 * 3600, absolute_s: float = 7 * 86400):
        self.idle_s, self.absolute_s = idle_s, absolute_s
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL COLLATE NOCASE,
            pw TEXT NOT NULL, role TEXT NOT NULL, disabled INTEGER NOT NULL DEFAULT 0,
            created REAL NOT NULL, pw_changed REAL NOT NULL, last_login REAL);
        CREATE TABLE IF NOT EXISTS sessions (
            sid_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL, csrf TEXT NOT NULL,
            created REAL NOT NULL, last_seen REAL NOT NULL, expires REAL NOT NULL,
            ip TEXT, ua TEXT, revoked INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS api_keys (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL, key_hash TEXT NOT NULL,
            scope TEXT NOT NULL DEFAULT 'read', created REAL NOT NULL, last_used REAL, revoked INTEGER NOT NULL DEFAULT 0);
        """)
        self.db.commit()
        self.login_ip = RateLimiter(10, 300)
        self.login_user = RateLimiter(5, 300)

    # ------------------------------------------------------------------ users
    def user_count(self) -> int:
        with self._lock:
            return self.db.execute("SELECT COUNT(*) FROM users WHERE disabled=0").fetchone()[0]

    def create_user(self, username: str, password: str, role: str = "viewer", allow_weak: bool = False) -> int:
        username = username.strip()
        if not username or len(username) > 64 or not all(c.isalnum() or c in "._-@" for c in username):
            raise ValueError("username: 1-64 characters, letters, digits and . _ - @")
        if role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}")
        if not allow_weak:
            self._check_password(password)
        now = time.time()
        with self._lock:
            cur = self.db.execute("INSERT INTO users(username, pw, role, created, pw_changed) VALUES (?,?,?,?,?)",
                                  (username, hash_password(password), role, now, now))
            self.db.commit()
            return cur.lastrowid

    @staticmethod
    def _check_password(pw: str):
        if len(pw) < MIN_PASSWORD:
            raise ValueError(f"password must be at least {MIN_PASSWORD} characters")

    def set_password(self, username: str, password: str, allow_weak: bool = False):
        if not allow_weak:
            self._check_password(password)
        with self._lock:
            r = self.db.execute("UPDATE users SET pw=?, pw_changed=? WHERE username=?",
                                (hash_password(password), time.time(), username))
            if not r.rowcount:
                raise KeyError(username)
            self.db.execute("UPDATE sessions SET revoked=1 WHERE user_id=(SELECT id FROM users WHERE username=?)",
                            (username,))
            self.db.commit()

    def set_disabled(self, username: str, disabled: bool):
        with self._lock:
            r = self.db.execute("UPDATE users SET disabled=? WHERE username=?", (int(disabled), username))
            if not r.rowcount:
                raise KeyError(username)
            if disabled:
                self.db.execute("UPDATE sessions SET revoked=1 WHERE user_id=(SELECT id FROM users WHERE username=?)",
                                (username,))
            self.db.commit()

    def users(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute(
                "SELECT username, role, disabled, created, last_login FROM users ORDER BY username")]

    # ------------------------------------------------------------------ login / sessions
    def login(self, username: str, password: str, ip: str = "", ua: str = "") -> tuple[str | None, str]:
        """-> (session token | None, reason). reason: ok | throttled:<s> | invalid"""
        uname = (username or "").strip().lower()
        wait = max(self.login_ip.blocked_for(ip), self.login_user.blocked_for(uname))
        if wait:
            return None, f"throttled:{wait}"
        with self._lock:
            u = self.db.execute("SELECT * FROM users WHERE username=?", (uname,)).fetchone()
        ok = verify_password(password or "", u["pw"] if u else _DUMMY) and u is not None and not u["disabled"]
        if not ok:
            self.login_ip.fail(ip)
            self.login_user.fail(uname)
            return None, "invalid"
        self.login_user.reset(uname)
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock:
            self.db.execute("INSERT INTO sessions(sid_hash, user_id, csrf, created, last_seen, expires, ip, ua) "
                            "VALUES (?,?,?,?,?,?,?,?)", (_sha(token), u["id"], secrets.token_urlsafe(24), now, now,
                                                         now + self.absolute_s, ip[:64], ua[:200]))
            self.db.execute("UPDATE users SET last_login=? WHERE id=?", (now, u["id"]))
            self.db.execute("DELETE FROM sessions WHERE expires < ? OR (revoked=1 AND last_seen < ?)",
                            (now, now - 86400))
            self.db.commit()
        return token, "ok"

    def session(self, token: str | None, touch: bool = True) -> Session | None:
        if not token:
            return None
        h = _sha(token)
        now = time.time()
        with self._lock:
            r = self.db.execute("SELECT s.*, u.username, u.role, u.disabled FROM sessions s JOIN users u "
                                "ON u.id=s.user_id WHERE s.sid_hash=?", (h,)).fetchone()
            if (r is None or r["revoked"] or r["disabled"] or now > r["expires"]
                    or now - r["last_seen"] > self.idle_s):
                return None
            if touch and now - r["last_seen"] > 60:
                self.db.execute("UPDATE sessions SET last_seen=? WHERE sid_hash=?", (now, h))
                self.db.commit()
        return Session(r["user_id"], r["username"], r["role"], r["csrf"], r["expires"], h)

    def logout(self, token: str | None):
        if token:
            with self._lock:
                self.db.execute("UPDATE sessions SET revoked=1 WHERE sid_hash=?", (_sha(token),))
                self.db.commit()

    def revoke_sessions(self, username: str | None = None) -> int:
        with self._lock:
            if username:
                n = self.db.execute("UPDATE sessions SET revoked=1 WHERE user_id=(SELECT id FROM users "
                                    "WHERE username=?)", (username,)).rowcount
            else:
                n = self.db.execute("UPDATE sessions SET revoked=1").rowcount
            self.db.commit()
            return n

    # ------------------------------------------------------------------ machine keys
    def create_key(self, name: str) -> str:
        key = "nmk_" + secrets.token_urlsafe(32)
        with self._lock:
            self.db.execute("INSERT INTO api_keys(name, key_hash, created) VALUES (?,?,?)", (name, _sha(key), time.time()))
            self.db.commit()
        return key

    def revoke_key(self, name: str) -> bool:
        with self._lock:
            n = self.db.execute("UPDATE api_keys SET revoked=1 WHERE name=?", (name,)).rowcount
            self.db.commit()
            return bool(n)

    def key(self, bearer: str | None) -> str | None:
        """-> key name if valid (scope read), else None."""
        if not bearer or not bearer.startswith("nmk_"):
            return None
        with self._lock:
            r = self.db.execute("SELECT name FROM api_keys WHERE key_hash=? AND revoked=0", (_sha(bearer),)).fetchone()
            if r:
                self.db.execute("UPDATE api_keys SET last_used=? WHERE name=?", (time.time(), r["name"]))
                self.db.commit()
        return r["name"] if r else None


# ---------------------------------------------------------------------- CLI
def _ask_password(from_stdin: bool = False, allow_weak: bool = False) -> str:
    if from_stdin:                               # automation: `printf '%s' "$PW" | ... --password-stdin`
        pw = sys.stdin.readline().rstrip("\r\n")
        if not pw:
            raise ValueError("empty password")
        if not allow_weak:
            Auth._check_password(pw)
        return pw
    for _ in range(3):
        a = getpass.getpass("New password (min %d chars, not echoed): " % MIN_PASSWORD)
        b = getpass.getpass("Repeat: ")
        if a != b:
            print("Passwords differ, try again.")
            continue
        try:
            Auth._check_password(a)
            return a
        except ValueError as e:
            print(e)
    sys.exit("Aborted.")


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="python3 -m app.auth", description="Numenor account administration")
    ap.add_argument("--db", default=os.environ.get("PW_AUTH_DB", "data/auth.db"))
    ap.add_argument("--password-stdin", action="store_true", help="read the new password from stdin (no prompt, no echo)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("create-admin", "create-superadmin", "reset-password", "disable", "enable"):
        sub.add_parser(c).add_argument("username")
    cu = sub.add_parser("create-user")
    cu.add_argument("username")
    cu.add_argument("--role", choices=ROLES, default="viewer")
    sub.add_parser("list")
    rs = sub.add_parser("revoke-sessions")
    rs.add_argument("username", nargs="?")
    for c in ("create-key", "revoke-key"):
        sub.add_parser(c).add_argument("name")
    argv = list(sys.argv[1:] if argv is None else argv)
    flags = {"--password-stdin", "--allow-weak-password"}      # accepted before or after the subcommand
    a = ap.parse_args([x for x in argv if x not in flags])
    a.password_stdin = "--password-stdin" in argv
    a.allow_weak = "--allow-weak-password" in argv          # explicit operator decision; logged below
    auth = Auth(a.db)
    try:
        if a.cmd in ("create-admin", "create-superadmin", "create-user"):
            role = {"create-admin": "admin", "create-superadmin": "superadmin"}.get(a.cmd, getattr(a, "role", "viewer"))
            auth.create_user(a.username, _ask_password(a.password_stdin, a.allow_weak), role, allow_weak=a.allow_weak)
            print(f"Created {role} '{a.username}'." + (" WARNING: password policy bypassed." if a.allow_weak else ""))
        elif a.cmd == "reset-password":
            auth.set_password(a.username, _ask_password(a.password_stdin, a.allow_weak), allow_weak=a.allow_weak)
            print(f"Password changed; all sessions of '{a.username}' were signed out.")
        elif a.cmd in ("disable", "enable"):
            auth.set_disabled(a.username, a.cmd == "disable")
            print(f"'{a.username}' {a.cmd}d.")
        elif a.cmd == "list":
            for u in auth.users():
                print(f"{u['username']:24s} {u['role']:7s} {'DISABLED' if u['disabled'] else 'active':8s} "
                      f"last login: {time.strftime('%Y-%m-%d %H:%M', time.localtime(u['last_login'])) if u['last_login'] else '-'}")
        elif a.cmd == "revoke-sessions":
            print(f"Revoked {auth.revoke_sessions(a.username)} session(s).")
        elif a.cmd == "create-key":
            k = auth.create_key(a.name)
            print("Read-only API key (shown ONCE, store it in the client's secret store):", file=sys.stderr)
            print(k)
        elif a.cmd == "revoke-key":
            print("Revoked." if auth.revoke_key(a.name) else "No such key.")
    except (ValueError, KeyError, sqlite3.IntegrityError) as e:
        sys.exit(f"Error: {e}")


if __name__ == "__main__":
    main()
