"""Sharing the page with colleagues on the same Wi-Fi: ./venv/bin/python server.py --share

Without --share the page answers only on this computer (as before). With --share it also answers on the office
network, behind a password. This computer itself never needs the password.

The password is made once and kept in data/share.json (only this user can read it); server.py prints it at the start.
Delete that file to get a new password. Logins last until the server stops or 12 hours.
Not for the internet: plain http, one shared password.
"""

import hmac
import html
import json
import os
import secrets
import socket
import threading
import time
from pathlib import Path

SESSION_HOURS = 12
MAX_TRIES = 5          # wrong passwords per address in TRIES_WINDOW seconds
TRIES_WINDOW = 300
COOKIE = "console_login"
WORDS = ["mango", "river", "tiger", "lotus", "pepper", "cloud", "silver", "monsoon", "falcon", "garden", "copper",
         "rocket", "candle", "maple", "harbor", "violet", "jungle", "planet", "saffron", "ginger", "pebble", "meadow"]


def lan_ips() -> list[str]:
    """This computer's addresses on the office network (not 127.x)."""
    found = []
    try:  # no packet is sent: this only asks which network card would be used
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        found.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        found += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    return [ip for ip in dict.fromkeys(found) if not ip.startswith("127.")]


def password(path: Path) -> str:
    """The shared password, made once (e.g. "mango-tiger-4821")."""
    if path.exists():
        return json.loads(path.read_text("utf-8"))["password"]
    word = secrets.SystemRandom().sample(WORDS, 2)
    value = f"{word[0]}-{word[1]}-{secrets.randbelow(9000) + 1000}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"password": value}), "utf-8")
    os.chmod(path, 0o600)
    return value


class Gate:
    """Who may open the page."""

    def __init__(self, secret: str | None, hosts: set[str], own_ips: set[str] = frozenset()):
        self.secret = secret            # None: not shared, only this computer
        self.hosts = {"localhost", "127.0.0.1", *(h.lower() for h in hosts)}
        self.own_ips = set(own_ips)     # this computer's own network addresses: no password either
        self.sessions: dict[str, float] = {}
        self.tries: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def host_ok(self, host_header: str) -> bool:
        """Stops other websites from reaching the page through a made-up name (DNS rebinding)."""
        host = (host_header or "").rsplit(":", 1)[0].strip("[]").lower()
        return host in self.hosts

    def is_local(self, client_ip: str) -> bool:
        return client_ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1") or client_ip in self.own_ips

    def logged_in(self, cookie_header: str) -> bool:
        token = next((part.split("=", 1)[1] for part in (cookie_header or "").split(";")
                      if part.strip().startswith(COOKIE + "=")), None)
        with self.lock:
            until = self.sessions.get((token or "").strip())
            return bool(until and until > time.time())

    def allowed(self, client_ip: str, cookie_header: str) -> bool:
        return self.is_local(client_ip) or (self.secret is not None and self.logged_in(cookie_header))

    def login(self, client_ip: str, typed: str) -> str | None:
        """A new session token, or None (wrong password or too many tries). Raises ValueError when blocked."""
        now = time.time()
        with self.lock:
            recent = [t for t in self.tries.get(client_ip, []) if now - t < TRIES_WINDOW]
            if len(recent) >= MAX_TRIES:
                raise ValueError("Too many wrong passwords. Wait 5 minutes.")
            if self.secret is None or not hmac.compare_digest(typed.strip().lower().encode(), self.secret.encode()):
                self.tries[client_ip] = recent + [now]
                return None
            self.tries.pop(client_ip, None)
            token = secrets.token_urlsafe(24)
            self.sessions[token] = now + SESSION_HOURS * 3600
            return token

    def cookie(self, token: str) -> str:
        return f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_HOURS * 3600}"


LOGIN_PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Agent Console - sign in</title><style>body{{font:16px system-ui;background:#f4f5f7;display:grid;place-items:center;min-height:100vh;margin:0}}
form{{background:#fff;padding:28px;border-radius:14px;box-shadow:0 4px 20px #0001;width:300px;display:grid;gap:12px}}
input,button{{font:inherit;padding:10px;border-radius:8px;border:1px solid #ccd}}button{{background:#4f46e5;color:#fff;border:0;cursor:pointer}}
.bad{{color:#b91c1c;font-size:14px}}.muted{{color:#667;font-size:13px}}</style></head><body>
<form method="post" action="/login"><b>💬 Agent Console</b><span class="muted">{company}</span>{problem}
<input type="password" name="password" placeholder="Password" autofocus autocomplete="current-password">
<button>Open</button><span class="muted">Ask the owner for the password.</span></form></body></html>"""


def login_page(company: str, problem: str = "") -> bytes:
    return LOGIN_PAGE.format(company=html.escape(company),
                             problem=f'<span class="bad">{html.escape(problem)}</span>' if problem else "").encode()
