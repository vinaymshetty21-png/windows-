"""Live tests: real uvicorn server, real TCP listeners, real HTTP."""
import http.cookiejar
import json
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest
import uvicorn

from qcint import auth
from qcint.app import create_app
from qcint.config import Settings
from qcint.db import Database
from qcint.parsers import astm, hl7
from qcint.reports import _safe_cell


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Client:
    def __init__(self, base):
        self.base = base
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method, path, body=None, csrf=True):
        headers = {"Content-Type": "application/json"}
        if csrf:
            headers["X-Requested-With"] = "qcint"
        req = urllib.request.Request(self.base + path, method=method, headers=headers,
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with self.opener.open(req, timeout=10) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if r.headers.get_content_type() == "application/json" else raw.decode())
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, raw.decode()

    def login(self, user, password="long-enough-pass-1"):
        return self.call("POST", "/api/login", {"username": user, "password": password})


@pytest.fixture(scope="module")
def live(tmp_path_factory):
    db = Database(str(tmp_path_factory.mktemp("db") / "t.db"))
    ports = {"astm": free_port(), "hl7": free_port(), "locked": free_port()}
    for name, role in (("admin", "admin"), ("sup", "supervisor"), ("tech", "technologist"), ("view", "viewer"), ("victim", "viewer")):
        auth.create_user(db, name, "long-enough-pass-1", role)
    db.execute("INSERT INTO instruments (code,name,protocol,port,timezone) VALUES ('A','Astm One','ASTM',?,'UTC')", (ports["astm"],))
    db.execute("INSERT INTO instruments (code,name,protocol,port,timezone) VALUES ('H','Hl7 One','HL7',?,'UTC')", (ports["hl7"],))
    db.execute("INSERT INTO instruments (code,name,protocol,port,allowed_host,timezone) VALUES ('L','Locked','ASTM',?,'10.9.9.9','UTC')", (ports["locked"],))
    glu = db.execute("INSERT INTO analytes (code,name,unit) VALUES ('GLU','Glucose','mg/dL')").lastrowid
    lot = db.execute("INSERT INTO control_lots (name,lot_number,level,sample_id) VALUES ('Chem','L1',1,'QC-1')").lastrowid
    for inst in db.query("SELECT id FROM instruments"):
        db.execute("INSERT INTO qc_targets (lot_id,analyte_id,instrument_id,mean,sd) VALUES (?,?,?,100,5)", (lot, glu, inst["id"]))

    web = free_port()
    settings = Settings(db_path=":memory:", web_host="127.0.0.1", web_port=web, listen_host="127.0.0.1")
    app = create_app(settings, db)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=web, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    yield {"base": f"http://127.0.0.1:{web}", "ports": ports, "db": db, "ids": {"glu": glu, "lot": lot}}
    server.should_exit = True
    t.join(timeout=10)


def astm_msg(value, sample="QC-1", ts="20261029100000"):
    return "\r".join(["H|\\^&|||T", f"O|1|{sample}||^^^GLU|||{ts}", f"R|1|^^^GLU|{value}|mg/dL||N||F||||{ts}", "L|1|N"]) + "\r"


def hl7_msg(value, sample="QC-1", ts="20261029100100", mtype="ORU^R01"):
    return "\r".join([f"MSH|^~\\&|T|LAB|QCINT|LAB|{ts}||{mtype}|C{ts}{value}|P|2.5", f"OBR|1||{sample}|QC|||{ts}",
                      f"OBX|1|NM|GLU||{value}|mg/dL|||||F|||{ts}"]) + "\r"


