"""统一路径管理：兼容源码运行与 PyInstaller .exe 独立打包模式。"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def is_frozen() -> bool:
    """判断当前是否运行在 PyInstaller 打包后的 .exe 环境。"""
    return bool(getattr(sys, "frozen", False))


def get_bundle_dir() -> Path:
    """获取内置静态资源目录（static 等打包进 exe 的只读资源）。"""
    if is_frozen() and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS")).resolve()
    return Path(__file__).resolve().parent.parent


def get_app_root() -> Path:
    """获取程序可写根目录（源码目录或 .exe 所在文件夹，方便便携式分发）。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


APP_ROOT = get_app_root()
BUNDLE_DIR = get_bundle_dir()

STATIC_DIR = BUNDLE_DIR / "static"

# 模型优先查找 .exe 同级 models/，若打包内置了 models/ 也可回退读取
MODELS_DIR = APP_ROOT / "models"
BUNDLED_MODELS_DIR = BUNDLE_DIR / "models"

DATA_DIR = APP_ROOT / "data"
THUMBS_DIR = DATA_DIR / "thumbs"
AVATARS_DIR = DATA_DIR / "avatars"
DB_PATH = DATA_DIR / "surf_sorter.db"
DEFAULT_EXPORT_DIR = APP_ROOT / "exports"


def ensure_runtime_dirs() -> None:
    """确保运行时所需的本地缓存与模型目录存在。"""
    for folder in (MODELS_DIR, DATA_DIR, THUMBS_DIR, AVATARS_DIR, DEFAULT_EXPORT_DIR):
        os.makedirs(folder, exist_ok=True)


def resolve_model_path(filename: str) -> Path:
    """优先使用同级可写 models 目录中的模型，其次查找打包内置目录。"""
    external = MODELS_DIR / filename
    if external.exists() and external.stat().st_size > 1024:
        return external
    bundled = BUNDLED_MODELS_DIR / filename
    if bundled.exists() and bundled.stat().st_size > 1024:
        return bundled
    return external
