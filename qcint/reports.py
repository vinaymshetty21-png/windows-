"""CSV export and printable HTML summary report."""
from __future__ import annotations

import csv
import html
import io
from datetime import timedelta

from .db import Database
from .service import QCService
from .timeutil import now_iso, now_utc, to_iso

RESULT_SELECT = (
    "SELECT r.id, r.measured_at, r.received_at, r.value, r.unit, r.z_score, r.status, r.rules, r.excluded,"
    " r.excluded_reason, r.review_note, r.reviewed_by, r.source, r.sample_id, r.instrument_flags,"
    " i.id AS instrument_id, i.name AS instrument, a.id AS analyte_id, a.code AS analyte,"
    " l.id AS lot_id, l.level, l.lot_number"
    " FROM qc_results r JOIN instruments i ON i.id = r.instrument_id"
    " JOIN analytes a ON a.id = r.analyte_id JOIN control_lots l ON l.id = r.lot_id"
)


def _safe_cell(value: object) -> object:
    """Neutralise spreadsheet formula injection (cells starting with = + - @ tab CR)."""
    if isinstance(value, str) and value and value[0] in "=+-@\t\r":
        return "'" + value
    return value


def results_csv(rows: list[dict]) -> str:
    cols = ["measured_at", "instrument", "analyte", "level", "lot_number", "sample_id", "value", "unit", "z_score",
            "status", "rules", "excluded", "excluded_reason", "review_note", "reviewed_by", "source"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in rows:
        w.writerow([_safe_cell(round(r[c], 4) if c == "z_score" and r[c] is not None else r[c]) for c in cols])
    return buf.getvalue()


def _fmt(v: object, digits: int = 2, suffix: str = "") -> str:
    return "" if v is None else f"{v:.{digits}f}{suffix}"


def summary_html(db: Database, svc: QCService, days: int, generated_by: str) -> str:
    e = html.escape
    stats = svc.target_stats(days=days)
    since = to_iso(now_utc() - timedelta(days=days))
    rejected = db.query(RESULT_SELECT + " WHERE r.status = 'rejected' AND r.measured_at >= ? ORDER BY r.measured_at DESC LIMIT 200", (since,))
    alerts = {a["result_id"]: a for a in db.query("SELECT * FROM alerts")}

    rows = []
    for t in stats:
        d = t["decimals"]
        rows.append(
            "<tr><td>{inst}</td><td>{an}</td><td>L{lvl} ({lot})</td><td class=num>{n}</td><td class=num>{tm}</td>"
            "<td class=num>{tsd}</td><td class=num>{om}</td><td class=num>{osd}</td><td class=num>{cv}</td>"
            "<td class=num>{bias}</td><td class=num>{warn}</td><td class=num>{rej}</td></tr>".format(
                inst=e(t["instrument"]), an=e(t["analyte"]), lvl=t["level"], lot=e(t["lot_number"]), n=t["n"],
                tm=_fmt(t["mean"], d), tsd=_fmt(t["sd"], d), om=_fmt(t["observed_mean"], d), osd=_fmt(t["observed_sd"], d),
                cv=_fmt(t["cv_pct"], 1, "%"), bias=_fmt(t["bias_pct"], 1, "%"), warn=t["warnings"], rej=t["rejected"])
        )
    rej_rows = []
    for r in rejected:
        a = alerts.get(r["id"])
        action = ""
        if a and a["acknowledged_at"]:
            action = f"{e(a['acknowledged_by'] or '')}: {e(a['ack_note'])}"
        elif a:
            action = "<em>not acknowledged</em>"
        rej_rows.append(
            f"<tr><td>{e(r['measured_at'])}</td><td>{e(r['instrument'])}</td><td>{e(r['analyte'])} L{r['level']}</td>"
            f"<td class=num>{r['value']:.10g}</td><td class=num>{_fmt(r['z_score'])}</td><td>{e(r['rules'])}</td><td>{action}</td></tr>"
        )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>QC summary report</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/style.css"></head>
<body class="report">
<h1>QC summary report</h1>
<p class="muted">Last {int(days)} days · generated {e(now_iso())} by {e(generated_by)}</p>
<h2>Control performance</h2>
<table><thead><tr><th>Instrument</th><th>Analyte</th><th>Level</th><th>N</th><th>Target mean</th><th>Target SD</th>
<th>Obs. mean</th><th>Obs. SD</th><th>CV</th><th>Bias</th><th>Warn</th><th>Reject</th></tr></thead>
<tbody>{''.join(rows) or '<tr><td colspan=12>No active control targets.</td></tr>'}</tbody></table>
<h2>Rejected results</h2>
<table><thead><tr><th>Measured (UTC)</th><th>Instrument</th><th>Control</th><th>Value</th><th>z</th><th>Rules</th><th>Corrective action</th></tr></thead>
<tbody>{''.join(rej_rows) or '<tr><td colspan=7>None in this period.</td></tr>'}</tbody></table>
<div class="signoff"><p>Reviewed by: ______________________ Date: ____________</p></div>
<p class="noprint"><button id="print-btn">Print / save as PDF</button></p>
<script src="/static/report.js"></script>
</body></html>"""
