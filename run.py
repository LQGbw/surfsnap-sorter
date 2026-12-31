"""主启动入口：自动分配本地端口、兼容 PyInstaller 无黑框 EXE 模式，并优先以独立桌面应用窗口打开工作台。"""

from __future__ import annotations

import io
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser

# 兼容 PyInstaller 打包后无控制台模式 (sys.stdout / sys.stderr 为 None)
if sys.stdout is None:
    sys.stdout = io.StringIO()
if sys.stderr is None:
    sys.stderr = io.StringIO()

# 子进程主线程原生目录选择器入口（避免在 FastAPI 工作线程中调用 tkinter 触发 Windows Tcl_AsyncDelete 崩溃）
if len(sys.argv) >= 2 and sys.argv[1] == "--pick-folder":
    import tkinter as tk
    from tkinter import filedialog

    _title = sys.argv[2] if len(sys.argv) >= 3 else "选择文件夹"
    _init = sys.argv[3] if len(sys.argv) >= 4 else ""
    _root = tk.Tk()
    _root.withdraw()
    _root.attributes("-topmost", True)
    _chosen = filedialog.askdirectory(title=_title, initialdir=_init or None)
    _root.destroy()
    if hasattr(sys.stdout, "buffer") and sys.stdout.buffer is not None:
        sys.stdout.buffer.write((_chosen or "").encode("utf-8"))
        sys.stdout.buffer.flush()
    else:
        print(_chosen or "", end="", flush=True)
    raise SystemExit(0)

import uvicorn

from app.ai_engine import check_models_ready
from app.database import init_db
from app.paths import ensure_runtime_dirs
from app.server import app


def find_free_port(preferred: int = 18765) -> int:
    for port in range(preferred, preferred + 30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return preferred


def launch_desktop_ui(url: str) -> None:
    """优先使用无地址栏原生桌面窗口模式打开工作台（Windows 用 Edge --app，macOS 用 Chrome/Edge --app），回退默认浏览器。"""
    time.sleep(0.9)
    if os.name == "nt":
        edge_candidates = [
            shutil.which("msedge"),
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ]
        for exe in edge_candidates:
            if exe and os.path.exists(exe):
                try:
                    subprocess.Popen(
                        [exe, f"--app={url}", "--window-size=1440,900"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    return
                except Exception:
                    pass
    elif sys.platform == "darwin":
        mac_browsers = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        ]
        for exe in mac_browsers:
            if os.path.exists(exe):
                try:
                    subprocess.Popen(
                        [exe, f"--app={url}", "--window-size=1440,900"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    return
                except Exception:
                    pass
    webbrowser.open(url)


def main() -> None:
    ensure_runtime_dirs()
    init_db()

    port = find_free_port(18765)
    url = f"http://127.0.0.1:{port}"
    model_status = check_models_ready()

    print("=" * 60)
    print("  🏄 冲浪课程智能人像分片助手 (本地离线 · 无显卡极速版)")
    print(f"  本地工作台地址: {url}")
    print(f"  离线模型状态: {'已就绪 (100%离线可用)' if model_status['ready'] else '首次使用将自动下载'}")
    print("  提示: 请保持本服务运行，关闭窗口即可退出程序。")
    print("=" * 60, flush=True)

    if os.environ.get("SURF_NO_BROWSER") != "1" and "--no-browser" not in sys.argv:
        threading.Thread(target=launch_desktop_ui, args=(url,), daemon=True).start()

    config = uvicorn.Config(
        app=app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        log_config=None,
    )
    server = uvicorn.Server(config)
    server.run()


if __name__ == "__main__":
    main()
