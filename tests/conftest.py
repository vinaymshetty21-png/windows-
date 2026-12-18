import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from qcint.db import Database
from qcint.service import QCService


@pytest.fixture
def db():
    d = Database(":memory:")
    yield d
    d.close()


@pytest.fixture
def svc(db):
    return QCService(db, run_window_minutes=60)


@pytest.fixture
def world(db):
    """One ASTM instrument, glucose, two control levels with targets (mean 100/250, sd 5/10)."""
    inst = db.execute(
        "INSERT INTO instruments (code, name, protocol, port, timezone) VALUES ('A1','Analyzer 1','ASTM',15501,'Asia/Kolkata')"
    ).lastrowid
    glu = db.execute("INSERT INTO analytes (code, name, unit) VALUES ('GLU','Glucose','mg/dL')").lastrowid
    l1 = db.execute("INSERT INTO control_lots (name, lot_number, level, sample_id) VALUES ('Chem','L100',1,'QC-L1')").lastrowid
    l2 = db.execute("INSERT INTO control_lots (name, lot_number, level, sample_id) VALUES ('Chem','L200',2,'QC-L2')").lastrowid
    t1 = db.execute("INSERT INTO qc_targets (lot_id, analyte_id, instrument_id, mean, sd) VALUES (?,?,?,100,5)", (l1, glu, inst)).lastrowid
    t2 = db.execute("INSERT INTO qc_targets (lot_id, analyte_id, instrument_id, mean, sd) VALUES (?,?,?,250,10)", (l2, glu, inst)).lastrowid
    return {"instrument": db.one("SELECT * FROM instruments WHERE id=?", (inst,)),
            "glu": glu, "l1": l1, "l2": l2, "t1": t1, "t2": t2}
