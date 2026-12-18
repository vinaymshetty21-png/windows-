# -*- mode: python ; coding: utf-8 -*-
# Build:  pyinstaller QCInterface.spec --noconfirm --clean     (run on Windows)
import os
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

hidden = (collect_submodules("uvicorn") + collect_submodules("starlette")
          + collect_submodules("qcint") + ["h11", "tkinter"])
datas = [("qcint/static", "qcint/static")] + collect_data_files("tzdata")

a = Analysis(["desktop.py"], pathex=["."], datas=datas, hiddenimports=hidden,
             excludes=["pytest", "vermin"], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="QCInterface",
          console=False,                       # windowed app; logs go to ProgramData\QC Interface\logs
          icon="installer/qcinterface.ico" if os.path.exists("installer/qcinterface.ico") else None)
coll = COLLECT(exe, a.binaries, a.datas, name="QCInterface")
