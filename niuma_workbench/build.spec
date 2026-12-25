# -*- mode: python ; coding: utf-8 -*-
import glob
import os

block_cipher = None

# 达梦客户端 DLL（与 db_diff_sync_tool 的打包方式保持一致）
dm_binaries = []
dm_home = os.environ.get("DM_HOME", r"C:\dmdbms")
dm_bin_dir = os.path.join(dm_home, "bin")
if os.path.exists(dm_bin_dir):
    for dll_pattern in [
        "dpi.dll",
        "dmoci.dll",
        "dmos.dll",
        "dmclient.dll",
        "dmmem.dll",
        "dmcalc.dll",
        "libeay32.dll",
        "ssleay32.dll",
    ]:
        for filepath in glob.glob(os.path.join(dm_bin_dir, dll_pattern)):
            dm_binaries.append((filepath, "."))

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=dm_binaries,
    datas=[
        ("niuma/ui/assets", "niuma/ui/assets"),
        (
            "niuma/modules/contract/resources",
            "niuma/modules/contract/resources",
        ),
    ],
    hiddenimports=[
        "pymysql",
        "oracledb",
        "dmPython",
        "cryptography",
        "cryptography.fernet",
        "requests",
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtWidgets",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "pandas", "scipy"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="NiuMaWorkbench",
    icon="niuma/ui/assets/app.ico",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="NiuMaWorkbench",
)
