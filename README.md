# QC Interface

Receives quality-control results from laboratory instruments over **ASTM E1381/E1394** or **HL7 v2 (MLLP)**, evaluates them with **Westgard multirules**, raises alerts, and gives your team a web dashboard with Levey-Jennings charts, review/exclusion workflow, reports and a tamper-evident audit log.

```
 Instruments ──ASTM / HL7 over TCP──▶ listeners ─▶ parse ─▶ match control lot ─▶ Westgard rules ─▶ SQLite
                                                                                       │
                                            web dashboard + REST API  ◀────────────────┘
```

## Quick start

**Not technical?** Use the one-click launcher and the step-by-step [USER-GUIDE.md](USER-GUIDE.md) instead of the commands below.

```bash
pip install -r requirements.txt            # starlette, uvicorn
python -m qcint init                       # creates data/qcint.db and an admin (password printed once)
python -m qcint serve                      # UI on http://127.0.0.1:8080
```

Try it without hardware (demo data + simulated analyzers):

```bash
QCINT_DB=data/demo.db python -m qcint init --admin-password 'choose-a-password'
QCINT_DB=data/demo.db python -m qcint seed-demo        # 30 days of history with injected QC failures
QCINT_DB=data/demo.db python -m qcint serve &
python simulator/instrument_sim.py --protocol astm --port 15001 --sample-id QC-L1 \
    --analyte GLU:95:2.5:mg/dL --count 5 --scenario outlier
python simulator/instrument_sim.py --protocol hl7 --port 15002 --sample-id QC-L2 \
    --analyte K:6.5:0.2:mmol/L --count 6 --scenario shift
```

`seed-demo` creates users `tech`, `super`, `viewer` with a **known demo password** — never use it on a real system.

Forgot the administrator password (run on the server): `python launcher.py --reset-password`, or `python -m qcint reset-password --user <name>`. Both also clear a lock-out.

Run the tests: `pip install -r requirements-dev.txt && pytest`

## Connecting a real instrument

1. **Setup → Instruments** (administrator): add the instrument with a unique TCP port, its protocol, its time zone, and ideally its IP address under *Allowed host*. A listener starts immediately, no restart needed.
2. Configure the instrument (or its middleware) to send results to `<this server>:<port>`. This software is the **server**; the instrument connects to it.
3. **Setup → Analytes**: codes must match what the instrument sends (ASTM `R` test ID 4th component, e.g. `^^^GLU`; HL7 `OBX-3.1`). Unknown codes are auto-created so nothing is dropped.
4. **Setup → Control lots**: for each control material/level, set the **Sample ID** the instrument sends when that control runs (ASTM `O-3`, HL7 `OBR-3`, falling back to `OBR-2`, `SPM-2`, `ORC-3/2`). Results whose sample ID matches no control lot are treated as patient samples and are **not stored**; the raw message is kept.
5. **Setup → Targets**: set mean and SD per instrument + analyte + control lot (from the manufacturer's insert or your own establishment study). Until a target exists, results are stored as *No target* and not evaluated.

## Westgard rules

| Rule | Meaning | Default |
|---|---|---|
| 1-2s | one control beyond ±2 SD | warning |
| 1-3s | one control beyond ±3 SD | reject |
| 2-2s | two consecutive beyond the same 2 SD limit, same level or across levels in a run | reject |
| R-4s | two controls in a run more than 4 SD apart (one > +2, one < -2) | reject |
| 4-1s | four consecutive beyond the same 1 SD limit | reject |
| 10-x | ten consecutive on the same side of the mean | reject |

Each rule can be set to reject, warning, or off (Setup → Westgard rules). A *run* is results for the same instrument and analyte within `QCINT_RUN_WINDOW_MIN` minutes (default 60). Rejections create an alert that must be acknowledged with a **corrective-action note**. Expired control lots add a `LOT_EXPIRED` warning.

## Roles

| Role | Can do |
|---|---|
| viewer | see everything, export reports |
| technologist | + review notes, acknowledge alerts, manual result entry |
| supervisor | + exclude/restore results, edit analytes, lots, targets and rules |
| administrator | + instruments, users, audit log, raw instrument messages |

## Configuration (environment variables)

| Variable | Default | |
|---|---|---|
| `QCINT_DB` | `data/qcint.db` | SQLite file |
| `QCINT_WEB_HOST` / `QCINT_WEB_PORT` | `127.0.0.1` / `8080` | web UI and API |
| `QCINT_LISTEN_HOST` | `0.0.0.0` | bind address for instrument ports |
| `QCINT_SECURE_COOKIES` | `false` | set `true` when served over HTTPS |
| `QCINT_SESSION_HOURS` | `12` | |
| `QCINT_RUN_WINDOW_MIN` | `60` | window for cross-level rules |

## Security notes

- Passwords: scrypt, minimum 10 characters, lock-out after 5 failures. Sessions are HttpOnly, SameSite=Strict cookies; state-changing calls need an `X-Requested-With` header. A strict Content-Security-Policy is set and the UI never uses `innerHTML`. CSV export neutralises spreadsheet formulas.
- Every configuration change, review, exclusion, acknowledgement, manual entry and login is written to a hash-chained audit log (verify under Administration → Audit log).
- **Neither the web UI nor the instrument ports use TLS.** ASTM/MLLP are plaintext protocols. Put the web UI behind an HTTPS reverse proxy (then set `QCINT_SECURE_COOKIES=true`) and keep instrument ports on an isolated lab network or VPN; use *Allowed host* to pin each port to its instrument.

## Limitations to know about

- **Not validated for regulated use.** If this will support patient-result release under CLIA, ISO 15189, CAP or similar, it needs your own validation, SOPs and review of the rule configuration. Treat it as a monitoring aid until then.
- Instruments must connect over **TCP**. For RS-232 devices use a serial-to-Ethernet adapter.
- Editing a target does not re-evaluate history; past results keep the z-score they were judged with. For a new control lot, deactivate the old lot and add the new one (it may reuse the same Sample ID) with its own targets. Excluding a result affects only results received afterwards.
- Single process with SQLite: suited to a lab's instrument volume, not to horizontal scaling. Back up `data/` regularly (WAL mode: copy the `.db`, `-wal` and `-shm` files together, or use `sqlite3 .backup`).
- Time handling: instrument timestamps are interpreted in the instrument's configured time zone and stored in UTC; timestamps more than a day in the future are replaced with the receive time.

## Layout

```
qcint/parsers/astm.py, hl7.py   framing (ENQ/ACK/NAK, MLLP) and record parsing
qcint/westgard.py               pure rule engine
qcint/service.py                ingestion pipeline, statistics
qcint/listeners.py              per-instrument TCP servers
qcint/app.py                    REST API, static dashboard, security headers
qcint/static/                   dashboard (vanilla JS, no build step)
simulator/instrument_sim.py     fake analyzer for testing
tests/                          unit, pipeline and live TCP/HTTP tests
```
