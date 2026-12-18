"""Hash-chained audit log. Editing or deleting a row breaks verification."""
from __future__ import annotations

import hashlib

from .db import Database
from .timeutil import now_iso

GENESIS = "0" * 64


def _digest(prev: str, ts: str, actor: str, action: str, entity: str, entity_id: str, detail: str) -> str:
    material = "\x1f".join([prev, ts, actor, action, entity, entity_id, detail])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def log(db: Database, actor: str, action: str, entity: str = "", entity_id: object = "", detail: str = "") -> None:
    entity_id = str(entity_id)
    with db.tx():
        last = db.one("SELECT hash FROM audit_log ORDER BY id DESC LIMIT 1")
        prev = last["hash"] if last else GENESIS
        ts = now_iso()
        h = _digest(prev, ts, actor, action, entity, entity_id, detail)
        db.execute(
            "INSERT INTO audit_log (ts, actor, action, entity, entity_id, detail, prev_hash, hash)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (ts, actor, action, entity, entity_id, detail, prev, h),
        )


def verify(db: Database) -> dict:
    """Walk the chain; report the first broken row, if any."""
    prev = GENESIS
    count = 0
    for row in db.query("SELECT * FROM audit_log ORDER BY id"):
        expected = _digest(prev, row["ts"], row["actor"], row["action"], row["entity"], row["entity_id"], row["detail"])
        if row["prev_hash"] != prev or row["hash"] != expected:
            return {"ok": False, "checked": count, "broken_at": row["id"]}
        prev = row["hash"]
        count += 1
    return {"ok": True, "checked": count, "broken_at": None}
