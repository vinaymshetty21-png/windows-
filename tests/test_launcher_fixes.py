"""Regression tests for the one-click launcher, password reset and port-conflict reporting."""
import asyncio
import os
import socket
import sqlite3
import sys

import pytest

from qcint import __main__ as cli
from qcint import audit, auth
from qcint.db import Database
from qcint.listeners import ListenerManager
from qcint.service import QCService


class _Args:
    user = "admin"


def test_reset_password_unlocks_account_and_signs_out(tmp_path, monkeypatch):
    path = str(tmp_path / "t.db")
    monkeypatch.setenv("QCINT_DB", path)
    monkeypatch.setenv("QCINT_NEW_PASSWORD", "brand-new-password-1")
    db = Database(path)
    auth.create_user(db, "admin", "old-password-123", "admin")
    for _ in range(5):                                   # lock the account
        with pytest.raises(auth.AuthError):
            auth.login(db, "admin", "wrong-wrong-wrong", 12, 5, 5)
    with pytest.raises(auth.AuthError, match="locked"):
        auth.login(db, "admin", "old-password-123", 12, 5, 5)
    db.close()

    assert cli.cmd_reset_password(_Args()) == 0

    db = Database(path)
    token, user = auth.login(db, "admin", "brand-new-password-1", 12, 5, 5)   # no waiting for the lock-out to expire
    assert user["username"] == "admin"
    assert any(r["action"] == "password.reset" for r in db.query("SELECT action FROM audit_log"))
    assert audit.verify(db)["ok"]
    db.close()


def test_reset_password_rejects_short_password_and_unknown_user(tmp_path, monkeypatch):
    path = str(tmp_path / "t.db")
    monkeypatch.setenv("QCINT_DB", path)
    db = Database(path)
    auth.create_user(db, "admin", "old-password-123", "admin")
    db.close()
    monkeypatch.setenv("QCINT_NEW_PASSWORD", "short")
    assert cli.cmd_reset_password(_Args()) == 1
    monkeypatch.delenv("QCINT_NEW_PASSWORD")
    a = _Args(); a.user = "nobody"
    assert cli.cmd_reset_password(a) == 1


def test_port_in_use_is_reported_not_silent():
    async def scenario():
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", 0))
        blocker.listen()
        port = blocker.getsockname()[1]
        db = Database(":memory:")
        db.execute("INSERT INTO instruments (code,name,protocol,port) VALUES ('I','I','ASTM',?)", (port,))
        lm = ListenerManager(db, QCService(db), "127.0.0.1")
        await lm.sync()
        assert not lm.is_listening(1)
        assert "could not be opened" in lm.listen_error(1)
        blocker.close()
        await lm.sync()                                   # port is free now: the retry succeeds and the error clears
        assert lm.is_listening(1) and lm.listen_error(1) == ""
        await lm.stop()
    asyncio.run(scenario())


def test_launcher_detects_half_finished_setup(tmp_path):
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    import launcher
    db = tmp_path / "x.db"
    assert not launcher.has_rows(db, "users")             # no file
    sqlite3.connect(str(db)).close()
    assert not launcher.has_rows(db, "users")             # empty file left by an interrupted setup
    Database(str(db)).close()
    assert not launcher.has_rows(db, "users")             # schema but no administrator yet
    d = Database(str(db)); auth.create_user(d, "admin", "some-password-1", "admin"); d.close()
    assert launcher.has_rows(db, "users")
