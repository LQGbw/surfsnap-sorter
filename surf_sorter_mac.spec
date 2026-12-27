# -*- mode: python ; coding: utf-8 -*-
"""
macOS PyInstaller 打包配置：生成独立 .app 应用包（支持 Apple Silicon & Intel Mac）。
"""

import os
from PyInstaller.utils.hooks import collect_dynamic_libs

block_cipher = None

datas = [
    ("static", "static"),
]
if os.path.exists("models"):
    datas.append(("models", "models"))

binaries = []
binaries += collect_dynamic_libs("onnxruntime")
for pkg in ("rawpy", "pillow_heif"):
    try:
        binaries += collect_dynamic_libs(pkg)
    except Exception:
        pass

a = Analysis(
    ["run.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=[
        "uvicorn.logging",
        "uvicorn.loops",
        "uvicorn.loops.auto",
        "uvicorn.protocols",
        "uvicorn.protocols.http",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan",
        "uvicorn.lifespan.on",
        "multipart",
        "rawpy",
        "exifread",
        "pillow_heif",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["matplotlib", "scipy", "torch", "torchvision", "pytest"],
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SurfSnapSorter",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name="SurfSnapSorter",
)

app = BUNDLE(
    coll,
    name="冲浪课程智能分片助手.app",
    icon=None,
    bundle_identifier="com.surfsnap.sorter",
    info_plist={
        "CFBundleShortVersionString": "1.2.0",
        "NSHighResolutionCapable": True,
    },
)
