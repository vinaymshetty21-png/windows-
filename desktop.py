"""Desktop entry point for the installed (packaged) QC Interface.

Unlike launcher.py this needs no Python installation, no virtual environment and
no internet: everything runs in this one process.

    QCInterface.exe                  normal start (real data)
    QCInterface.exe --demo           demo data (NEVER for real use)
    QCInterface.exe --reset-password set a new administrator password
    QCInterface.exe --no-browser     do not open the browser automatically

Data lives in  %PROGRAMDATA%\\QC Interface  (override with the QCINT_HOME variable).
It is kept when the program is updated or uninstalled.
"""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import secrets
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

APP_NAME = "QC Interface"
HOST = "127.0.0.1"
DEFAULT_PORT = 8080
DEMO_PASSWORD = "demo-password-123"


# ----------------------------------------------------------------- paths & logging
def data_root() -> Path:
    base = os.environ.get("QCINT_HOME")
    if base:
        return Path(base)
    return Path(os.environ.get("PROGRAMDATA") or Path.home()) / APP_NAME


def setup_logging(home: Path) -> None:
    """A windowed .exe has no console (sys.stdout is None), so log to a file."""
    logdir = home / "logs"
    logdir.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(logdir / "qcinterface.log", maxBytes=2_000_000,
                                                   backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    if sys.stdout is None:
        sys.stdout = handler.stream
    if sys.stderr is None:
        sys.stderr = handler.stream


# ----------------------------------------------------------------- user messages
def notify(title: str, text: str, error: bool = False) -> None:
    try:
        import tkinter
        from tkinter import messagebox
        root = tkinter.Tk()
        root.withdraw()
        (messagebox.showerror if error else messagebox.showinfo)(title, text, parent=root)
        root.destroy()
    except Exception:
        print(f"{title}\n{text}", file=sys.stderr if error else sys.stdout)


# ----------------------------------------------------------------- first-run setup
def write_secret(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def ensure_admin(db, home: Path, password: str | None = None) -> str | None:
    """Create the administrator on first run. Returns the password if one was created."""
    from qcint import auth
    if db.one("SELECT 1 FROM users WHERE role='admin' LIMIT 1"):
        return None
    pw = password or secrets.token_urlsafe(12)
    auth.create_user(db, "admin", pw, "admin", "Administrator")
    if password is None:
        write_secret(home / "FIRST_LOGIN.txt",
                     f"{APP_NAME} first sign-in\nusername: admin\npassword: {pw}\n\n"
                     "Change this password after signing in, then delete this file.\n")
    return pw


def reset_admin_password(db, home: Path) -> str:
    """Set a new password for 'admin', unlock it, and end its sessions."""
    from qcint import audit, auth
    user = db.one("SELECT id FROM users WHERE username = ?", ("admin",))
    if not user:
        raise RuntimeError("There is no 'admin' account in this database.")
    pw = secrets.token_urlsafe(12)
    with db.tx():
        db.execute("UPDATE users SET password_hash=?, failed_logins=0, locked_until=NULL, active=1 WHERE id=?",
                   (auth.hash_password(pw), user["id"]))
        auth.revoke_user_sessions(db, user["id"])
        audit.log(db, "system", "password.reset", "user", user["id"], "reset from the desktop app")
    write_secret(home / "FIRST_LOGIN.txt",
                 f"username: admin\npassword: {pw}\n\nChange this password after signing in, then delete this file.\n")
    return pw


# ----------------------------------------------------------------- server
def port_in_use(host: str, port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def is_qc_interface(host: str, port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/health", timeout=2) as r:
            return json.loads(r.read().decode("utf-8", "replace")).get("status") == "ok"
    except Exception:
        return False


class ServerThread:
    """Runs the web UI + instrument listeners (uvicorn) in a background thread."""

    def __init__(self, settings, db):
        import uvicorn
        from qcint.app import create_app
        self.settings = settings
        config = uvicorn.Config(create_app(settings, db), host=settings.web_host, port=settings.web_port,
                                log_config=None, log_level="info")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=lambda: None)
        self.error: str | None = None

    def start(self, timeout: float = 30.0) -> bool:
        def run():
            try:
                self.server.run()
            except BaseException as exc:  # e.g. port taken between our check and the bind
                self.error = str(exc)
                logging.getLogger("qcint.desktop").exception("server crashed")
        self.thread = threading.Thread(target=run, name="qcint-server", daemon=True)
        self.thread.start()
        end = time.time() + timeout
        while time.time() < end:
            if self.server.started:
                return True
            if not self.thread.is_alive():
                return False
            time.sleep(0.1)
        return False

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)


# ----------------------------------------------------------------- window
def run_window(url: str, home: Path, first_login: str | None, demo: bool, running: ServerThread) -> None:
    """Small control window. Closing it stops the program (and instrument reception)."""
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    root.title(APP_NAME + (" - DEMO" if demo else ""))
    root.geometry("470x330")
    root.resizable(False, False)
    pad = {"padx": 16, "pady": 4}

    tk.Label(root, text=APP_NAME, font=("Segoe UI", 16, "bold")).pack(anchor="w", padx=16, pady=(14, 0))
    status = tk.Label(root, text="Running - receiving instrument results", fg="#1b7f3b",
                      font=("Segoe UI", 10, "bold"))
    status.pack(anchor="w", **pad)
    link = tk.Label(root, text=url, fg="#0b5cad", font=("Segoe UI", 10, "underline"), cursor="hand2")
    link.pack(anchor="w", **pad)
    link.bind("<Button-1>", lambda _e: webbrowser.open(url))

    if demo:
        tk.Label(root, fg="#b00020", justify="left", font=("Segoe UI", 9, "bold"),
                 text=f"DEMO MODE - users admin/tech/super/viewer, password {DEMO_PASSWORD}\n"
                      "Fake data only. Never use for real work.").pack(anchor="w", **pad)
    elif first_login:
        box = tk.LabelFrame(root, text=" First sign-in (shown once) ")
        box.pack(fill="x", padx=16, pady=6)
        tk.Label(box, text="Username: admin").pack(anchor="w", padx=8, pady=(4, 0))
        row = tk.Frame(box)
        row.pack(fill="x", padx=8, pady=4)
        tk.Label(row, text="Password:").pack(side="left")
        entry = tk.Entry(row, width=24)
        entry.insert(0, first_login)
        entry.configure(state="readonly")
        entry.pack(side="left", padx=6)

        def copy():
            root.clipboard_clear()
            root.clipboard_append(first_login)
        tk.Button(row, text="Copy", command=copy).pack(side="left")
        tk.Label(box, text="Change it after signing in, then delete FIRST_LOGIN.txt\nin the data folder.",
                 justify="left", fg="#555").pack(anchor="w", padx=8, pady=(0, 4))

    buttons = tk.Frame(root)
    buttons.pack(fill="x", padx=16, pady=10)

    def open_folder():
        try:
            os.startfile(str(home))  # type: ignore[attr-defined]  # Windows only
        except Exception:
            webbrowser.open(home.as_uri())

    def quit_app():
        if messagebox.askyesno(APP_NAME, "Stop QC Interface?\n\nWhile it is stopped, results sent by your "
                                         "instruments are NOT recorded.", parent=root):
            status.configure(text="Stopping...", fg="#b00020")
            root.update_idletasks()
            running.stop()
            root.destroy()

    tk.Button(buttons, text="Open in browser", width=16, command=lambda: webbrowser.open(url)).pack(side="left")
    tk.Button(buttons, text="Data folder", width=12, command=open_folder).pack(side="left", padx=8)
    tk.Button(buttons, text="Stop and exit", width=14, command=quit_app).pack(side="right")
    root.protocol("WM_DELETE_WINDOW", quit_app)
    root.mainloop()


def run_console(url: str, running: ServerThread) -> None:
    print(f"{APP_NAME} running at {url}  (Ctrl+C to stop)")
    try:
        while running.thread.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        running.stop()


# ----------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="QCInterface")
    ap.add_argument("--demo", action="store_true", help="demo data (never for real use)")
    ap.add_argument("--reset-password", action="store_true", help="set a new administrator password")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--console", action="store_true", help="no window; run in the terminal")
    args = ap.parse_args(argv)

    home = data_root()
    home.mkdir(parents=True, exist_ok=True)
    setup_logging(home)
    log = logging.getLogger("qcint.desktop")

    os.environ.setdefault("QCINT_WEB_HOST", HOST)
    os.environ.setdefault("QCINT_WEB_PORT", str(DEFAULT_PORT))
    os.environ["QCINT_DB"] = str(home / ("demo.db" if args.demo else "qcint.db"))

    from qcint.config import load
    from qcint.db import Database
    settings = load()
    port = settings.web_port
    browse_host = "127.0.0.1" if settings.web_host in ("0.0.0.0", "") else settings.web_host
    url = f"http://{browse_host}:{port}"

    try:
        if port_in_use(browse_host, port):
            if is_qc_interface(browse_host, port):
                if not args.no_browser:
                    webbrowser.open(url)
                return 0  # already running: just bring up the browser
            notify(APP_NAME, f"Port {port} is already used by another program.\n"
                             f"Close it, or set the QCINT_WEB_PORT variable to a free port.", error=True)
            return 1

        db = Database(settings.db_path)

        if args.reset_password:
            pw = reset_admin_password(db, home)
            notify(APP_NAME, f"New administrator password:\n\n{pw}\n\nIt is also saved in\n{home / 'FIRST_LOGIN.txt'}\n"
                             "The account is unlocked. Change the password after signing in.")
            return 0

        first_login = None
        if args.demo:
            from qcint.demo import seed
            ensure_admin(db, home, DEMO_PASSWORD)
            if not db.one("SELECT 1 FROM instruments LIMIT 1"):
                seed(db, 30)
        else:
            first_login = ensure_admin(db, home)

        running = ServerThread(settings, db)
        if not running.start():
            notify(APP_NAME, "QC Interface could not start.\n\n" + (running.error or "See the log file in\n"
                   f"{home / 'logs'}"), error=True)
            return 1
        log.info("started on %s (data: %s)", url, home)
        if not args.no_browser:
            webbrowser.open(url)

        if args.console:
            run_console(url, running)
        else:
            try:
                run_window(url, home, first_login, args.demo, running)
            except ImportError:  # no tkinter available
                run_console(url, running)
        return 0
    except Exception as exc:
        log.exception("fatal")
        notify(APP_NAME, f"QC Interface hit an error and must close:\n\n{exc}\n\nDetails: {home / 'logs'}", error=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
