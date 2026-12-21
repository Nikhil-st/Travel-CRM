"""Login, password hashing (scrypt) and signed session cookies."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any

from fastapi import HTTPException, Request

from .config import settings
from .db import Database

COOKIE = "tdcrm_session"
SESSION_TTL = 12 * 3600
DEMO_EMAIL = "demo@tripdesk.demo"
DEMO_PASSWORD = "demo1234"


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        _, s, h = stored.split("$")
        dk = hashlib.scrypt(password.encode(), salt=base64.b64decode(s), n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(dk, base64.b64decode(h))
    except (ValueError, TypeError):
        return False


def _sign(data: bytes) -> str:
    return base64.urlsafe_b64encode(hmac.new(settings.session_secret.encode(), data, hashlib.sha256).digest()).decode()


def make_session(user: dict) -> str:
    body = base64.urlsafe_b64encode(
        json.dumps({"uid": user["id"], "role": user["role"], "exp": int(time.time()) + SESSION_TTL}).encode()
    ).decode()
    return f"{body}.{_sign(body.encode())}"


def read_session(token: str | None) -> dict | None:
    if not token or "." not in token:
        return None
    body, sig = token.rsplit(".", 1)
    if not hmac.compare_digest(sig, _sign(body.encode())):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(body))
    except ValueError:
        return None
    return data if data.get("exp", 0) > time.time() else None


def ensure_users(db: Database) -> None:
    if settings.admin_password:
        row = db.one("SELECT id FROM users WHERE email=%s", (settings.admin_email,))
        if row:
            db.execute(
                "UPDATE users SET password_hash=%s WHERE id=%s", (hash_password(settings.admin_password), row["id"])
            )
        else:
            db.execute(
                "INSERT INTO users (email, name, role, password_hash) VALUES (%s,'Administrator','admin',%s)",
                (settings.admin_email, hash_password(settings.admin_password)),
            )
    if settings.demo_login and not db.one("SELECT id FROM users WHERE email=%s", (DEMO_EMAIL,)):
        db.execute(
            "INSERT INTO users (email, name, role, password_hash) VALUES (%s,'Demo Manager','demo',%s)",
            (DEMO_EMAIL, hash_password(DEMO_PASSWORD)),
        )
    if not settings.demo_login:
        db.execute("DELETE FROM users WHERE email=%s", (DEMO_EMAIL,))


def current_user(request: Request) -> dict[str, Any]:
    data = read_session(request.cookies.get(COOKIE))
    if not data:
        raise HTTPException(401, "Please sign in")
    user = request.app.state.db.one("SELECT id, email, name, role FROM users WHERE id=%s", (data["uid"],))
    if not user:
        raise HTTPException(401, "Please sign in")
    return user


def automation_auth(request: Request) -> None:
    key = request.headers.get("x-automation-key", "")
    if not hmac.compare_digest(key, settings.automation_key):
        raise HTTPException(401, "Invalid automation key")
