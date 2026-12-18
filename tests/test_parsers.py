from qcint.parsers import astm, hl7


def frames_to_events(message: str, chunk: int = 7):
    framer = astm.AstmFramer()
    wire = b"".join(astm.build_frames(message))
    events = []
    for i in range(0, len(wire), chunk):          # feed in tiny pieces to test reassembly
        events += framer.feed(wire[i:i + chunk])
    return events


ASTM_MSG = "\r".join([
    "H|\\^&|||Analyzer^1.0|||||||P|1|20261029100000",
    "P|1",
    "O|1|QC-L1||^^^GLU|||20261029095500",
    "R|1|^^^GLU|102.5|mg/dL|70^110|N||F||||20261029095800",
    "R|2|^^^CREA|1.05|mg/dL||N||F||||20261029095900",
    "R|3|^^^NA|>200|mmol/L||H||X||||",
    "L|1|N",
]) + "\r"


def test_astm_checksum_known_value():
    assert astm.checksum(b"1ABC\x03") == f"{(0x31 + 0x41 + 0x42 + 0x43 + 3) % 256:02X}"


def test_astm_frames_roundtrip_and_multiframe():
    long_msg = ASTM_MSG * 12                      # forces ETB continuation frames
    events = frames_to_events(long_msg)
    frames = [e for e in events if e.kind == "frame"]
    assert len(frames) > 1
    assert all(e.checksum_ok for e in frames)
    assert [e.final for e in frames][-1] is True and not frames[0].final
    assert "".join(e.text for e in frames) == long_msg


def test_astm_bad_checksum_detected():
    wire = bytearray(astm.build_frames(ASTM_MSG)[0])
    wire[5] ^= 0x01                               # corrupt a payload byte
    events = astm.AstmFramer().feed(bytes(wire))
    assert events and not events[0].checksum_ok


def test_astm_enq_eot_events():
    events = astm.AstmFramer().feed(bytes([astm.ENQ]) + b"junk" + bytes([astm.EOT]))
    assert [e.kind for e in events] == ["enq", "eot"]


def test_astm_parse_results():
    out = astm.parse(ASTM_MSG)
    assert out.ok
    codes = [(r.sample_id, r.analyte_code, r.value_text, r.unit) for r in out.results]
    assert codes == [("QC-L1", "GLU", "102.5", "mg/dL"), ("QC-L1", "CREA", "1.05", "mg/dL")]   # status X skipped
    assert out.results[0].measured_at.strftime("%H%M%S") == "095800"


def test_astm_parse_garbage_does_not_raise():
    assert not astm.parse("").ok
    out = astm.parse("R|1\rZ|x|y\rO\r")
    assert out.results == []


HL7_MSG = "\r".join([
    "MSH|^~\\&|CHEM1|LAB|QCINT|LAB|20261029100000||ORU^R01|MSG0001|P|2.5",
    "PID|1",
    "OBR|1||QC-L2|CHEM^Chemistry|||20261029095500",
    "OBX|1|NM|GLU^Glucose^L||240.1|mg/dL|||||F|||20261029095800",
    "OBX|2|SN|NA^Sodium^L||^141|mmol/L|||||F",
    "OBX|3|SN|K^Potassium^L||>^10|mmol/L|||||F",
    "OBX|4|NM|CA^Calcium^L||1\\S\\2|mg/dL|||||X",
]) + "\r"


def test_hl7_parse_results():
    out = hl7.parse(HL7_MSG)
    assert out.ok
    got = [(r.sample_id, r.analyte_code, r.value_text) for r in out.results]
    assert got == [("QC-L2", "GLU", "240.1"), ("QC-L2", "NA", "141"), ("QC-L2", "K", ">10")]
    assert out.results[0].analyte_name == "Glucose"
    assert out.results[1].measured_at.strftime("%H%M") == "0955"       # falls back to OBR-7


def test_hl7_rejects_non_oru_and_junk():
    adt = HL7_MSG.replace("ORU^R01", "ADT^A01")
    assert not hl7.parse(adt).ok
    assert not hl7.parse("garbage").ok


def test_hl7_ack_and_mllp_framing():
    ack = hl7.build_ack(HL7_MSG, "AA")
    assert "MSA|AA|MSG0001" in ack and ack.startswith("MSH|")
    framer = hl7.MllpFramer()
    wire = hl7.wrap(HL7_MSG) + hl7.wrap(HL7_MSG)
    msgs = []
    for i in range(0, len(wire), 13):
        msgs += framer.feed(wire[i:i + 13])
    assert msgs == [HL7_MSG, HL7_MSG]
