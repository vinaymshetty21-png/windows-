import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import desktop
from qcint import auth
from qcint.db import Database


def test_data_root_override(monkeypatch, tmp_path):
    monkeypatch.setenv("QCINT_HOME", str(tmp_path / "x"))
    assert desktop.data_root() == tmp_path / "x"


def test_first_run_creates_admin_and_login_file(tmp_path):
    db = Database(str(tmp_path / "q.db"))
    pw = desktop.ensure_admin(db, tmp_path)
    assert pw and (tmp_path / "FIRST_LOGIN.txt").read_text().count(pw) == 1
    assert desktop.ensure_admin(db, tmp_path) is None          # second run: nothing to do
    row = db.one("SELECT password_hash, role FROM users WHERE username='admin'")
    assert row["role"] == "admin" and auth.verify_password(pw, row["password_hash"])


def test_demo_password_not_written_to_disk(tmp_path):
    db = Database(str(tmp_path / "d.db"))
    assert desktop.ensure_admin(db, tmp_path, desktop.DEMO_PASSWORD) == desktop.DEMO_PASSWORD
    assert not (tmp_path / "FIRST_LOGIN.txt").exists()


def test_reset_unlocks_and_changes_password(tmp_path):
    db = Database(str(tmp_path / "q.db"))
    old = desktop.ensure_admin(db, tmp_path)
    db.execute("UPDATE users SET failed_logins=5, locked_until='2999-01-01T00:00:00' WHERE username='admin'")
    new = desktop.reset_admin_password(db, tmp_path)
    row = db.one("SELECT password_hash, failed_logins, locked_until FROM users WHERE username='admin'")
    assert new != old and auth.verify_password(new, row["password_hash"])
    assert row["failed_logins"] == 0 and row["locked_until"] is None
