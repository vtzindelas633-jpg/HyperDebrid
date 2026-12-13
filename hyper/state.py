import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException

GiB = 1024**3


def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


def credential(root, name):
    value = os.getenv(name)
    if value:
        if len(value) < 32:
            raise RuntimeError(f"{name} deve ter pelo menos 32 caracteres")
        return value
    path = root / name
    if not path.exists():
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(secrets.token_urlsafe(36))
    value = path.read_text().strip()
    if len(value) < 32:
        raise RuntimeError(f"Credencial persistida inválida em {name}")
    return value


def endpoint(url):
    p = urlsplit(url)
    if (
        p.scheme not in ("https", "http")
        or not p.hostname
        or p.username
        or p.password
        or p.query
        or p.fragment
    ):
        raise ValueError("URL inválida no ambiente")
    return url.rstrip("/")


class State:
    def __init__(self):
        self.root = Path(os.getenv("DATA_DIR", "data")).resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.admin = digest(credential(self.root, "ADMIN_KEY"))
        self.secret = credential(self.root, "SIGNING_KEY").encode()
        self.url = endpoint(os.getenv("PUBLIC_URL", "http://localhost:3000"))
        self.providers = [
            endpoint(x.strip())
            for x in os.getenv("COMET_URLS", "http://comet:8000").split(",")
            if x.strip()
        ]
        self.db = sqlite3.connect(self.root / "state.sqlite", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.sql = self.db.execute
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS users(uid TEXT PRIMARY KEY, name TEXT, hash TEXT UNIQUE, profile TEXT);
            CREATE TABLE IF NOT EXISTS jobs(hash TEXT PRIMARY KEY, added INTEGER, last INTEGER, info BLOB);
            CREATE TABLE IF NOT EXISTS owners(hash TEXT, uid TEXT, PRIMARY KEY(hash,uid));
            CREATE TABLE IF NOT EXISTS tickets(id TEXT PRIMARY KEY, uid TEXT, expiry INTEGER, choices TEXT, selected TEXT);
            CREATE INDEX IF NOT EXISTS tickets_expiry ON tickets(expiry);
            CREATE TABLE IF NOT EXISTS history(ts INTEGER, uid TEXT, name TEXT, hash TEXT, bytes INTEGER, failed INTEGER);
            CREATE TABLE IF NOT EXISTS provider_settings(id INTEGER PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY, value TEXT);
        """)
        row = self.sql("SELECT value FROM settings WHERE id=1").fetchone()
        self.options = (
            json.loads(row[0])
            if row
            else dict(
                quota=int(os.getenv("CACHE_GB", "100")),
                days=14,
                ttl=120,
                timeout=12,
                enabled=list(range(len(self.providers))),
            )
        )
        self.events = []

    def event(self, msg):
        self.events.insert(0, dict(time=int(time.time()), message=msg))
        del self.events[80:]

    def user(self, key):
        row = self.sql(
            "SELECT uid,profile FROM users WHERE hash=?", (digest(key),)
        ).fetchone()
        if not row:
            raise HTTPException(401, "Chave inválida ou revogada")
        return row

    def ticket(self, uid, choices):
        tid = secrets.token_urlsafe(18)
        expiry = int(time.time()) + int(os.getenv("LINK_TTL", "21600"))
        self.sql(
            "INSERT INTO tickets VALUES(?,?,?,?,NULL)",
            (tid, uid, expiry, json.dumps(choices)),
        )
        signature = hmac.digest(self.secret, tid.encode(), "sha256").hex()
        return f"{self.url}/play/{tid}/{signature}"

    def verify(self, tid, sig):
        if not hmac.compare_digest(
            hmac.digest(self.secret, tid.encode(), "sha256").hex().encode(),
            sig.encode(),
        ):
            raise HTTPException(403, "Assinatura inválida")
        row = self.sql(
            "SELECT tickets.* FROM tickets JOIN users USING(uid) WHERE id=? AND expiry>?",
            (tid, time.time()),
        ).fetchone()
        if not row:
            raise HTTPException(403, "Link expirado ou revogado")
        return row

    def prune(self):
        self.sql("DELETE FROM tickets WHERE expiry<=?", (time.time(),))
        self.sql(
            "DELETE FROM history WHERE rowid NOT IN (SELECT rowid FROM history ORDER BY rowid DESC LIMIT 1000)"
        )
