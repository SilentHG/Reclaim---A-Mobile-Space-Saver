# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller one-folder spec for Reclaim (Section 14).

Place pinned external binaries under ./bin/ before running:
  bin/platform-tools/adb.exe
  bin/ffmpeg/ffmpeg.exe
  bin/ffmpeg/ffprobe.exe
  bin/exiftool/exiftool.exe
Then run:
  python packaging/pin_tools.py
  pyinstaller packaging/reclaim.spec
"""

from pathlib import Path

project_root = Path(SPECPATH).parent
datas = [
    (str(project_root / "reclaim" / "resources"), "reclaim/resources"),
    (str(project_root / "packaging" / "THIRD_PARTY_NOTICES.md"), "packaging"),
]
bin_dir = project_root / "bin"
if bin_dir.is_dir():
    datas.append((str(bin_dir), "bin"))

a = Analysis(
    [str(project_root / "reclaim" / "gui" / "app.py")],
    pathex=[str(project_root)],
    binaries=[],
    datas=datas,
    hiddenimports=["pillow_heif", "pynvml"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "PySide6.QtWebEngine",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebChannel",
        "PySide6.Qt3DCore",
        "PySide6.Qt3DRender",
        "PySide6.Qt3DInput",
        "PySide6.Qt3DLogic",
        "PySide6.Qt3DExtras",
        "PySide6.QtQuick",
        "PySide6.QtQml",
        "PySide6.QtPdf",
        "PySide6.QtPdfWidgets",
        "PySide6.QtMultimedia",
        "PySide6.QtMultimediaWidgets",
        "PySide6.QtCharts",
        "PySide6.QtDataVisualization",
        "tkinter",
        "unittest",
        "pytest",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Reclaim",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Reclaim",
)
