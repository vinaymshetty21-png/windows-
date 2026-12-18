"""Core QC pipeline: parse instrument messages, match to controls, evaluate rules, raise alerts."""
from __future__ import annotations

import json
import math
import statistics
from datetime import timedelta

from . import audit, westgard
from .db import Database
from .parsers import ParsedResult, parse_message
from .timeutil import localize, now_iso, now_utc, parse_iso, to_iso

HISTORY_LIMIT = 20


class QCService:
    def __init__(self, db: Database, run_window_minutes: int = 60):
        self.db = db
        self.run_window = timedelta(minutes=run_window_minutes)

    # ------------------------------------------------------------------ rules
    def get_rules(self) -> dict[str, str]:
        row = self.db.one("SELECT value FROM settings WHERE key = 'westgard_rules'")
        if row:
            try:
                data = json.loads(row["value"])
                return {k: v for k, v in data.items() if k in westgard.DEFAULT_RULES and v in ("warning", "reject", "off")}
            except (ValueError, AttributeError):
                pass
        return dict(westgard.DEFAULT_RULES)

    def set_rules(self, rules: dict[str, str], actor: str) -> dict[str, str]:
        clean = {}
        for name in westgard.DEFAULT_RULES:
            val = rules.get(name, westgard.DEFAULT_RULES[name])
            if val not in ("warning", "reject", "off"):
                raise ValueError(f"rule {name}: value must be warning, reject or off")
            clean[name] = val
        with self.db.tx():
            self.db.execute(
                "INSERT INTO settings (key, value) VALUES ('westgard_rules', ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (json.dumps(clean),),
            )
            audit.log(self.db, actor, "rules.update", "settings", "westgard_rules", json.dumps(clean))
        return clean

    # -------------------------------------------------------------- ingestion
    def ingest_message(self, instrument: dict, payload: str, remote_addr: str = "") -> dict:
        """Store a raw instrument message and process every QC result in it."""
        received = now_iso()
        # The raw message is committed first so it is never lost, even if processing fails.
        with self.db.tx():
            cur = self.db.execute(
                "INSERT INTO raw_messages (received_at, instrument_id, protocol, remote_addr, payload)"
                " VALUES (?,?,?,?,?)",
                (received, instrument["id"], instrument["protocol"], remote_addr, payload[:200_000]),
            )
            raw_id = int(cur.lastrowid)
            self.db.execute("UPDATE instruments SET last_message_at=? WHERE id=?", (received, instrument["id"]))

        try:
            outcome = parse_message(instrument["protocol"], payload)
            stored, errors = 0, list(outcome.errors)
            unmatched: list[str] = []
            with self.db.tx():
                for rec in outcome.results:
                    try:
                        self.db.execute("SAVEPOINT rec")
                        res = self._process(instrument, rec, raw_id, "instrument")
                        self.db.execute("RELEASE rec")
                    except ValueError as exc:
                        self.db.execute("ROLLBACK TO rec")
                        self.db.execute("RELEASE rec")
                        errors.append(f"{rec.analyte_code}: {exc}")
                        continue
                    if res is None and rec.sample_id and rec.sample_id not in unmatched:
                        unmatched.append(rec.sample_id)
                    if res and not res.get("duplicate"):
                        stored += 1
        except Exception as exc:                       # nothing from this message was committed
            self.db.execute("UPDATE raw_messages SET parse_ok=0, error=? WHERE id=?",
                            (f"processing failed: {exc}"[:1000], raw_id))
            raise

        if unmatched and stored == 0:
            # Not an error (patient samples arrive on the same port), but it is the usual reason a control
            # "isn't arriving", so say it where the person debugging will look.
            errors.append("not stored: sample ID " + ", ".join(repr(u) for u in unmatched[:3])
                          + " matches no active control lot (Setup > Control lots > Sample ID)")
        self.db.execute(
            "UPDATE raw_messages SET parse_ok=?, error=?, results_found=?, qc_stored=? WHERE id=?",
            (1 if outcome.ok else 0, "; ".join(errors)[:1000], len(outcome.results), stored, raw_id),
        )
        return {"raw_id": raw_id, "ok": outcome.ok, "results": len(outcome.results), "qc_stored": stored, "errors": errors}

    def record_unframed(self, instrument: dict, data: bytes, remote_addr: str = "") -> None:
        """Keep a sample of a byte stream that never formed a valid ASTM/MLLP message, so it shows up in
        Administration > Instrument messages instead of vanishing."""
        proto = instrument["protocol"]
        hint = ("expected ENQ (0x05) / STX (0x02) framing" if proto == "ASTM"
                else "expected MLLP framing: <VT> (0x0B) before and <FS> (0x1C) after each message")
        with self.db.tx():
            self.db.execute(
                "INSERT INTO raw_messages (received_at, instrument_id, protocol, remote_addr, payload, parse_ok, error)"
                " VALUES (?,?,?,?,?,0,?)",
                (now_iso(), instrument["id"], proto, remote_addr, data.decode("utf-8", "replace"),
                 f"data received but not valid {proto} framing ({hint}); check the instrument's protocol/"
                 f"port settings"),
            )
            self.db.execute("UPDATE instruments SET last_message_at=? WHERE id=?", (now_iso(), instrument["id"]))

    def add_manual(self, instrument_id: int, lot_id: int, analyte_id: int, value: float,
                   measured_at: str | None, actor: str) -> dict:
        instrument = self.db.one("SELECT * FROM instruments WHERE id=?", (instrument_id,))
        lot = self.db.one("SELECT * FROM control_lots WHERE id=?", (lot_id,))
        analyte = self.db.one("SELECT * FROM analytes WHERE id=?", (analyte_id,))
        if not (instrument and lot and analyte):
            raise ValueError("unknown instrument, lot or analyte")
        if not lot["active"]:
            raise ValueError("this control lot is inactive; activate it or pick another lot")
        when = parse_iso(measured_at) if measured_at else now_utc()
        rec = ParsedResult(sample_id=lot["sample_id"], analyte_code=analyte["code"], value_text=repr(float(value)),
                           unit=analyte["unit"], measured_at=when.replace(tzinfo=None))
        # Manual timestamps are given in UTC, so localise as UTC rather than instrument time.
        with self.db.tx():
            res = self._process(dict(instrument, timezone="UTC"), rec, None, "manual")
            if res is None:
                raise ValueError("result could not be matched to a control lot")
            if res.get("duplicate"):
                raise ValueError("an identical result already exists")
            audit.log(self.db, actor, "result.manual", "qc_result", res["id"],
                      f"{analyte['code']}={value} lot={lot['lot_number']} status={res['status']}")
        return res

    # --------------------------------------------------------------- pipeline
    def _history(self, sql_where: str, params: tuple, measured: str) -> list[westgard.Point]:
        rows = self.db.query(
            "SELECT r.z_score AS z, l.level AS level FROM qc_results r"
            " JOIN qc_targets t ON t.id = r.target_id JOIN control_lots l ON l.id = t.lot_id"
            f" WHERE {sql_where} AND r.excluded = 0 AND r.z_score IS NOT NULL AND r.measured_at <= ?"
            " ORDER BY r.measured_at DESC, r.id DESC LIMIT ?",
            params + (measured, HISTORY_LIMIT),
        )
        return [westgard.Point(r["z"], r["level"]) for r in reversed(rows)]

    def _run_others(self, instrument_id: int, analyte_id: int, level: int, measured: str) -> list[westgard.Point]:
        t = parse_iso(measured)
        lo, hi = to_iso(t - self.run_window), to_iso(t + self.run_window)
        rows = self.db.query(
            "SELECT r.z_score AS z, l.level AS level, r.measured_at FROM qc_results r"
            " JOIN qc_targets t ON t.id = r.target_id JOIN control_lots l ON l.id = t.lot_id"
            " WHERE t.instrument_id=? AND t.analyte_id=? AND t.active=1 AND l.level != ? AND r.excluded=0"
            " AND r.z_score IS NOT NULL AND r.measured_at BETWEEN ? AND ?"
            " ORDER BY r.measured_at, r.id",
            (instrument_id, analyte_id, level, lo, hi),
        )
        latest: dict[int, westgard.Point] = {}
        for r in rows:                      # keep the most recent point per other level
            latest[r["level"]] = westgard.Point(r["z"], r["level"])
        return list(latest.values())

    def _process(self, instrument: dict, rec: ParsedResult, raw_id: int | None, source: str) -> dict | None:
        """Handle one parsed result. Returns None when it is not a QC result."""
        if not rec.sample_id:
            return None
        lot = self.db.one("SELECT * FROM control_lots WHERE sample_id = ? AND active = 1", (rec.sample_id,))
        if not lot:
            return None                      # patient sample or unknown control: not stored

        try:
            value = float(rec.value_text.replace(",", "."))
        except ValueError:
            raise ValueError(f"non-numeric value {rec.value_text[:20]!r}")
        if not math.isfinite(value):
            raise ValueError("non-finite value")

        analyte = self.db.one("SELECT * FROM analytes WHERE code = ?", (rec.analyte_code,))
        if not analyte:
            code = rec.analyte_code[:32]
            cur = self.db.execute(
                "INSERT INTO analytes (code, name, unit) VALUES (?,?,?)",
                (code, rec.analyte_name or code, rec.unit[:16]),
            )
            analyte = self.db.one("SELECT * FROM analytes WHERE id = ?", (cur.lastrowid,))

        received = now_utc()
        measured_dt = localize(rec.measured_at, instrument["timezone"]) if rec.measured_at else received
        if measured_dt > received + timedelta(days=1):
            measured_dt = received          # instrument clock is wrong; do not poison the history
        measured = to_iso(measured_dt)

        target = self.db.one(
            "SELECT * FROM qc_targets WHERE lot_id=? AND analyte_id=? AND instrument_id=? AND active=1",
            (lot["id"], analyte["id"], instrument["id"]),
        )

        z, violations, status = None, {}, "unmatched"
        if target:
            z = (value - target["mean"]) / target["sd"]
            point = westgard.Point(z, lot["level"])
            violations = westgard.evaluate(
                point,
                self._history("r.target_id = ?", (target["id"],), measured),
                self._history("t.instrument_id = ? AND t.analyte_id = ? AND t.active = 1",
                              (instrument["id"], analyte["id"]), measured),
                self._run_others(instrument["id"], analyte["id"], lot["level"], measured),
                {k: v for k, v in self.get_rules().items() if v != "off"},
            )
            status = westgard.overall_status(violations)

        rules_txt = ",".join(sorted(violations))
        if lot["expires_on"] and measured[:10] > lot["expires_on"]:
            rules_txt = ",".join(filter(None, [rules_txt, "LOT_EXPIRED"]))
            if status == "accepted":
                status = "warning"

        cur = self.db.execute(
            "INSERT INTO qc_results (instrument_id, analyte_id, lot_id, target_id, raw_message_id, source, sample_id,"
            " measured_at, received_at, value, unit, instrument_flags, z_score, status, rules)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            (instrument["id"], analyte["id"], lot["id"], target["id"] if target else None, raw_id, source,
             rec.sample_id, measured, to_iso(received), value, rec.unit[:16] or analyte["unit"], rec.flags[:20],
             z, status, rules_txt),
        )
        if cur.rowcount == 0:
            return {"duplicate": True}
        result_id = int(cur.lastrowid)

        if status == "rejected":
            msg = (f"{analyte['code']} on {instrument['name']} ({lot['name']} L{lot['level']}, lot {lot['lot_number']}): "
                   f"{rules_txt} violated, z = {z:+.2f}")
            self.db.execute(
                "INSERT INTO alerts (created_at, result_id, rules, message) VALUES (?,?,?,?)",
                (now_iso(), result_id, rules_txt, msg),
            )
        return {"id": result_id, "status": status, "z_score": z, "rules": rules_txt}

    # ------------------------------------------------------------- statistics
    def target_stats(self, days: int = 30, instrument_id: int | None = None) -> list[dict]:
        since = to_iso(now_utc() - timedelta(days=days))
        where, params = "t.active = 1", []
        if instrument_id:
            where += " AND t.instrument_id = ?"
            params.append(instrument_id)
        targets = self.db.query(
            "SELECT t.id, t.mean, t.sd, t.instrument_id, t.analyte_id, i.name AS instrument, i.code AS instrument_code,"
            " a.code AS analyte, a.name AS analyte_name, a.unit, a.decimals, l.level, l.lot_number, l.name AS lot_name,"
            " l.expires_on FROM qc_targets t JOIN instruments i ON i.id=t.instrument_id"
            " JOIN analytes a ON a.id=t.analyte_id JOIN control_lots l ON l.id=t.lot_id"
            f" WHERE {where} ORDER BY i.name, a.code, l.level",
            params,
        )
        for t in targets:
            rows = self.db.query(
                "SELECT value, z_score, status, measured_at, id FROM qc_results"
                " WHERE target_id=? AND excluded=0 AND measured_at >= ? ORDER BY measured_at",
                (t["id"], since),
            )
            vals = [r["value"] for r in rows]
            t["n"] = len(vals)
            t["observed_mean"] = statistics.fmean(vals) if vals else None
            t["observed_sd"] = statistics.stdev(vals) if len(vals) > 1 else None
            t["cv_pct"] = (t["observed_sd"] / t["observed_mean"] * 100) if t["observed_sd"] and t["observed_mean"] else None
            t["bias_pct"] = ((t["observed_mean"] - t["mean"]) / t["mean"] * 100) if vals and t["mean"] else None
            t["rejected"] = sum(1 for r in rows if r["status"] == "rejected")
            t["warnings"] = sum(1 for r in rows if r["status"] == "warning")
            last = rows[-1] if rows else None
            t["last_status"] = last["status"] if last else None
            t["last_value"] = last["value"] if last else None
            t["last_z"] = last["z_score"] if last else None
            t["last_at"] = last["measured_at"] if last else None
        return targets
