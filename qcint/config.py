"""Runtime configuration, read from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass


def _bool(name: str, default: bool) -> bool:
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    db_path: str = "data/qcint.db"
    web_host: str = "127.0.0.1"        # web UI / API bind address
    web_port: int = 8080
    listen_host: str = "0.0.0.0"       # bind address for instrument listeners
    secure_cookies: bool = False       # set True when served over HTTPS
    session_hours: int = 12
    run_window_minutes: int = 60       # results this close together count as one run
    max_failed_logins: int = 5
    lockout_minutes: int = 5
    start_listeners: bool = True


def load() -> Settings:
    s = Settings()
    s.db_path = os.environ.get("QCINT_DB", s.db_path)
    s.web_host = os.environ.get("QCINT_WEB_HOST", s.web_host)
    s.web_port = int(os.environ.get("QCINT_WEB_PORT", s.web_port))
    s.listen_host = os.environ.get("QCINT_LISTEN_HOST", s.listen_host)
    s.secure_cookies = _bool("QCINT_SECURE_COOKIES", s.secure_cookies)
    s.session_hours = int(os.environ.get("QCINT_SESSION_HOURS", s.session_hours))
    s.run_window_minutes = int(os.environ.get("QCINT_RUN_WINDOW_MIN", s.run_window_minutes))
    return s
