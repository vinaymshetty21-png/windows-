"""HL7 v2.x over MLLP: ORU^R01 parsing and ACK generation."""
from __future__ import annotations

import zlib

from ..timeutil import now_utc, parse_hl7_ts
from .common import ParseOutcome, ParsedResult

VT, FS, CR = 0x0B, 0x1C, 0x0D
MAX_BUFFER = 2_000_000


class MllpFramer:
    """Extract MLLP-wrapped messages: <VT> message <FS><CR>."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self.seen = False          # True once a <VT> start block has been seen

    def feed(self, data: bytes) -> list[str]:
        self._buf += data
        if len(self._buf) > MAX_BUFFER:
            self._buf.clear()
            raise ValueError("MLLP buffer overflow")
        messages = []
        while True:
            start = self._buf.find(bytes([VT]))
            if start < 0:
                self._buf.clear()
                break
            self.seen = True
            end = self._buf.find(bytes([FS]), start)
            if end < 0:
                if start > 0:
                    del self._buf[:start]
                break
            payload = bytes(self._buf[start + 1:end])
            # The standard terminator is <FS><CR>, but some senders omit the <CR>.
            # A stray <CR> left over is discarded with the next scan for <VT>.
            del self._buf[:end + (2 if self._buf[end + 1:end + 2] == bytes([CR]) else 1)]
            messages.append(payload.decode("utf-8", "replace"))
        return messages


def wrap(message: str) -> bytes:
    return bytes([VT]) + message.encode("utf-8") + bytes([FS, CR])


def _unescape(text: str, esc: str, delims: tuple[str, str, str, str]) -> str:
    field, comp, rep, sub = delims
    mapping = {"F": field, "S": comp, "R": rep, "T": sub, "E": esc}
    out, i = [], 0
    while i < len(text):
        if text[i] == esc:
            j = text.find(esc, i + 1)
            if j > i:
                code = text[i + 1:j]
                if code in mapping:
                    out.append(mapping[code])
                    i = j + 1
                    continue
        out.append(text[i])
        i += 1
    return "".join(out)


class _Msg:
    def __init__(self, text: str):
        segs = [s for s in text.replace("\n", "\r").split("\r") if s.strip()]
        if not segs or not segs[0].startswith("MSH") or len(segs[0]) < 8:
            raise ValueError("message does not start with MSH")
        self.field = segs[0][3]
        enc = segs[0][4:8] if len(segs[0]) >= 8 else "^~\\&"
        self.comp, self.rep, self.esc, self.sub = (enc + "^~\\&")[:4]
        self.delims = (self.field, self.comp, self.rep, self.sub)
        self.segments = [s.split(self.field) for s in segs]

    def get(self, seg: list[str], n: int) -> str:
        """HL7 field number n of a segment (MSH counts the separator as field 1)."""
        idx = n - 1 if seg[0] == "MSH" else n
        return seg[idx] if 0 <= idx < len(seg) else ""

    def text(self, value: str, comp: int = 0, sub: int | None = None) -> str:
        parts = value.split(self.comp)
        piece = parts[comp] if comp < len(parts) else ""
        if sub is not None:
            subs = piece.split(self.sub)
            piece = subs[sub] if sub < len(subs) else ""
        return _unescape(piece, self.esc, self.delims).strip()


def message_control_id(message: str) -> tuple[str, str, str]:
    """(control id, sending app, sending facility) for building an ACK; tolerant of junk."""
    try:
        m = _Msg(message)
        msh = m.segments[0]
        return m.get(msh, 10), m.get(msh, 3), m.get(msh, 4)
    except ValueError:
        return "", "", ""


def build_ack(message: str, code: str = "AA", text: str = "") -> str:
    ctrl, app, fac = message_control_id(message)
    ts = now_utc().strftime("%Y%m%d%H%M%S")
    safe_text = text.replace("|", " ").replace("\r", " ")[:80]
    msh = f"MSH|^~\\&|QCINT|LAB|{app}|{fac}|{ts}||ACK^R01|{ts}{zlib.crc32(ctrl.encode()) % 10000:04d}|P|2.5"
    msa = f"MSA|{code}|{ctrl}" + (f"|{safe_text}" if safe_text else "")
    return msh + "\r" + msa + "\r"


def parse(message: str) -> ParseOutcome:
    out = ParseOutcome(message_type="HL7")
    try:
        m = _Msg(message)
    except ValueError as exc:
        out.ok = False
        out.errors.append(str(exc))
        return out

    msh = m.segments[0]
    out.message_type = m.text(m.get(msh, 9), 0) + "^" + m.text(m.get(msh, 9), 1)
    if m.text(m.get(msh, 9), 0) != "ORU":
        out.ok = False
        out.errors.append(f"unsupported message type {out.message_type!r}")
        return out

    sample_id = ""
    obr_time = None
    orc_ids: list[str] = []
    spm_id = ""

    for seg in m.segments[1:]:
        name = seg[0]
        if name == "ORC":
            orc_ids = [m.text(m.get(seg, 3), 0), m.text(m.get(seg, 2), 0)]
        elif name == "SPM":
            spm_id = m.text(m.get(seg, 2), 0, 0)
        elif name == "OBR":
            candidates = [m.text(m.get(seg, 3), 0), m.text(m.get(seg, 2), 0), spm_id] + orc_ids
            sample_id = next((c for c in candidates if c), "")
            obr_time = parse_hl7_ts(m.text(m.get(seg, 7)))
        elif name == "OBX":
            status = m.text(m.get(seg, 11)).upper()
            if status == "X":
                continue
            vtype = m.text(m.get(seg, 2)).upper()
            code = m.text(m.get(seg, 3), 0)
            if not code:
                out.errors.append("OBX without identifier")
                continue
            raw_val = m.get(seg, 5)
            if vtype == "SN":        # comparator^number — only exact numbers are usable
                comparator = m.text(raw_val, 0)
                value = m.text(raw_val, 1) if comparator in ("", "=") else comparator + m.text(raw_val, 1)
            else:
                value = m.text(raw_val, 0)
            ts = parse_hl7_ts(m.text(m.get(seg, 14))) or obr_time
            out.results.append(
                ParsedResult(
                    sample_id=sample_id,
                    analyte_code=code,
                    analyte_name=m.text(m.get(seg, 3), 1),
                    value_text=value,
                    unit=m.text(m.get(seg, 6), 0),
                    flags=m.text(m.get(seg, 8)),
                    measured_at=ts,
                )
            )
    return out
