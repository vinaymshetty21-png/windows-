# QC Interface – User Guide

QC Interface collects quality-control (QC) results from your lab analyzers, checks each one against **Westgard rules**, and shows the status on a web dashboard. When a control goes out of range it raises an alert that someone must sign off with a corrective-action note.

> **Important:** this software is a monitoring aid. It has **not** been validated for regulated use (CLIA, ISO 15189, CAP…). Validate it and write your own SOPs before relying on it to release patient results.

---

## 1. Install and start (5 minutes)

**You need:** a Windows, Mac or Linux computer that stays on while the lab is running, **Python 3.9 or newer** ([python.org/downloads](https://www.python.org/downloads/) – on Windows tick *"Add python.exe to PATH"*), and internet for the first start only.

1. **Extract the zip first.** Right-click → *Extract All*. Do not run anything from inside the zip.
2. Double-click the launcher:
   - **Windows:** `Start QC Interface.bat`
   - **Mac:** `Start QC Interface.command` (first time: right-click → *Open* → *Open*)
   - **Linux:** `./"Start QC Interface.command"`
3. The first start takes a minute or two. It builds a private Python environment, installs what it needs, creates the database and an **admin** account. Your browser opens at **http://127.0.0.1:8080**.
4. Sign in with username `admin` and the password shown in the window (also saved in `data/FIRST_LOGIN.txt`). Click **Change password** (bottom-left), then **delete `FIRST_LOGIN.txt`**.

**Keep the black window open** – it *is* the program. Closing it (or Ctrl+C) stops it. Later starts take a few seconds.

### Try it with fake data first (recommended)
Double-click **`Start QC Interface (Demo).bat/.command`**. It loads 30 days of made-up results with deliberate QC failures so you can click around safely. Sign in as `admin`, `super`, `tech` or `viewer`, password `demo-password-123`. Demo data lives in its own file; it never touches your real data. **Never use demo mode for real work** – its password is public.

---

## 2. Connect your first real instrument

Do these in order, as an administrator or supervisor, under **Setup**. The instrument is the *client*; this software is the *server* that waits for it.

| Step | Where | What to enter |
|---|---|---|
| 1 | **Instruments** (admin) | A short **Code**, a **Name**, the **Protocol** (ASTM or HL7 – check your analyzer's manual), a free **TCP port** (1024–65535, one per instrument, e.g. 15001), the instrument's **time zone** (e.g. `Asia/Kolkata`), and ideally its IP under **Allowed host** so only that machine can connect. The State should show **listening**. |
| 2 | **Analytes** | One row per test (e.g. `GLU`). The **code must match exactly** what the instrument sends. Unknown codes are auto-created, so nothing is lost. |
| 3 | **Control lots** | One row per control material **and level**. **Sample ID** = the specimen ID the instrument sends when that control is run. Add an expiry date if you want expired-lot warnings. |
| 4 | **Targets** | For each *instrument + analyte + control lot*: the **mean** and **SD** from the manufacturer's insert or your own establishment study. Without a target, results are stored as "No target" and are not evaluated. |
| 5 | **Westgard rules** | Leave the defaults unless your SOP says otherwise (see section 4). |

**Then, at the analyzer (or its middleware):** point its host-query / LIS output to **`<this computer's IP address>`** and the **port** from step 1. On the server computer, allow that port through the firewall (inbound TCP). To find the computer's IP: Windows `ipconfig`, Mac/Linux `ifconfig` or `ip a`.

**Check it works:** run a control on the analyzer. Within seconds it should appear under **Results**. No analyzer handy? See "Testing without hardware" in section 7.

> Results whose sample ID matches **no active control lot** are treated as patient samples and are **not stored** (the raw message is kept for diagnosis). That is normal – patient results arrive on the same port.

---

## 3. Day-to-day use

| Page | What it is for |
|---|---|
| **Overview** | One card per analyte, coloured green / amber / red from the latest results. Shows each instrument's connection state and last message. Refreshes every 30 s. Click a card to open its chart. |
| **Charts** | **Levey-Jennings charts** (value vs. ±1/2/3 SD) per analyte and instrument. Click a point to add a **review note** (technologist+), or **exclude** it (supervisor+). |
| **Results** | Searchable table. Filter by instrument, analyte, status, dates. **Enter result manually** records a value that did not come from the instrument (it is flagged *manual* in the audit log). |
| **Alerts** | Every rejection creates an alert. Click **Acknowledge** and type the **corrective action** taken – this is required. The number in the menu badge is how many are still open. |
| **Reports** | **QC summary report** (printable; use *Print → Save as PDF*): N, mean, SD, CV, bias and rejected runs with their corrective actions, plus a sign-off line. **Export raw results** gives a CSV. |
| **Setup** | Configuration (section 2). |
| **Administration** | Users, the tamper-evident **Audit log**, and **Instrument messages** (raw data received – your best debugging tool). |

### What to do when a control is rejected
1. Open **Alerts** (or the red card on Overview) and look at which rule fired and the z-score.
2. Follow your lab's SOP: check reagents/calibration, repeat the control, etc. Don't release patient results from the affected run until it's resolved.
3. **Acknowledge** the alert and record what you did.
4. If a result is clearly a mistake (wrong vial, short sample), a supervisor can **exclude** it with a reason. Excluded results are kept, but ignored for rules on results received afterwards.

---

## 4. Westgard rules in plain English

| Rule | Fires when… | Default |
|---|---|---|
| 1-2s | one control is beyond ±2 SD | warning |
| 1-3s | one control is beyond ±3 SD | **reject** |
| 2-2s | two in a row beyond the *same* 2 SD side (same level, or across levels in one run) | **reject** |
| R-4s | in one run, one control above +2 SD and another below −2 SD | **reject** |
| 4-1s | four in a row beyond the same 1 SD side | **reject** |
| 10-x | ten in a row on the same side of the mean | **reject** |

A *run* = results for the same instrument and analyte within 60 minutes. Each rule can be set to **reject**, **warning** or **off** under *Setup → Westgard rules*. Changes apply to **new** results only.

---

## 5. People and permissions

Add people under *Administration → Users*. Passwords need at least 10 characters; five wrong attempts lock an account for 5 minutes.

| Role | Can do |
|---|---|
| **viewer** | See everything, export reports |
| **technologist** | + review notes, acknowledge alerts, manual entry |
| **supervisor** | + exclude/restore results; edit analytes, lots, targets, rules |
| **administrator** | + instruments, users, audit log, raw instrument messages |

Use a personal account for everyone – the audit log records who did what.

---

## 6. Routine care

- **Back up the `data` folder** regularly (stop the program first, or copy the `.db`, `.db-wal` and `.db-shm` files together).
- **Changing a target** does not re-judge old results. **New control lot?** Deactivate the old lot, add the new lot (it can reuse the same Sample ID), and enter its own targets.
- **Update to a new version:** stop the program, extract the new zip somewhere, then copy your old `data` folder into it.
- **Others on the network:** by default only the server computer can open the dashboard. To allow others, set `QCINT_WEB_HOST=0.0.0.0` before starting (Windows: `set QCINT_WEB_HOST=0.0.0.0` in a command window, then run the `.bat` from that same window). The dashboard and instrument ports are **not encrypted** – keep them on an isolated lab network/VPN, or put the dashboard behind an HTTPS proxy and also set `QCINT_SECURE_COOKIES=true`.
- **Different web port:** `QCINT_WEB_PORT=8090` (same way).

---

## 7. Troubleshooting

| Problem | Likely cause and fix |
|---|---|
| **"Python 3.9+ is not installed"** | Install Python from python.org (Windows: tick *Add python.exe to PATH*), then start again. |
| **First start fails while installing** | Needs internet (and proxy settings if your network uses one). Fix the connection and start again – it resumes. |
| **"Port 8080 is already used by another program"** | Close that program, or start with `QCINT_WEB_PORT=8090`. |
| **"Already running – opening…"** | It is. Use the open window, or close it first if you wanted Demo vs. real mode. |
| **Forgot the admin password / account locked** | Windows: open a command window in the program folder and run `py launcher.py --reset-password`. Mac/Linux: `python3 launcher.py --reset-password`. It prints a new password and unlocks the account. |
| **State says "port in use"** (Setup → Instruments) | Another program already uses that TCP port. Pick another port, set the same on the analyzer. Toggle *Disable/Enable* to retry. |
| **Nothing arrives from the analyzer** | Check in order: instrument State = *listening*; analyzer is set to the right **IP and port**; firewall allows the port; the **Allowed host** (if set) equals the analyzer's IP; protocol (ASTM/HL7) matches. Then open *Administration → Instrument messages* – it shows what arrived and why it was not stored. |
| Message says **"not valid ASTM/HL7 framing"** | Data reached the port but in the wrong format – the protocol setting is wrong, or the device sends something else (e.g. raw serial text). |
| Message says **"sample ID … matches no active control lot"** | The Sample ID under *Setup → Control lots* differs from what the analyzer sends. Copy it exactly from the raw message. |
| Results show **"No target"** | Add the mean and SD under *Setup → Targets* for that instrument + analyte + lot. |
| Result times look wrong | Fix the instrument's **time zone** in Setup. |
| Instrument is an RS-232 serial device | Connect it through a serial-to-Ethernet adapter; this software accepts TCP only. |

### Testing without hardware
Set up a control lot with Sample ID `QC-L1`, an analyte `GLU`, and a target (e.g. mean 95, SD 2.5) for an ASTM instrument on port 15001. Then, in a command window in the program folder:

- **Windows:** `.venv\Scripts\python simulator\instrument_sim.py --protocol astm --port 15001 --sample-id QC-L1 --analyte GLU:95:2.5:mg/dL --count 5`
- **Mac/Linux:** `.venv/bin/python simulator/instrument_sim.py --protocol astm --port 15001 --sample-id QC-L1 --analyte GLU:95:2.5:mg/dL --count 5`

Add `--scenario outlier` (one run at +4 SD), `shift` or `drift` to provoke alerts. For HL7 use `--protocol hl7` and the HL7 instrument's port.

---

Technical details, REST API and security notes: see **README.md**.