def wait_for(fn, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


def test_auth_csrf_and_roles(live):
    c = Client(live["base"])
    assert c.call("GET", "/api/results")[0] == 401
    assert c.call("POST", "/api/login", {"username": "admin", "password": "long-enough-pass-1"}, csrf=False)[0] == 403
    assert c.login("admin", "wrong-password")[0] == 401
    status, body = c.login("view")
    assert status == 200 and body["user"]["role"] == "viewer"
    assert c.call("GET", "/api/results")[0] == 200
    assert c.call("GET", "/api/users")[0] == 403
    assert c.call("POST", "/api/targets", {"lot_id": 1})[0] == 403
    assert c.call("POST", "/api/logout", {})[0] == 200
    assert c.call("GET", "/api/me")[0] == 401


def test_lockout_after_repeated_failures(live):
    c = Client(live["base"])
    for _ in range(5):
        assert c.login("victim", "bad-password-xx")[0] == 401
    status, body = c.login("victim")                     # correct password, but locked
    assert status == 401 and "locked" in body["error"]


def test_security_headers_present(live):
    req = urllib.request.Request(live["base"] + "/")
    with urllib.request.urlopen(req) as r:
        h = r.headers
        assert "script-src 'self'" in h["Content-Security-Policy"] and h["X-Frame-Options"] == "DENY"
        assert b"QC Interface" in r.read()


def test_astm_over_tcp_with_nak_retry(live):
    port = live["ports"]["astm"]
    frame = astm.build_frames(astm_msg(101.5))[0]
    bad = bytearray(frame)
    bad[3] ^= 0x01                                        # corrupt payload -> checksum mismatch
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(bytes([astm.ENQ])); assert s.recv(1)[0] == astm.ACK
        s.sendall(bytes(bad)); assert s.recv(1)[0] == astm.NAK
        s.sendall(frame); assert s.recv(1)[0] == astm.ACK
        s.sendall(bytes([astm.EOT]))
    c = Client(live["base"]); c.login("tech")
    res = wait_for(lambda: c.call("GET", "/api/results?instrument_id=1")[1]["results"])
    assert res[0]["value"] == 101.5 and res[0]["status"] == "accepted"


def test_hl7_over_tcp_ack_and_rejection_workflow(live):
    port = live["ports"]["hl7"]

    def send(msg):
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
            s.sendall(hl7.wrap(msg))
            framer, out = hl7.MllpFramer(), []
            while not out:
                out = framer.feed(s.recv(4096))
            return out[0]

    assert "MSA|AA|" in send(hl7_msg(99.0))
    assert "MSA|AR|" in send(hl7_msg(99.0, mtype="ADT^A01"))     # unsupported type rejected
    assert "MSA|AA|" in send(hl7_msg(125.0, ts="20261029100200"))  # z = +5 -> reject

    tech = Client(live["base"]); tech.login("tech")
    alerts = wait_for(lambda: tech.call("GET", "/api/alerts?open=1")[1])
    aid = alerts[0]["id"]
    assert "1_3s" in alerts[0]["rules"]
    assert tech.call("POST", f"/api/alerts/{aid}/ack", {})[0] == 400            # corrective action required
    assert tech.call("POST", f"/api/alerts/{aid}/ack", {"note": "Reran control after recalibration"})[0] == 200
    assert tech.call("POST", f"/api/alerts/{aid}/ack", {"note": "again"})[0] == 409

    # technologists may not exclude results; supervisors may, with a reason
    rid = alerts[0]["result_id"]
    assert tech.call("POST", f"/api/results/{rid}/exclude", {"reason": "x"})[0] == 403
    sup = Client(live["base"]); sup.login("sup")
    assert sup.call("POST", f"/api/results/{rid}/exclude", {})[0] == 400
    assert sup.call("POST", f"/api/results/{rid}/exclude", {"reason": "Sample mix-up"})[0] == 200
    visible = sup.call("GET", "/api/results?instrument_id=2")[1]["results"]
    assert rid not in [r["id"] for r in visible]
    assert rid in [r["id"] for r in sup.call("GET", "/api/results?instrument_id=2&include_excluded=1")[1]["results"]]


def test_unlisted_host_is_refused(live):
    # The 'Locked' instrument only accepts 10.9.9.9; localhost must be dropped without an ACK.
    with socket.create_connection(("127.0.0.1", live["ports"]["locked"]), timeout=5) as s:
        s.sendall(bytes([astm.ENQ]))
        assert s.recv(1) == b""
    admin = Client(live["base"]); admin.login("admin")
    log = admin.call("GET", "/api/audit")[1]
    assert any(e["action"] == "connection.rejected" for e in log)


def test_manual_entry_chart_summary_and_csv(live):
    ids = live["ids"]
    tech = Client(live["base"]); tech.login("tech")
    st, body = tech.call("POST", "/api/results/manual", {"instrument_id": 1, "lot_id": ids["lot"], "analyte_id": ids["glu"], "value": 104})
    assert st == 200 and body["status"] == "accepted"
    assert tech.call("POST", "/api/results/manual", {"instrument_id": 1, "lot_id": ids["lot"], "analyte_id": ids["glu"], "value": "abc"})[0] == 400
    st, chart = tech.call("GET", f"/api/chart?instrument_id=1&analyte_id={ids['glu']}&days=7")
    assert st == 200 and chart["levels"][0]["points"]
    st, summ = tech.call("GET", "/api/summary?days=7")
    assert st == 200 and summ["targets"][0]["n"] >= 1
    st, csv_text = tech.call("GET", "/api/reports/results.csv")
    assert st == 200 and csv_text.startswith("measured_at,instrument")
    st, page = tech.call("GET", "/reports/summary?days=7")
    assert st == 200 and "QC summary report" in page


def test_admin_user_management_guards(live):
    admin = Client(live["base"]); admin.login("admin")
    assert admin.call("POST", "/api/users", {"username": "x", "password": "short", "role": "viewer"})[0] == 400
    st, body = admin.call("GET", "/api/users")
    me = next(u for u in body if u["username"] == "admin")
    assert admin.call("PATCH", f"/api/users/{me['id']}", {"role": "viewer"})[0] == 409        # last admin
    assert admin.call("PATCH", f"/api/users/{me['id']}", {"active": False})[0] == 409
    assert admin.call("GET", "/api/audit/verify")[1]["ok"] is True


def test_new_instrument_starts_listener_without_restart(live):
    admin = Client(live["base"]); admin.login("admin")
    port = free_port()
    st, _ = admin.call("POST", "/api/instruments", {"code": "N", "name": "New", "protocol": "ASTM", "port": port, "timezone": "Asia/Kolkata"})
    assert st == 200
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(bytes([astm.ENQ])); assert s.recv(1)[0] == astm.ACK
    assert admin.call("POST", "/api/instruments", {"code": "Z", "name": "Bad", "protocol": "ASTM", "port": free_port(), "timezone": "Mars/Base"})[0] == 400


def test_csv_formula_injection_is_neutralised():
    assert _safe_cell("=HYPERLINK(\"http://evil\")") == "'=HYPERLINK(\"http://evil\")"
    assert _safe_cell("+1") == "'+1" and _safe_cell("@x") == "'@x" and _safe_cell("normal") == "normal"
    assert _safe_cell(12.5) == 12.5


def test_astm_frames_all_numbered_one_are_not_dropped(live):
    """Some senders number every frame '1'; only an identical repeat is a retransmission."""
    port, db = live["ports"]["astm"], live["db"]
    before = db.one("SELECT COUNT(*) AS n FROM qc_results WHERE value IN (91.5, 92.5)")["n"]
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(bytes([astm.ENQ])); assert sock.recv(1)[0] == astm.ACK
        recs = ["H|\\^&|||T", "O|1|QC-1||^^^GLU|||20261029110000",
                "R|1|^^^GLU|91.5|mg/dL||N||F||||20261029110000", "R|2|^^^GLU|92.5|mg/dL||N||F||||20261029110001", "L|1|N"]
        for rec in recs:
            body = b"1" + (rec + "\r").encode() + bytes([astm.ETX])
            sock.sendall(bytes([astm.STX]) + body + astm.checksum(body).encode() + b"\r\n")
            assert sock.recv(1)[0] == astm.ACK
        sock.sendall(bytes([astm.EOT]))
    wait_for(lambda: db.one("SELECT COUNT(*) AS n FROM qc_results WHERE value IN (91.5, 92.5)")["n"] == before + 2)


def test_hl7_without_trailing_cr_is_acknowledged(live):
    port, db = live["ports"]["hl7"], live["db"]
    msg = hl7_msg(93.5, ts="20261029120000")
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(bytes([hl7.VT]) + msg.encode() + bytes([hl7.FS]))      # <FS> only
        reply = hl7.MllpFramer().feed(sock.recv(4096))
    assert reply and "MSA|AA" in reply[0]
    wait_for(lambda: db.one("SELECT 1 FROM qc_results WHERE value = 93.5"))


def test_unframed_hl7_is_recorded_not_silently_lost(live):
    port, db = live["ports"]["hl7"], live["db"]
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(hl7_msg(94.5, ts="20261029130000").encode())           # no MLLP wrapper
    row = wait_for(lambda: db.one("SELECT parse_ok, error FROM raw_messages WHERE parse_ok = 0 AND error LIKE '%framing%'"))
    assert "MLLP" in row["error"]
