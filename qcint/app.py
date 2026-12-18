"""Starlette application: JSON API, static dashboard, instrument listeners."""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any, Callable

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import audit, auth, reports, westgard
from .config import Settings
from .db import Database
from .listeners import ListenerManager
from .service import QCService
from .timeutil import is_iso, now_iso, now_utc, to_iso, valid_timezone

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
COOKIE = "qcint_session"
CSRF_HEADER = ("x-requested-with", "qcint")

CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


# ------------------------------------------------------------------ validation
def s_field(body: dict, key: str, max_len: int = 200, required: bool = True, default: str = "") -> str:
    v = body.get(key, None)
    if v is None or v == "":
        if required:
            raise ApiError(400, f"{key} is required")
        return default
    if not isinstance(v, str):
        raise ApiError(400, f"{key} must be text")
    v = v.strip()
    if len(v) > max_len:
        raise ApiError(400, f"{key} is too long (max {max_len})")
    if required and not v:
        raise ApiError(400, f"{key} is required")
    return v


def n_field(body: dict, key: str, required: bool = True, lo: float | None = None, hi: float | None = None) -> float | None:
    v = body.get(key)
    if v is None or v == "":
        if required:
            raise ApiError(400, f"{key} is required")
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise ApiError(400, f"{key} must be a number")
    try:
        f = float(v)
    except ValueError:
        raise ApiError(400, f"{key} must be a number")
    if f != f or f in (float("inf"), float("-inf")):
        raise ApiError(400, f"{key} must be finite")
    if lo is not None and f < lo:
        raise ApiError(400, f"{key} must be >= {lo}")
    if hi is not None and f > hi:
        raise ApiError(400, f"{key} must be <= {hi}")
    return f


def i_field(body: dict, key: str, required: bool = True, lo: int = 0, hi: int = 2**31) -> int | None:
    f = n_field(body, key, required, lo, hi)
    if f is None:
        return None
    if f != int(f):
        raise ApiError(400, f"{key} must be a whole number")
    return int(f)


def q_int(q: dict, key: str, default: int | None = None, lo: int = 0, hi: int = 10**9) -> int | None:
    v = q.get(key)
    if v in (None, ""):
        return default
    try:
        n = int(v)
    except ValueError:
        raise ApiError(400, f"{key} must be a whole number")
    return max(lo, min(hi, n))


def day_bound(value: str, end: bool) -> str:
    if len(value) == 10:
        value += "T23:59:59Z" if end else "T00:00:00Z"
    if not is_iso(value):
        raise ApiError(400, "dates must be YYYY-MM-DD or YYYY-MM-DDTHH:MM:SSZ")
    return value


class Ctx:
    def __init__(self, request: Request, user: dict | None, body: dict):
        self.request, self.user, self.body = request, user, body
        self.q = dict(request.query_params)
        self.p = request.path_params

    @property
    def actor(self) -> str:
        return self.user["username"] if self.user else "anonymous"


