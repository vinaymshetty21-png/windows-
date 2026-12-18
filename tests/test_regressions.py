"""Regression tests for bugs found in review."""
import asyncio
import sqlite3

import pytest

from qcint import westgard
from qcint.db import Database
from qcint.listeners import ListenerManager
from qcint.service import QCService

P = westgard.Point


def test_all_rules_off_means_nothing_fires():
    assert westgard.evaluate(P(3.5, 1), [], [], [], {}) == {}


def test_service_all_rules_off_accepts_gross_outlier(db, svc, world):
    svc.set_rules({k: "off" for k in westgard.DEFAULT_RULES}, "t")
    res = svc.add_manual(world["instrument"]["id"], world["l1"], world["glu"], 140, None, "t")  # z = +8
    assert res["status"] == "accepted" and res["rules"] == ""


def test_new_lot_can_reuse_sample_id_of_retired_lot(db):
    db.execute("INSERT INTO control_lots (name,lot_number,level,sample_id,active) VALUES ('M','A',1,'QC1',0)")
    db.execute("INSERT INTO control_lots (name,lot_number,level,sample_id) VALUES ('M','B',1,'qc1')")
    with pytest.raises(sqlite3.IntegrityError):       # but two ACTIVE lots may not share one
        db.execute("UPDATE control_lots SET active=1 WHERE lot_number='A'")


def test_old_database_is_migrated(tmp_path):
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE control_lots (id INTEGER PRIMARY KEY, name TEXT NOT NULL, lot_number TEXT NOT NULL,
            level INTEGER NOT NULL CHECK (level BETWEEN 1 AND 9),
            sample_id  TEXT NOT NULL UNIQUE COLLATE NOCASE, expires_on TEXT, active INTEGER NOT NULL DEFAULT 1);
        INSERT INTO control_lots (name,lot_number,level,sample_id) VALUES ('M','A',1,'QC1');""")
    conn.commit(); conn.close()
    db = Database(path)
    assert db.one("SELECT lot_number FROM control_lots WHERE sample_id='QC1'")["lot_number"] == "A"
    db.execute("UPDATE control_lots SET active=0")
    db.execute("INSERT INTO control_lots (name,lot_number,level,sample_id) VALUES ('M','B',1,'QC1')")
    db.close()
    Database(path).close()                            # reopening an already-migrated DB is a no-op


def test_manual_entry_on_inactive_lot_has_clear_error(db, svc, world):
    db.execute("UPDATE control_lots SET active=0 WHERE id=?", (world["l1"],))
    with pytest.raises(ValueError, match="inactive"):
        svc.add_manual(world["instrument"]["id"], world["l1"], world["glu"], 100, None, "t")


def test_disabling_instrument_with_live_connection_does_not_hang():
    async def scenario():
        db = Database(":memory:")
        db.execute("INSERT INTO instruments (code,name,protocol,port) VALUES ('I','I','ASTM',15561)")
        lm = ListenerManager(db, QCService(db), "127.0.0.1")
        await lm.sync()
        reader, writer = await asyncio.open_connection("127.0.0.1", 15561)
        await asyncio.sleep(0.2)
        db.execute("UPDATE instruments SET enabled=0")
        await asyncio.wait_for(lm.sync(), 3)          # used to block until the idle timeout
        assert not lm.is_listening(1)
        assert await asyncio.wait_for(reader.read(), 3) == b""   # server dropped the connection
        writer.close()
        await lm.stop()
    asyncio.run(scenario())


# ---- interfacing robustness -------------------------------------------------

def test_hl7_framer_accepts_fs_without_cr():
    from qcint.parsers import hl7
    f = hl7.MllpFramer()
    msgs = f.feed(b"\x0bMSH|^~\\&|A\rOBR|1\x1c" + b"\x0bMSH|^~\\&|B\x1c\r")
    assert [m.split("\r")[0][-1] for m in msgs] == ["A", "B"]


def test_hl7_framer_still_handles_standard_terminator_split_across_reads():
    from qcint.parsers import hl7
    f = hl7.MllpFramer()
    assert f.feed(b"\x0bMSH|^~\\&|A\x1c") == ["MSH|^~\\&|A"]
    assert f.feed(b"\r\x0bMSH|^~\\&|B\x1c\r") == ["MSH|^~\\&|B"]


def test_framers_report_when_no_framing_was_seen():
    from qcint.parsers import astm, hl7
    a, h = astm.AstmFramer(), hl7.MllpFramer()
    a.feed(b"H|\\^&|||X\rL|1|N\r")
    h.feed(b"MSH|^~\\&|X\r")
    assert not a.seen and not h.seen
    a.feed(b"\x05"); h.feed(b"\x0bMSH")
    assert a.seen and h.seen


def test_unmatched_sample_id_is_explained(svc, world):
    msg = "H|\\^&\rO|1|PATIENT-9||^^^GLU\rR|1|^^^GLU|100|mg/dL||N||F||||20261029100000\rL|1|N\r"
    res = svc.ingest_message(world["instrument"], msg)
    assert res["qc_stored"] == 0
    err = svc.db.one("SELECT error FROM raw_messages WHERE id=?", (res["raw_id"],))["error"]
    assert "PATIENT-9" in err and "control lot" in err


def test_record_unframed_is_visible(svc, world):
    svc.record_unframed(world["instrument"], b"MSH|^~\\&|X\rOBR|1\r", "10.0.0.5")
    row = svc.db.one("SELECT parse_ok, error, payload FROM raw_messages ORDER BY id DESC LIMIT 1")
    assert row["parse_ok"] == 0 and "framing" in row["error"] and row["payload"].startswith("MSH")
