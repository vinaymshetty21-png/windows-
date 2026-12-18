from __future__ import annotations

from .common import ParseOutcome, ParsedResult


def parse_message(protocol: str, payload: str) -> ParseOutcome:
    if protocol == "ASTM":
        from . import astm
        return astm.parse(payload)
    if protocol == "HL7":
        from . import hl7
        return hl7.parse(payload)
    raise ValueError(f"unknown protocol {protocol!r}")


__all__ = ["ParseOutcome", "ParsedResult", "parse_message"]