def create_app(settings: Settings, db: Database | None = None) -> Starlette:
    db = db or Database(settings.db_path)
    svc = QCService(db, settings.run_window_minutes)
    listeners = ListenerManager(db, svc, settings.listen_host)

    # --------------------------------------------------------------- plumbing
    def endpoint(perm: str | None, fn: Callable[[Ctx], Any], sync: bool = False):
        """perm: None = public, 'any' = logged in, else a permission name."""
        async def handler(request: Request) -> Response:
            try:
                if request.method not in ("GET", "HEAD") and request.headers.get(CSRF_HEADER[0]) != CSRF_HEADER[1]:
                    raise ApiError(403, "missing X-Requested-With header")
                user = None
                if perm:
                    user = await asyncio.to_thread(auth.user_for_token, db, request.cookies.get(COOKIE))
                    if not user:
                        raise ApiError(401, "not signed in")
                    if perm != "any" and perm not in auth.PERMISSIONS[user["role"]]:
                        raise ApiError(403, "your role does not allow this")
                body: dict = {}
                if request.method in ("POST", "PUT", "PATCH"):
                    raw = await request.body()
                    if len(raw) > 100_000:
                        raise ApiError(413, "request too large")
                    if raw:
                        try:
                            body = json.loads(raw)
                        except ValueError:
                            raise ApiError(400, "invalid JSON")
                        if not isinstance(body, dict):
                            raise ApiError(400, "JSON body must be an object")
                result = await asyncio.to_thread(fn, Ctx(request, user, body))
                if sync:
                    await listeners.sync()
                    if isinstance(result, dict) and "id" in result:
                        err = listeners.listen_error(result["id"])
                        if err:
                            result["warning"] = err      # saved, but the port could not be opened
                return result if isinstance(result, Response) else JSONResponse(result)
            except ApiError as e:
                return JSONResponse({"error": e.message}, status_code=e.status)
            except sqlite3.IntegrityError as e:
                msg = str(e)
                if "UNIQUE" in msg:
                    return JSONResponse({"error": "that value already exists (must be unique)"}, status_code=409)
                return JSONResponse({"error": "invalid reference or value"}, status_code=400)
            except ValueError as e:
                return JSONResponse({"error": str(e)}, status_code=400)
        return handler

    def route(path: str, methods: list[str], perm: str | None, fn: Callable[[Ctx], Any], sync: bool = False) -> Route:
        return Route(path, endpoint(perm, fn, sync), methods=methods)

    def row_or_404(sql: str, params: tuple, what: str) -> dict:
        row = db.one(sql, params)
        if not row:
            raise ApiError(404, f"{what} not found")
        return row

    # ------------------------------------------------------------------- auth
    def login(c: Ctx):
        username = s_field(c.body, "username", 64)
        password = c.body.get("password")
        if not isinstance(password, str) or not password or len(password) > 256:
            raise ApiError(400, "password is required")
        db.execute("DELETE FROM sessions WHERE expires_at < ?", (now_iso(),))
        try:
            token, user = auth.login(db, username, password, settings.session_hours,
                                     settings.max_failed_logins, settings.lockout_minutes)
        except auth.AuthError as e:
            audit.log(db, username[:64], "login.failed", "user", "", c.request.client.host if c.request.client else "")
            raise ApiError(401, str(e))
        audit.log(db, user["username"], "login", "user", user["id"])
        resp = JSONResponse({"user": auth.public_user(user)})
        resp.set_cookie(COOKIE, token, max_age=settings.session_hours * 3600, httponly=True,
                        samesite="strict", secure=settings.secure_cookies, path="/")
        return resp

    def logout(c: Ctx):
        auth.logout(db, c.request.cookies.get(COOKIE))
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE, path="/")
        return resp

    def me(c: Ctx):
        return {"user": auth.public_user(c.user)}

    def change_password(c: Ctx):
        current = c.body.get("current_password")
        new = c.body.get("new_password")
        if not isinstance(current, str) or not isinstance(new, str):
            raise ApiError(400, "current_password and new_password are required")
        if not auth.verify_password(current, c.user["password_hash"]):
            raise ApiError(403, "current password is incorrect")
        auth.check_password_policy(new)
        db.execute("UPDATE users SET password_hash=? WHERE id=?", (auth.hash_password(new), c.user["id"]))
        auth.revoke_user_sessions(db, c.user["id"])
        audit.log(db, c.actor, "password.change", "user", c.user["id"])
        resp = JSONResponse({"ok": True, "message": "password changed; please sign in again"})
        resp.delete_cookie(COOKIE, path="/")
        return resp

    # ---------------------------------------------------------------- lookups
    def list_instruments(c: Ctx):
        rows = db.query("SELECT * FROM instruments ORDER BY name")
        today = to_iso(now_utc() - timedelta(hours=24))
        for r in rows:
            r["listening"] = listeners.is_listening(r["id"])
            r["enabled"] = bool(r["enabled"])
            r["listen_error"] = listeners.listen_error(r["id"])
            r["results_24h"] = db.one("SELECT COUNT(*) n FROM qc_results WHERE instrument_id=? AND received_at>=?",
                                      (r["id"], today))["n"]
        return rows

    def instrument_fields(body: dict, partial: bool) -> dict:
        out: dict[str, Any] = {}
        req = not partial
        if req or "code" in body:
            out["code"] = s_field(body, "code", 32)
        if req or "name" in body:
            out["name"] = s_field(body, "name", 100)
        if req or "protocol" in body:
            p = s_field(body, "protocol", 8).upper()
            if p not in ("ASTM", "HL7"):
                raise ApiError(400, "protocol must be ASTM or HL7")
            out["protocol"] = p
        if req or "port" in body:
            out["port"] = i_field(body, "port", True, 1024, 65535)
        if "allowed_host" in body:
            out["allowed_host"] = s_field(body, "allowed_host", 64, False)
        if "timezone" in body or req:
            tz = s_field(body, "timezone", 64, False, "UTC")
            if not valid_timezone(tz):
                raise ApiError(400, "unknown timezone (use names like Asia/Kolkata)")
            out["timezone"] = tz
        if "enabled" in body:
            out["enabled"] = 1 if body["enabled"] else 0
        return out

    def create_instrument(c: Ctx):
        f = instrument_fields(c.body, False)
        cols = ", ".join(f)
        cur = db.execute(f"INSERT INTO instruments ({cols}) VALUES ({','.join('?' * len(f))})", tuple(f.values()))
        audit.log(db, c.actor, "instrument.create", "instrument", cur.lastrowid, json.dumps(f))
        return {"id": cur.lastrowid}

    def update_instrument(c: Ctx):
        iid = int(c.p["id"])
        row_or_404("SELECT id FROM instruments WHERE id=?", (iid,), "instrument")
        f = instrument_fields(c.body, True)
        if not f:
            raise ApiError(400, "nothing to update")
        with db.tx():
            db.execute(f"UPDATE instruments SET {', '.join(k + '=?' for k in f)} WHERE id=?", (*f.values(), iid))
            audit.log(db, c.actor, "instrument.update", "instrument", iid, json.dumps(f))
        return {"ok": True, "id": iid}

    def list_analytes(c: Ctx):
        return db.query("SELECT * FROM analytes ORDER BY code")

    def create_analyte(c: Ctx):
        code = s_field(c.body, "code", 32)
        decimals = i_field(c.body, "decimals", False, 0, 6)
        cur = db.execute("INSERT INTO analytes (code, name, unit, decimals) VALUES (?,?,?,?)",
                         (code, s_field(c.body, "name", 100, False, code), s_field(c.body, "unit", 16, False),
                          2 if decimals is None else decimals))
        audit.log(db, c.actor, "analyte.create", "analyte", cur.lastrowid, code)
        return {"id": cur.lastrowid}

    def update_analyte(c: Ctx):
        aid = int(c.p["id"])
        row_or_404("SELECT id FROM analytes WHERE id=?", (aid,), "analyte")
        sets, vals = [], []
        for key, mx in (("name", 100), ("unit", 16)):
            if key in c.body:
                sets.append(f"{key}=?")
                vals.append(s_field(c.body, key, mx, False))
        if "decimals" in c.body:
            sets.append("decimals=?")
            vals.append(i_field(c.body, "decimals", True, 0, 6))
        if not sets:
            raise ApiError(400, "nothing to update")
        with db.tx():
            db.execute(f"UPDATE analytes SET {', '.join(sets)} WHERE id=?", (*vals, aid))
            audit.log(db, c.actor, "analyte.update", "analyte", aid, json.dumps(c.body)[:300])
        return {"ok": True}

    def list_lots(c: Ctx):
        rows = db.query("SELECT * FROM control_lots ORDER BY name, level, lot_number")
        for r in rows:
            r["active"] = bool(r["active"])
        return rows

    def lot_expiry(body: dict) -> str | None:
        v = s_field(body, "expires_on", 10, False)
        if v and (len(v) != 10 or not is_iso(v + "T00:00:00Z")):
            raise ApiError(400, "expires_on must be YYYY-MM-DD")
        return v or None

    def create_lot(c: Ctx):
        cur = db.execute(
            "INSERT INTO control_lots (name, lot_number, level, sample_id, expires_on) VALUES (?,?,?,?,?)",
            (s_field(c.body, "name", 100), s_field(c.body, "lot_number", 64), i_field(c.body, "level", True, 1, 9),
             s_field(c.body, "sample_id", 64), lot_expiry(c.body)))
        audit.log(db, c.actor, "lot.create", "control_lot", cur.lastrowid, json.dumps(c.body)[:300])
        return {"id": cur.lastrowid}

    def update_lot(c: Ctx):
        lid = int(c.p["id"])
        row_or_404("SELECT id FROM control_lots WHERE id=?", (lid,), "lot")
        sets, vals = [], []
        if "expires_on" in c.body:
            sets.append("expires_on=?")
            vals.append(lot_expiry(c.body))
        if "active" in c.body:
            sets.append("active=?")
            vals.append(1 if c.body["active"] else 0)
        if "sample_id" in c.body:
            sets.append("sample_id=?")
            vals.append(s_field(c.body, "sample_id", 64))
        if not sets:
            raise ApiError(400, "nothing to update")
        with db.tx():
            db.execute(f"UPDATE control_lots SET {', '.join(sets)} WHERE id=?", (*vals, lid))
            audit.log(db, c.actor, "lot.update", "control_lot", lid, json.dumps(c.body)[:300])
        return {"ok": True}

    TARGET_SELECT = (
        "SELECT t.id, t.mean, t.sd, t.active, t.lot_id, t.analyte_id, t.instrument_id, a.code AS analyte,"
        " i.name AS instrument, l.level, l.lot_number, l.name AS lot_name FROM qc_targets t"
        " JOIN analytes a ON a.id=t.analyte_id JOIN instruments i ON i.id=t.instrument_id"
        " JOIN control_lots l ON l.id=t.lot_id")

    def list_targets(c: Ctx):
        rows = db.query(TARGET_SELECT + " ORDER BY i.name, a.code, l.level")
        for r in rows:
            r["active"] = bool(r["active"])
        return rows

    def create_target(c: Ctx):
        cur = db.execute(
            "INSERT INTO qc_targets (lot_id, analyte_id, instrument_id, mean, sd) VALUES (?,?,?,?,?)",
            (i_field(c.body, "lot_id"), i_field(c.body, "analyte_id"), i_field(c.body, "instrument_id"),
             n_field(c.body, "mean"), n_field(c.body, "sd", True, 1e-12)))
        audit.log(db, c.actor, "target.create", "qc_target", cur.lastrowid, json.dumps(c.body)[:300])
        return {"id": cur.lastrowid}

    def update_target(c: Ctx):
        tid = int(c.p["id"])
        old = row_or_404("SELECT * FROM qc_targets WHERE id=?", (tid,), "target")
        sets, vals = [], []
        if "mean" in c.body:
            sets.append("mean=?")
            vals.append(n_field(c.body, "mean"))
        if "sd" in c.body:
            sets.append("sd=?")
            vals.append(n_field(c.body, "sd", True, 1e-12))
        if "active" in c.body:
            sets.append("active=?")
            vals.append(1 if c.body["active"] else 0)
        if not sets:
            raise ApiError(400, "nothing to update")
        with db.tx():
            db.execute(f"UPDATE qc_targets SET {', '.join(sets)} WHERE id=?", (*vals, tid))
            audit.log(db, c.actor, "target.update", "qc_target", tid,
                      f"was mean={old['mean']} sd={old['sd']} active={old['active']}; now {json.dumps(c.body)[:200]}")
        return {"ok": True}

    # ---------------------------------------------------------------- results
    def result_filters(q: dict) -> tuple[str, list]:
        where, args = ["1=1"], []
        for key, col in (("instrument_id", "r.instrument_id"), ("analyte_id", "r.analyte_id"), ("lot_id", "r.lot_id")):
            if q.get(key):
                args.append(q_int(q, key))
                where.append(f"{col} = ?")
        if q.get("status"):
            if q["status"] not in ("accepted", "warning", "rejected", "unmatched"):
                raise ApiError(400, "invalid status")
            where.append("r.status = ?")
            args.append(q["status"])
        if q.get("from"):
            where.append("r.measured_at >= ?")
            args.append(day_bound(q["from"], False))
        if q.get("to"):
            where.append("r.measured_at <= ?")
            args.append(day_bound(q["to"], True))
        if q.get("include_excluded") not in ("1", "true"):
            where.append("r.excluded = 0")
        return " AND ".join(where), args

    def list_results(c: Ctx):
        where, args = result_filters(c.q)
        limit = q_int(c.q, "limit", 100, 1, 500)
        offset = q_int(c.q, "offset", 0, 0)
        total = db.one(f"SELECT COUNT(*) n FROM qc_results r WHERE {where}", args)["n"]
        rows = db.query(reports.RESULT_SELECT + f" WHERE {where} ORDER BY r.measured_at DESC, r.id DESC LIMIT ? OFFSET ?",
                        (*args, limit, offset))
        return {"total": total, "results": rows}

    def manual_result(c: Ctx):
        when = s_field(c.body, "measured_at", 25, False)
        if when and not is_iso(when):
            raise ApiError(400, "measured_at must be YYYY-MM-DDTHH:MM:SSZ (UTC)")
        return svc.add_manual(i_field(c.body, "instrument_id"), i_field(c.body, "lot_id"), i_field(c.body, "analyte_id"),
                              n_field(c.body, "value"), when or None, c.actor)

    def review_result(c: Ctx):
        rid = int(c.p["id"])
        row_or_404("SELECT id FROM qc_results WHERE id=?", (rid,), "result")
        note = s_field(c.body, "note", 500)
        with db.tx():
            db.execute("UPDATE qc_results SET review_note=?, reviewed_by=?, reviewed_at=? WHERE id=?",
                       (note, c.actor, now_iso(), rid))
            audit.log(db, c.actor, "result.review", "qc_result", rid, note)
        return {"ok": True}

    def exclude_result(c: Ctx):
        rid = int(c.p["id"])
        row_or_404("SELECT id FROM qc_results WHERE id=?", (rid,), "result")
        reason = s_field(c.body, "reason", 500)
        with db.tx():
            db.execute("UPDATE qc_results SET excluded=1, excluded_reason=?, excluded_by=? WHERE id=?", (reason, c.actor, rid))
            audit.log(db, c.actor, "result.exclude", "qc_result", rid, reason)
        return {"ok": True}

    def restore_result(c: Ctx):
        rid = int(c.p["id"])
        row_or_404("SELECT id FROM qc_results WHERE id=?", (rid,), "result")
        with db.tx():
            db.execute("UPDATE qc_results SET excluded=0, excluded_reason='', excluded_by='' WHERE id=?", (rid,))
            audit.log(db, c.actor, "result.restore", "qc_result", rid)
        return {"ok": True}

    # ------------------------------------------------- charts, summary, alerts
    def chart(c: Ctx):
        iid, aid = q_int(c.q, "instrument_id"), q_int(c.q, "analyte_id")
        if not iid or not aid:
            raise ApiError(400, "instrument_id and analyte_id are required")
        days = q_int(c.q, "days", 30, 1, 366)
        since = to_iso(now_utc() - timedelta(days=days))
        targets = db.query(TARGET_SELECT + " WHERE t.instrument_id=? AND t.analyte_id=? AND t.active=1 ORDER BY l.level",
                           (iid, aid))
        analyte = row_or_404("SELECT * FROM analytes WHERE id=?", (aid,), "analyte")
        for t in targets:
            t["points"] = db.query(
                "SELECT id, measured_at AS t, value, z_score AS z, status, rules, excluded, review_note FROM qc_results"
                " WHERE target_id=? AND measured_at>=? ORDER BY measured_at, id", (t["id"], since))
            t["active"] = bool(t["active"])
        return {"analyte": analyte, "days": days, "levels": targets}

    def summary(c: Ctx):
        days = q_int(c.q, "days", 30, 1, 366)
        stats = svc.target_stats(days=days, instrument_id=q_int(c.q, "instrument_id"))
        open_alerts = db.one("SELECT COUNT(*) n FROM alerts WHERE acknowledged_at IS NULL")["n"]
        return {"days": days, "targets": stats, "open_alerts": open_alerts}

    def list_alerts(c: Ctx):
        where = "WHERE a.acknowledged_at IS NULL" if c.q.get("open") in ("1", "true") else ""
        return db.query(
            "SELECT a.*, r.value, r.z_score, r.measured_at, r.status AS result_status, an.code AS analyte,"
            " i.name AS instrument, l.level, l.lot_number FROM alerts a JOIN qc_results r ON r.id=a.result_id"
            " JOIN analytes an ON an.id=r.analyte_id JOIN instruments i ON i.id=r.instrument_id"
            f" JOIN control_lots l ON l.id=r.lot_id {where} ORDER BY a.id DESC LIMIT ?",
            (q_int(c.q, "limit", 100, 1, 500),))

    def ack_alert(c: Ctx):
        aid = int(c.p["id"])
        alert = row_or_404("SELECT * FROM alerts WHERE id=?", (aid,), "alert")
        if alert["acknowledged_at"]:
            raise ApiError(409, "alert already acknowledged")
        note = s_field(c.body, "note", 500)          # corrective action is mandatory
        with db.tx():
            db.execute("UPDATE alerts SET acknowledged_by=?, acknowledged_at=?, ack_note=? WHERE id=?",
                       (c.actor, now_iso(), note, aid))
            audit.log(db, c.actor, "alert.ack", "alert", aid, note)
        return {"ok": True}

    def get_rules(c: Ctx):
        rules = svc.get_rules()
        return [{"rule": k, "mode": rules.get(k, "off"), "description": westgard.RULE_DESCRIPTIONS[k]}
                for k in westgard.DEFAULT_RULES]

    def put_rules(c: Ctx):
        svc.set_rules({k: v for k, v in c.body.items() if isinstance(v, str)}, c.actor)
        return get_rules(c)

    # ------------------------------------------------------------------ users
    def list_users(c: Ctx):
        return [auth.public_user(u) | {"created_at": u["created_at"], "locked_until": u["locked_until"]}
                for u in db.query("SELECT * FROM users ORDER BY username")]

    def create_user(c: Ctx):
        uid = auth.create_user(db, s_field(c.body, "username", 64), str(c.body.get("password", "")),
                               s_field(c.body, "role", 20), s_field(c.body, "full_name", 100, False))
        audit.log(db, c.actor, "user.create", "user", uid, f"{c.body.get('username')} as {c.body.get('role')}")
        return {"id": uid}

    def update_user(c: Ctx):
        uid = int(c.p["id"])
        target = row_or_404("SELECT * FROM users WHERE id=?", (uid,), "user")
        sets, vals, notes = [], [], []
        new_role = c.body.get("role", target["role"])
        new_active = bool(c.body["active"]) if "active" in c.body else bool(target["active"])
        if new_role not in auth.ROLES:
            raise ApiError(400, "invalid role")
        losing_admin = target["role"] == "admin" and target["active"] and (new_role != "admin" or not new_active)
        if losing_admin and db.one("SELECT COUNT(*) n FROM users WHERE role='admin' AND active=1")["n"] <= 1:
            raise ApiError(409, "cannot remove the last active administrator")
        if "role" in c.body:
            sets.append("role=?"); vals.append(new_role); notes.append(f"role={new_role}")
        if "active" in c.body:
            sets.append("active=?"); vals.append(1 if new_active else 0); notes.append(f"active={new_active}")
        if "full_name" in c.body:
            sets.append("full_name=?"); vals.append(s_field(c.body, "full_name", 100, False)); notes.append("full_name")
        if c.body.get("password"):
            auth.check_password_policy(str(c.body["password"]))
            sets.append("password_hash=?"); vals.append(auth.hash_password(str(c.body["password"])))
            sets.append("failed_logins=0"); sets.append("locked_until=NULL"); notes.append("password reset")
        if not sets:
            raise ApiError(400, "nothing to update")
        with db.tx():
            db.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", (*vals, uid))
            if "password" in c.body or "role" in c.body or not new_active:
                auth.revoke_user_sessions(db, uid)
            audit.log(db, c.actor, "user.update", "user", uid, ", ".join(notes))
        return {"ok": True}

    # ------------------------------------------------------------ audit & raw
    def list_audit(c: Ctx):
        return db.query("SELECT id, ts, actor, action, entity, entity_id, detail FROM audit_log ORDER BY id DESC LIMIT ?",
                        (q_int(c.q, "limit", 200, 1, 1000),))

    def verify_audit(c: Ctx):
        return audit.verify(db)

    def list_raw(c: Ctx):
        return db.query(
            "SELECT m.id, m.received_at, i.name AS instrument, m.protocol, m.remote_addr, m.parse_ok, m.error,"
            " m.results_found, m.qc_stored, substr(m.payload,1,300) AS preview FROM raw_messages m"
            " LEFT JOIN instruments i ON i.id=m.instrument_id ORDER BY m.id DESC LIMIT ?",
            (q_int(c.q, "limit", 100, 1, 500),))

    def get_raw(c: Ctx):
        return row_or_404("SELECT * FROM raw_messages WHERE id=?", (int(c.p["id"]),), "message")

    # ---------------------------------------------------------------- reports
    def csv_report(c: Ctx):
        where, args = result_filters(c.q)
        rows = db.query(reports.RESULT_SELECT + f" WHERE {where} ORDER BY r.measured_at, r.id LIMIT 100000", args)
        audit.log(db, c.actor, "report.csv", "qc_result", "", f"{len(rows)} rows")
        return Response(reports.results_csv(rows), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="qc_results.csv"'})

    def summary_report(c: Ctx):
        days = q_int(c.q, "days", 30, 1, 366)
        return HTMLResponse(reports.summary_html(db, svc, days, c.actor))

    def health(c: Ctx):
        return {"status": "ok", "time": now_iso()}

    # ------------------------------------------------------------------ pages
    async def index(request: Request) -> Response:
        return FileResponse(os.path.join(STATIC_DIR, "index.html"), media_type="text/html")

    class SecurityHeaders(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            resp = await call_next(request)
            resp.headers["X-Content-Type-Options"] = "nosniff"
            resp.headers["X-Frame-Options"] = "DENY"
            resp.headers["Referrer-Policy"] = "no-referrer"
            resp.headers["Content-Security-Policy"] = CSP
            if request.url.path.startswith(("/api/", "/reports/")):
                resp.headers["Cache-Control"] = "no-store"
            return resp

    routes = [
        Route("/", index),
        route("/api/health", ["GET"], None, health),
        route("/api/login", ["POST"], None, login),
        route("/api/logout", ["POST"], "any", logout),
        route("/api/me", ["GET"], "any", me),
        route("/api/me/password", ["POST"], "any", change_password),
        route("/api/instruments", ["GET"], "read", list_instruments),
        route("/api/instruments", ["POST"], "admin", create_instrument, sync=True),
        route("/api/instruments/{id:int}", ["PATCH"], "admin", update_instrument, sync=True),
        route("/api/analytes", ["GET"], "read", list_analytes),
        route("/api/analytes", ["POST"], "configure_qc", create_analyte),
        route("/api/analytes/{id:int}", ["PATCH"], "configure_qc", update_analyte),
        route("/api/lots", ["GET"], "read", list_lots),
        route("/api/lots", ["POST"], "configure_qc", create_lot),
        route("/api/lots/{id:int}", ["PATCH"], "configure_qc", update_lot),
        route("/api/targets", ["GET"], "read", list_targets),
        route("/api/targets", ["POST"], "configure_qc", create_target),
        route("/api/targets/{id:int}", ["PATCH"], "configure_qc", update_target),
        route("/api/results", ["GET"], "read", list_results),
        route("/api/results/manual", ["POST"], "manual_entry", manual_result),
        route("/api/results/{id:int}/review", ["POST"], "review", review_result),
        route("/api/results/{id:int}/exclude", ["POST"], "exclude", exclude_result),
        route("/api/results/{id:int}/restore", ["POST"], "exclude", restore_result),
        route("/api/chart", ["GET"], "read", chart),
        route("/api/summary", ["GET"], "read", summary),
        route("/api/alerts", ["GET"], "read", list_alerts),
        route("/api/alerts/{id:int}/ack", ["POST"], "ack", ack_alert),
        route("/api/rules", ["GET"], "read", get_rules),
        route("/api/rules", ["PUT"], "configure_qc", put_rules),
        route("/api/users", ["GET"], "admin", list_users),
        route("/api/users", ["POST"], "admin", create_user),
        route("/api/users/{id:int}", ["PATCH"], "admin", update_user),
        route("/api/audit", ["GET"], "admin", list_audit),
        route("/api/audit/verify", ["GET"], "admin", verify_audit),
        route("/api/raw-messages", ["GET"], "admin", list_raw),
        route("/api/raw-messages/{id:int}", ["GET"], "admin", get_raw),
        route("/api/reports/results.csv", ["GET"], "read", csv_report),
        route("/reports/summary", ["GET"], "read", summary_report),
        Mount("/static", StaticFiles(directory=STATIC_DIR), name="static"),
    ]

    @asynccontextmanager
    async def lifespan(app: Starlette):
        if settings.start_listeners:
            await listeners.sync()
        yield
        await listeners.stop()
        db.close()

    app = Starlette(routes=routes, middleware=[Middleware(SecurityHeaders)], lifespan=lifespan)
    app.state.db, app.state.svc, app.state.listeners, app.state.settings = db, svc, listeners, settings
    return app
