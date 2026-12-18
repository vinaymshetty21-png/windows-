"""One-click launcher for QC Interface (standard library only).

First run : creates a private Python environment, installs dependencies,
            creates the database and an administrator account.
Every run : starts the server and opens your browser.

    python launcher.py            normal start
    python launcher.py --demo     demo data + simulated history (NOT for real use)
    python launcher.py --reset-password   set a new administrator password
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import venv
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
DATA = ROOT / "data"
REQ = ROOT / "requirements.txt"
STAMP = VENV / ".requirements.sha256"
WIN = os.name == "nt"
MIN_PY = (3, 9)
HOST, PORT = "127.0.0.1", 8080


def say(msg: str = "") -> None:
    print(msg, flush=True)


def fail(msg: str) -> "None":
    say("\n" + "=" * 60)
    say("  Could not start QC Interface")
    say("=" * 60)
    say(msg)
    say()
    if WIN or sys.stdin.isatty():
        try:
            input("Press Enter to close...")
        except EOFError:
            pass
    sys.exit(1)


def venv_python() -> Path:
    return VENV / ("Scripts/python.exe" if WIN else "bin/python")


def ensure_env() -> Path:
    if sys.version_info < MIN_PY:
        fail(f"Python {MIN_PY[0]}.{MIN_PY[1]}+ is required (found {sys.version.split()[0]}).\n"
             "Install it from https://www.python.org/downloads/ and run this again.")
    py = venv_python()
    healthy = py.exists() and subprocess.run([str(py), "-m", "pip", "--version"],
                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    if not healthy:
        say("First-time setup: creating a private Python environment...")
        try:
            # clear=True also repairs an environment left half-built by an interrupted first run
            venv.EnvBuilder(with_pip=True, clear=VENV.exists()).create(VENV)
        except Exception as e:  # e.g. python3-venv missing on Debian/Ubuntu
            fail(f"Could not create the environment: {e}\n"
                 "On Ubuntu/Debian run:  sudo apt install python3-venv  and try again.")
    want = hashlib.sha256(REQ.read_bytes()).hexdigest()
    have = STAMP.read_text().strip() if STAMP.exists() else ""
    if want != have:
        say("Installing dependencies (needs internet, one time only)...")
        r = subprocess.run([str(py), "-m", "pip", "install", "--disable-pip-version-check",
                            "-q", "-r", str(REQ)])
        if r.returncode != 0:
            fail("Dependency installation failed. Check your internet connection\n"
                 "(or proxy settings) and run this again.")
        STAMP.write_text(want)
    return py


def run_cli(py: Path, env: dict, *args: str) -> int:
    return subprocess.run([str(py), "-m", "qcint", *args], cwd=ROOT, env=env).returncode


def port_in_use(host: str, port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def is_qc_interface(host: str, port: int) -> bool:
    """True only if the program answering on this port is QC Interface (not some other web server)."""
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/health", timeout=2) as r:
            return json.loads(r.read().decode("utf-8", "replace")).get("status") == "ok"
    except Exception:
        return False


def has_rows(db: Path, table: str) -> bool:
    """True if the database exists AND the table has rows (an interrupted setup leaves an empty file)."""
    if not db.exists():
        return False
    try:
        con = sqlite3.connect(str(db))
        try:
            return con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] > 0
        finally:
            con.close()
    except sqlite3.Error:
        return False


def remove_db(db: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        try:
            Path(str(db) + suffix).unlink()
        except OSError:
            pass


def open_when_ready(url: str, host: str, port: int) -> None:
    for _ in range(120):
        if port_in_use(host, port):
            webbrowser.open(url)
            return
        time.sleep(0.25)


def write_secret(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true", help="use demo data (never on a real system)")
    ap.add_argument("--reset-password", action="store_true")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    os.chdir(ROOT)
    DATA.mkdir(exist_ok=True)
    py = ensure_env()

    env = dict(os.environ)
    env.setdefault("QCINT_WEB_HOST", HOST)
    env.setdefault("QCINT_WEB_PORT", str(PORT))
    web_host, web_port = env["QCINT_WEB_HOST"], int(env["QCINT_WEB_PORT"])
    browse_host = "127.0.0.1" if web_host in ("0.0.0.0", "") else web_host
    url = f"http://{browse_host}:{web_port}"

    if args.demo:
        env["QCINT_DB"] = str(DATA / "demo.db")
        demo_db = DATA / "demo.db"
        if not has_rows(demo_db, "instruments"):        # seeding is all-or-nothing, so this means "fully set up"
            say("Creating demo data...")
            remove_db(demo_db)                      # start clean if an earlier attempt was interrupted
            if run_cli(py, env, "init", "--admin-password", "demo-password-123") != 0:
                remove_db(demo_db)
                fail("Could not initialise the demo database.")
            if run_cli(py, env, "seed-demo") != 0:
                remove_db(demo_db)
                fail("Could not load demo data.")
        say("\nDEMO MODE  -  sign in as: admin / tech / super / viewer")
        say("password: demo-password-123   (demo only, never use for real data)\n")
    else:
        env.setdefault("QCINT_DB", str(DATA / "qcint.db"))
        db = Path(env["QCINT_DB"])
        if args.reset_password:
            if not has_rows(db, "users"):
                fail("There is no database with accounts yet. Start the app once normally first.")
            pw = secrets.token_urlsafe(12)
            if run_cli(py, dict(env, QCINT_NEW_PASSWORD=pw), "reset-password", "--user", "admin") != 0:
                fail("Password reset failed (is the administrator account named 'admin'?).")
            write_secret(DATA / "FIRST_LOGIN.txt", f"username: admin\npassword: {pw}\n\n"
                         "Change this password after signing in, then delete this file.\n")
            say(f"\nNew admin password: {pw}  (also saved in data/FIRST_LOGIN.txt)")
            say("The account is unlocked. Start the app normally and sign in.\n")
            if sys.stdin.isatty() or WIN:
                try:
                    input("Press Enter to close...")
                except EOFError:
                    pass
            return 0
        elif not has_rows(db, "users"):
            say("Creating database and administrator account...")
            pw = secrets.token_urlsafe(12)
            if run_cli(py, env, "init", "--admin-password", pw) != 0:
                fail("Could not create the database.")
            write_secret(DATA / "FIRST_LOGIN.txt",
                         f"QC Interface first sign-in\nusername: admin\npassword: {pw}\n\n"
                         "Change this password after signing in, then delete this file.\n")
            say("\n" + "-" * 60)
            say("  FIRST SIGN-IN")
            say("  username: admin")
            say(f"  password: {pw}")
            say("  (also saved to data/FIRST_LOGIN.txt - delete it after you sign in)")
            say("-" * 60 + "\n")

    if port_in_use(browse_host, web_port):
        if is_qc_interface(browse_host, web_port):
            say(f"QC Interface is already running - opening {url}")
            say("(If you wanted a different mode, e.g. demo vs. real, close the other QC Interface window first.)")
            if not args.no_browser:
                webbrowser.open(url)
            return 0
        fail(f"Port {web_port} is already used by another program.\n"
             "Close that program, or choose another port, e.g.\n"
             "  Windows:  set QCINT_WEB_PORT=8090   then run this again\n"
             "  Mac/Linux: QCINT_WEB_PORT=8090 ./\"Start QC Interface.command\"")

    say(f"Starting QC Interface at {url}")
    say("Keep this window open while you use it. Close it (or press Ctrl+C) to stop.\n")
    if not args.no_browser:
        threading.Thread(target=open_when_ready, args=(url, browse_host, web_port), daemon=True).start()
    try:
        return run_cli(py, env, "serve")
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    try:
        code = main()
    except KeyboardInterrupt:
        code = 0
    sys.exit(code)
