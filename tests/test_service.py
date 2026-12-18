from qcint.parsers import astm


def msg(sample, tests, ts="20261029100000"):
    recs = ["H|\\^&|||X", "P|1", f"O|1|{sample}||^^^ALL|||{ts}"]
    for i, (code, val) in enumerate(tests, 1):
        recs.append(f"R|{i}|^^^{code}|{val}|mg/dL||N||F||||{ts}")
    recs.append("L|1|N")
    return "\r".join(recs) + "\r"


def test_in_control_result_is_accepted_and_z_computed(svc, world, db):
    out = svc.ingest_message(world["instrument"], msg("QC-L1", [("GLU", "102")]))
    assert out["qc_stored"] == 1
    r = db.one("SELECT * FROM qc_results")
    assert r["status"] == "accepted" and abs(r["z_score"] - 0.4) < 1e-9
    assert r["measured_at"] == "2026-10-29T04:30:00Z"            # 10:00 IST -> UTC


def test_patient_samples_are_not_stored(svc, world, db):
    out = svc.ingest_message(world["instrument"], msg("PATIENT-8812", [("GLU", "99")]))
    assert out["results"] == 1 and out["qc_stored"] == 0
    assert db.one("SELECT COUNT(*) n FROM qc_results")["n"] == 0
    assert db.one("SELECT COUNT(*) n FROM raw_messages")["n"] == 1


def test_1_3s_creates_alert(svc, world, db):
    svc.ingest_message(world["instrument"], msg("QC-L1", [("GLU", "120")]))   # z = +4
    r = db.one("SELECT * FROM qc_results")
    assert r["status"] == "rejected" and "1_3s" in r["rules"]
    alert = db.one("SELECT * FROM alerts")
    assert alert and alert["result_id"] == r["id"] and alert["acknowledged_at"] is None


def test_warning_has_no_alert(svc, world, db):
    svc.ingest_message(world["instrument"], msg("QC-L1", [("GLU", "111")]))   # z = +2.2
    assert db.one("SELECT status FROM qc_results")["status"] == "warning"
    assert db.one("SELECT COUNT(*) n FROM alerts")["n"] == 0


def test_r_4s_across_levels(svc, world, db):
    svc.ingest_message(world["instrument"], msg("QC-L1", [("GLU", "111")], "20261029100000"))   # +2.2
    svc.ingest_message(world["instrument"], msg("QC-L2", [("GLU", "227")], "20261029100100"))   # -2.3
    rows = db.query("SELECT status, rules FROM qc_results ORDER BY id")
    assert rows[0]["status"] == "warning"
    assert rows[1]["status"] == "rejected" and "R_4s" in rows[1]["rules"]


def test_duplicate_resend_is_ignored(svc, world, db):
    m = msg("QC-L1", [("GLU", "101")])
    assert svc.ingest_message(world["instrument"], m)["qc_stored"] == 1
    assert svc.ingest_message(world["instrument"], m)["qc_stored"] == 0
    assert db.one("SELECT COUNT(*) n FROM qc_results")["n"] == 1


def test_non_numeric_value_reported_not_stored(svc, world, db):
    out = svc.ingest_message(world["instrument"], msg("QC-L1", [("GLU", ">500"), ("GLU", "100.5")], "20261029100000"))
    assert out["qc_stored"] == 1 and any("non-numeric" in e for e in out["errors"])


def test_unmatched_target_is_stored_without_evaluation(svc, world, db):
    out = svc.ingest_message(world["instrument"], msg("QC-L1", [("UREA", "30")]))
    assert out["qc_stored"] == 1
    r = db.one("SELECT * FROM qc_results")
    assert r["status"] == "unmatched" and r["z_score"] is None
    assert db.one("SELECT code FROM analytes WHERE code='UREA'")          # auto-created


def test_future_timestamp_is_clamped(svc, world, db):
    svc.ingest_message(world["instrument"], msg("QC-L1", [("GLU", "100")], "20991231000000"))
    assert db.one("SELECT measured_at FROM qc_results")["measured_at"] < "2030"


def test_expired_lot_flags_warning(svc, world, db):
    db.execute("UPDATE control_lots SET expires_on='2026-01-01' WHERE id=?", (world["l1"],))
    svc.ingest_message(world["instrument"], msg("QC-L1", [("GLU", "100")]))
    r = db.one("SELECT * FROM qc_results")
    assert r["status"] == "warning" and "LOT_EXPIRED" in r["rules"]


def test_excluded_results_leave_history(svc, world, db):
    inst = world["instrument"]
    for i, v in enumerate(["107", "107", "107"]):                           # z=+1.4 x3
        svc.ingest_message(inst, msg("QC-L1", [("GLU", v)], f"2026102910{i:02d}00"))
    db.execute("UPDATE qc_results SET excluded=1 WHERE id=(SELECT MAX(id) FROM qc_results)")
    svc.ingest_message(inst, msg("QC-L1", [("GLU", "107")], "20261029101000"))
    assert db.one("SELECT status FROM qc_results ORDER BY id DESC LIMIT 1")["status"] == "accepted"   # only 3 in streak


def test_rules_can_be_reconfigured(svc, world, db):
    svc.set_rules({"1_2s": "reject"}, "tester")
    svc.ingest_message(world["instrument"], msg("QC-L1", [("GLU", "111")]))
    assert db.one("SELECT status FROM qc_results")["status"] == "rejected"
    assert db.one("SELECT COUNT(*) n FROM audit_log WHERE action='rules.update'")["n"] == 1


def test_manual_entry_and_stats(svc, world, db):
    res = svc.add_manual(world["instrument"]["id"], world["l1"], world["glu"], 103.0, "2026-10-29T05:00:00Z", "alice")
    assert res["status"] == "accepted"
    stats = svc.target_stats(days=3650)
    t1 = next(t for t in stats if t["id"] == world["t1"])
    assert t1["n"] == 1 and t1["last_value"] == 103.0
    assert db.one("SELECT source FROM qc_results")["source"] == "manual"


def test_audit_chain_detects_tampering(db):
    from qcint import audit
    for i in range(3):
        audit.log(db, "bob", "x", "e", i, "d")
    assert audit.verify(db)["ok"]
    db.execute("UPDATE audit_log SET detail='changed' WHERE id=2")
    assert audit.verify(db) == {"ok": False, "checked": 1, "broken_at": 2}
