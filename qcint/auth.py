"""Password hashing, sessions, role permissions."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from datetime import timedelta

from .db import Database
from .timeutil import now_iso, now_utc, parse_iso, to_iso

MIN_PASSWORD_LENGTH = 10
ROLES = ("viewer", "technologist", "supervisor", "admin")

PERMISSIONS = {
    "viewer": {"read"},
    "technologist": {"read", "review", "ack", "manual_entry"},
    "supervisor": {"read", "review", "ack", "manual_entry", "exclude", "configure_qc"},
    "admin": {"read", "review", "ack", "manual_entry", "exclude", "configure_qc", "admin"},
}

_N, _R, _P = 2**14, 8, 1


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, dk = stored.split("$")
        if scheme != "scrypt":
            return False
        calc = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(calc, bytes.fromhex(dk))
    except (ValueError, TypeError):
        return False


_DUMMY_HASH = hash_password("not-a-real-password")


def check_password_policy(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class AuthError(Exception):
    pass


def login(db: Database, username: str, password: str, session_hours: int, max_failed: int, lockout_min: int) -> tuple[str, dict]:
    """Return (session_token, user). Raises AuthError on any failure (generic message)."""
    user = db.one("SELECT * FROM users WHERE username = ?", (username,))
    if not user:
        verify_password(password, _DUMMY_HASH)  # equalise timing
        raise AuthError("invalid username or password")
    if user["locked_until"] and parse_iso(user["locked_until"]) > now_utc():
        raise AuthError("account temporarily locked; try again later")
    if not user["active"] or not verify_password(password, user["password_hash"]):
        failed = user["failed_logins"] + 1
        locked = None
        if failed >= max_failed:
            locked = to_iso(now_utc() + timedelta(minutes=lockout_min))
            failed = 0
        db.execute("UPDATE users SET failed_logins=?, locked_until=? WHERE id=?", (failed, locked, user["id"]))
        raise AuthError("invalid username or password")
    db.execute("UPDATE users SET failed_logins=0, locked_until=NULL WHERE id=?", (user["id"],))
    token = secrets.token_urlsafe(32)
    db.execute(
        "INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (?,?,?,?)",
        (_hash_token(token), user["id"], now_iso(), to_iso(now_utc() + timedelta(hours=session_hours))),
    )
    return token, user


def user_for_token(db: Database, token: str | None) -> dict | None:
    if not token:
        return None
    row = db.one(
        "SELECT u.*, s.expires_at FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?",
        (_hash_token(token),),
    )
    if not row or not row["active"]:
        return None
    if parse_iso(row["expires_at"]) <= now_utc():
        db.execute("DELETE FROM sessions WHERE token_hash = ?", (_hash_token(token),))
        return None
    return row


def logout(db: Database, token: str | None) -> None:
    if token:
        db.execute("DELETE FROM sessions WHERE token_hash = ?", (_hash_token(token),))


def revoke_user_sessions(db: Database, user_id: int) -> None:
    db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))


def create_user(db: Database, username: str, password: str, role: str, full_name: str = "") -> int:
    if role not in ROLES:
        raise ValueError("invalid role")
    if not username or len(username) > 64:
        raise ValueError("invalid username")
    check_password_policy(password)
    cur = db.execute(
        "INSERT INTO users (username, full_name, password_hash, role, created_at) VALUES (?,?,?,?,?)",
        (username, full_name, hash_password(password), role, now_iso()),
    )
    return int(cur.lastrowid)


def public_user(user: dict) -> dict:
    return {
        "id": user["id"],
        "username": user["username"],
        "full_name": user["full_name"],
        "role": user["role"],
        "active": bool(user["active"]),
        "permissions": sorted(PERMISSIONS[user["role"]]),
    }
