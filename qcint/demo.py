"""Demo data: two instruments, four analytes, two control levels and a backfilled history
with a few deliberate QC problems so the dashboard has something to show.

Demo users are created with the password printed at the end. Do NOT run this on a real system.
"""
from __future__ import annotations

import random
from datetime import timedelta

from . import auth
from .db import Database
from .service import QCService
from .timeutil import now_utc

ANALYTES = [  # code, name, unit, decimals, (L1 mean, sd), (L2 mean, sd)
    ("GLU", "Glucose", "mg/dL", 1, (95.0, 2.5), (260.0, 6.5)),
    ("CREA", "Creatinine", "mg/dL", 2, (1.0, 0.04), (4.2, 0.15)),
    ("NA", "Sodium", "mmol/L", 1, (138.0, 1.5), (152.0, 1.8)),
    ("K", "Potassium", "mmol/L", 2, (4.0, 0.12), (6.5, 0.2)),
]


def _astm(sample: str, code: str, value: float, unit: str, when) -> str:
    ts = when.strftime("%Y%m%d%H%M%S")
    return "\r".join([f"H|\\^&|||Demo", "P|1", f"O|1|{sample}||^^^{code}|||{ts}",
                      f"R|1|^^^{code}|{value}|{unit}||N||F||||{ts}", "L|1|N"]) + "\r"


def _hl7(sample: str, code: str, value: float, unit: str, when) -> str:
    ts = when.strftime("%Y%m%d%H%M%S")
    return "\r".join([f"MSH|^~\\&|DEMO|LAB|QCINT|LAB|{ts}||ORU^R01|M{ts}{code}|P|2.5", f"OBR|1||{sample}|QC|||{ts}",
                      f"OBX|1|NM|{code}||{value}|{unit}|||||F|||{ts}"]) + "\r"


def seed(db: Database, days: int = 30, password: str = "demo-password-123") -> None:
    rng = random.Random(42)
    svc = QCService(db)
    with db.tx():
        for name, role in (("tech", "technologist"), ("super", "supervisor"), ("viewer", "viewer")):
            if not db.one("SELECT 1 FROM users WHERE username=?", (name,)):
                auth.create_user(db, name, password, role, name.title())
        if not db.one("SELECT 1 FROM instruments LIMIT 1"):
            db.execute("INSERT INTO instruments (code,name,protocol,port,timezone) VALUES ('CHEM1','Chemistry Analyzer 1','ASTM',15001,'Asia/Kolkata')")
            db.execute("INSERT INTO instruments (code,name,protocol,port,timezone) VALUES ('CHEM2','Chemistry Analyzer 2','HL7',15002,'Asia/Kolkata')")
            for code, name, unit, dec, l1, l2 in ANALYTES:
                aid = db.execute("INSERT INTO analytes (code,name,unit,decimals) VALUES (?,?,?,?)", (code, name, unit, dec)).lastrowid
                for level, (mean, sd) in ((1, l1), (2, l2)):
                    sample = f"QC-L{level}"
                    lot = db.one("SELECT id FROM control_lots WHERE sample_id=?", (sample,))
                    lot_id = lot["id"] if lot else db.execute(
                        "INSERT INTO control_lots (name, lot_number, level, sample_id) VALUES ('Multiqual', ?, ?, ?)",
                        (f"MQ{level}-2610", level, sample)).lastrowid
                    for inst in db.query("SELECT id FROM instruments"):
                        db.execute("INSERT INTO qc_targets (lot_id, analyte_id, instrument_id, mean, sd) VALUES (?,?,?,?,?)",
                                   (lot_id, aid, inst["id"], mean, sd))

    instruments = db.query("SELECT * FROM instruments ORDER BY id")
    start = now_utc() - timedelta(days=days)
    n = 0
    for day in range(days):
        for hour in (8, 14):                       # two QC runs a day
            run_time = (start + timedelta(days=day)).replace(hour=hour - 5, minute=30)   # IST hour -> stored as UTC
            for inst in instruments:
                local = run_time + timedelta(hours=5, minutes=30)
                build = _astm if inst["protocol"] == "ASTM" else _hl7
                for code, _, unit, _, l1, l2 in ANALYTES:
                    for level, (mean, sd) in ((1, l1), (2, l2)):
                        offset = 0.0
                        age = days - day                       # days ago
                        if inst["code"] == "CHEM1" and code == "GLU" and age <= 6:
                            offset = 1.4 * sd * min(1.0, (7 - age) / 3)   # drift upward -> 4_1s / 10_x
                        if inst["code"] == "CHEM2" and code == "K" and age == 3 and hour == 14:
                            offset = 3.4 * sd                       # one gross error -> 1_3s
                        if inst["code"] == "CHEM2" and code == "CREA" and age == 10 and hour == 8:
                            offset = 2.3 * sd * (1 if level == 1 else -1)   # opposite sides -> R_4s
                        value = round(rng.gauss(mean + offset, sd * 0.7), 3)
                        local_t = local + timedelta(minutes=level)
                        msg = build(f"QC-L{level}", code, value, unit, local_t)
                        out = svc.ingest_message(inst, msg, "demo")
                        n += out["qc_stored"]
    print(f"Seeded demo data: {n} QC results over {days} days.")
    print(f"Demo users: tech / super / viewer, password: {password}  (demo only!)")
