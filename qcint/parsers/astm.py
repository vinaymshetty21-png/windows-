"""ASTM E1381 (low-level framing) and E1394 (record content) support.

`AstmFramer` is a pure state machine: feed it bytes, get events back. The TCP
listener decides what to send in reply (ACK/NAK), so the framer is easy to test.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..timeutil import parse_hl7_ts
from .common import ParseOutcome, ParsedResult

ENQ, ACK, NAK, EOT = 0x05, 0x06, 0x15, 0x04
STX, ETX, ETB, CR, LF = 0x02, 0x03, 0x17, 0x0D, 0x0A

MAX_BUFFER = 1_000_000


def checksum(data: bytes) -> str:
    """Two uppercase hex digits: sum of bytes mod 256."""
    return f"{sum(data) % 256:02X}"


def build_frames(record_text: str, max_len: int = 240) -> list[bytes]:
    """Split one message (records joined by CR) into E1381 frames, FN cycling 1..7,0."""
    data = record_text.encode("utf-8")
    chunks = [data[i:i + max_len] for i in range(0, len(data), max_len)] or [b""]
    frames = []
    for i, chunk in enumerate(chunks):
        fn = str((i + 1) % 8).encode()
        last = i == len(chunks) - 1
        body = fn + chunk + (bytes([ETX]) if last else bytes([ETB]))
        frames.append(bytes([STX]) + body + checksum(body).encode() + b"\r\n")
    return frames


@dataclass
class Event:
    kind: str                 # 'enq' | 'eot' | 'frame'
    text: str = ""            # frame text (without frame number)
    frame_no: int = -1
    final: bool = True        # ETX (True) vs ETB (False)
    checksum_ok: bool = True


class AstmFramer:
    def __init__(self) -> None:
        self._buf = bytearray()
        self.seen = False          # True once any ENQ / frame / EOT has been recognised

    def feed(self, data: bytes) -> list[Event]:
        self._buf += data
        if len(self._buf) > MAX_BUFFER:
            self._buf.clear()
            raise ValueError("ASTM buffer overflow")
        events: list[Event] = []
        while self._buf:
            b = self._buf[0]
            if b == ENQ:
                del self._buf[0]
                events.append(Event("enq"))
            elif b == EOT:
                del self._buf[0]
                events.append(Event("eot"))
            elif b == STX:
                ev = self._take_frame()
                if ev is None:
                    break          # need more bytes
                events.append(ev)
            else:
                del self._buf[0]   # stray byte (CR/LF between frames, noise)
        if events:
            self.seen = True
        return events

    def _take_frame(self) -> Event | None:
        buf = self._buf
        end = -1
        for i in range(1, len(buf)):
            if buf[i] in (ETX, ETB):
                end = i
                break
            if buf[i] == STX:      # a new STX before any terminator: drop the broken frame
                del buf[:i]
                return Event("frame", checksum_ok=False)
        if end < 0 or len(buf) < end + 3:
            return None
        body = bytes(buf[1:end + 1])                 # FN + text + ETX/ETB
        given = bytes(buf[end + 1:end + 3]).decode("ascii", "replace").upper()
        consumed = end + 3
        if len(buf) > consumed and buf[consumed] == CR:
            consumed += 1
            if len(buf) > consumed and buf[consumed] == LF:
                consumed += 1
        del buf[:consumed]
        ok = given == checksum(body)
        fn_char = chr(body[0]) if body else ""
        frame_no = int(fn_char) if fn_char.isdigit() else -1
        text = body[1:-1].decode("utf-8", "replace")
        return Event("frame", text=text, frame_no=frame_no, final=body[-1] == ETX, checksum_ok=ok and frame_no >= 0)


# ---------------------------------------------------------------------------
# Record parsing
# ---------------------------------------------------------------------------

def _split_records(message: str) -> list[str]:
    return [r for r in message.replace("\n", "\r").split("\r") if r.strip()]


def _comp(value: str, comp_delim: str, idx: int) -> str:
    parts = value.split(comp_delim)
    return parts[idx].strip() if idx < len(parts) else ""


def _test_code(test_id: str, comp: str) -> tuple[str, str]:
    """Universal test ID looks like ^^^GLU or ^^^GLU^1 or just GLU."""
    parts = [p.strip() for p in test_id.split(comp)]
    if len(parts) >= 4 and parts[3]:
        return parts[3], parts[1] if len(parts) > 1 else ""
    for p in parts:
        if p:
            return p, ""
    return "", ""


def parse(message: str) -> ParseOutcome:
    out = ParseOutcome(message_type="ASTM")
    records = _split_records(message)
    if not records:
        out.ok = False
        out.errors.append("empty ASTM message")
        return out

    field_d, repeat_d, comp_d = "|", "\\", "^"
    sample_id = ""
    order_time = None

    for rec in records:
        rtype = rec[0].upper()
        if rtype == "H" and len(rec) >= 4:
            field_d, repeat_d, comp_d = rec[1], rec[2], rec[3]
            continue
        f = rec.split(field_d)
        if rtype == "O":
            sample_id = _comp(f[2], comp_d, 0) if len(f) > 2 else ""
            if not sample_id and len(f) > 3:
                sample_id = _comp(f[3], comp_d, 0)
            order_time = parse_hl7_ts(f[7].strip()) if len(f) > 7 else None
        elif rtype == "R":
            if len(f) < 4:
                out.errors.append(f"short R record: {rec[:40]!r}")
                continue
            status = f[8].strip().upper() if len(f) > 8 else ""
            if status == "X":          # instrument could not produce a result
                continue
            code, name = _test_code(f[2], comp_d)
            if not code:
                out.errors.append("R record without test id")
                continue
            ts = None
            for idx in (12, 11):
                if len(f) > idx and f[idx].strip():
                    ts = parse_hl7_ts(f[idx].strip())
                    if ts:
                        break
            out.results.append(
                ParsedResult(
                    sample_id=sample_id,
                    analyte_code=code,
                    analyte_name=name,
                    value_text=_comp(f[3], comp_d, 0),
                    unit=f[4].strip() if len(f) > 4 else "",
                    flags=f[6].strip() if len(f) > 6 else "",
                    measured_at=ts or order_time,
                )
            )
    return out
