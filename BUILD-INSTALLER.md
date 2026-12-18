# Building the Windows installer (QC-Interface-Setup-1.0.0.exe)

The installer must be built **on Windows** (it cannot be cross-built from Mac/Linux). Two ways:

## A. No setup on your side: GitHub builds it
1. Put this folder in a GitHub repository (private is fine) as the repository root.
2. **Actions** tab -> **Build Windows installer** -> **Run workflow**.
3. When it finishes, download **QC-Interface-Setup** from the run's *Artifacts*. Inside is the setup `.exe`.
   (Pushing a tag such as `v1.0.0` also triggers a build. Tests run first; a failing test stops the build.)

## B. On a Windows PC
1. Install **Python 3.9+** (tick *Add to PATH*) and **Inno Setup 6** (https://jrsoftware.org/isdl.php).
2. Double-click **`build-installer.bat`**. Result: `dist\QC-Interface-Setup-1.0.0.exe`.

## What the installer does for the lab
- Installs to `C:\Program Files\QC Interface`; **no Python or internet needed** on the lab PC.
- Start-menu shortcuts: *QC Interface*, *Demo*, *Reset administrator password*, *Open data folder* (+ optional desktop icon).
- Optional Windows Firewall rule so analyzers on the private/domain network can connect.
- Data (database, logs, `FIRST_LOGIN.txt`) lives in `C:\ProgramData\QC Interface` and is **kept** on update and uninstall.
- Update: run a newer setup over the old one. Back up `C:\ProgramData\QC Interface` regularly.

## Good to know
- The setup is **unsigned**, so Windows SmartScreen shows "unknown publisher": click *More info -> Run anyway*. A code-signing certificate removes this (sign the `.exe` with `signtool` after building).
- Keep the QC Interface window open (minimise it): closing it stops reception of instrument results.
- To change the version number, edit `AppVersion` in `installer/QCInterface.iss` and `__version__` in `qcint/__init__.py`.
- Dev/testing without installing: `python desktop.py --console` (set `QCINT_HOME` to use a scratch folder).
