"""Command line: python -m qcint {init,serve,seed-demo,reset-password}"""
from __future__ import annotations

import argparse
import logging
import os
import secrets
import sys

from . import audit, auth
from .config import load
from .db import Database


def cmd_init(args) -> int:
    settings = load()
    db = Database(settings.db_path)
    if db.one("SELECT 1 FROM users WHERE role='admin' LIMIT 1"):
        print("An administrator already exists; nothing to do.")
        return 0
    password = args.admin_password or secrets.token_urlsafe(12)
    auth.create_user(db, args.admin_user, password, "admin", "Administrator")
    print(f"Created administrator '{args.admin_user}'.")
    if not args.admin_password:
        print(f"Generated password (shown once, change it after signing in): {password}")
    return 0


def cmd_reset_password(args) -> int:
    """Set a new password for a user and clear any lock-out. Needs access to the server (the database file)."""
    settings = load()
    db = Database(settings.db_path)
    user = db.one("SELECT id, username FROM users WHERE username = ?", (args.user,))
    if not user:
        print(f"No user named '{args.user}'.", file=sys.stderr)
        return 1
    given = os.environ.get("QCINT_NEW_PASSWORD")
    password = given or secrets.token_urlsafe(12)
    try:
        auth.check_password_policy(password)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    with db.tx():
        db.execute("UPDATE users SET password_hash=?, failed_logins=0, locked_until=NULL, active=1 WHERE id=?",
                   (auth.hash_password(password), user["id"]))
        auth.revoke_user_sessions(db, user["id"])
        audit.log(db, "system", "password.reset", "user", user["id"], "reset from the server command line")
    print(f"Password for '{user['username']}' has been reset; the account is unlocked.")
    if not given:
        print(f"New password (shown once): {password}")
    return 0


def cmd_serve(args) -> int:
    import uvicorn
    from .app import create_app

    settings = load()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    db = Database(settings.db_path)
    if not db.one("SELECT 1 FROM users LIMIT 1"):
        print("No users yet. Run `python -m qcint init` first.", file=sys.stderr)
        return 1
    app = create_app(settings, db)
    uvicorn.run(app, host=settings.web_host, port=settings.web_port, log_level="info")
    return 0


def cmd_seed(args) -> int:
    from .demo import seed
    settings = load()
    db = Database(settings.db_path)
    seed(db, args.days)
    return 0


def main() -> int:
    p = argparse.ArgumentParser(prog="qcint")
    sub = p.add_subparsers(dest="cmd", required=True)
    pi = sub.add_parser("init", help="create the database and the first administrator")
    pi.add_argument("--admin-user", default="admin")
    pi.add_argument("--admin-password", help="omit to generate a random one")
    pi.set_defaults(fn=cmd_init)
    pr = sub.add_parser("reset-password", help="set a new password for a user and unlock the account")
    pr.add_argument("--user", default="admin")
    pr.set_defaults(fn=cmd_reset_password)
    sub.add_parser("serve", help="run the web UI and instrument listeners").set_defaults(fn=cmd_serve)
    ps = sub.add_parser("seed-demo", help="load demo instruments, controls and history (demo use only)")
    ps.add_argument("--days", type=int, default=30)
    ps.set_defaults(fn=cmd_seed)
    args = p.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
