# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller 打包配置：将前端静态页面与本地离线 ONNX 模型一并打入便携式桌面程序目录，
其他摄影师解压后双击 .exe 即可直接运行（无需安装 Python、无需显卡、无需联网）。
"""

import os
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

block_cipher = None

datas = [
    ("static", "static"),
]
if os.path.exists("models"):
    datas.append(("models", "models"))

binaries = []
binaries += collect_dynamic_libs("onnxruntime")
for _pkg in ("rawpy", "pillow_heif"):
    try:
        binaries += collect_dynamic_libs(_pkg)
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
    name="冲浪课程智能分片助手",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="冲浪课程智能分片助手",
)
