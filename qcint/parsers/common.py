from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class ParsedResult:
    sample_id: str
    analyte_code: str
    value_text: str
    unit: str = ""
    flags: str = ""
    measured_at: datetime | None = None   # naive = instrument local time
    analyte_name: str = ""


@dataclass
class ParseOutcome:
    results: list[ParsedResult] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    ok: bool = True
    message_type: str = ""
