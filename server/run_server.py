"""拾光集 Lumo 启动脚本。

用法：
    python run_server.py            # 前台运行（带托盘，若可用）
    python run_server.py --no-tray  # 纯控制台
"""
from __future__ import annotations

import argparse
import os
import signal
import sys
import threading


def _fix_noconsole_streams() -> None:
    """PyInstaller --noconsole 双击启动时 stdout/stderr 为 None，
    uvicorn 日志格式化器会调 sys.stdout.isatty() 而崩溃。

    打包运行：输出重定向到 exe 旁的 lumo.log（便于排查）；
    其他情况：丢弃到 devnull。
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        if getattr(sys, "frozen", False):
            log_path = os.path.join(os.path.dirname(sys.executable), "lumo.log")
            f = open(log_path, "a", encoding="utf-8", buffering=1)
        else:
            f = open(os.devnull, "w")
    except OSError:
        import io
        f = io.StringIO()
    if sys.stdout is None:
        sys.stdout = f
    if sys.stderr is None:
        sys.stderr = f


_fix_noconsole_streams()

import uvicorn  # noqa: E402

from photovault.config import settings  # noqa: E402
from photovault.main import app  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="拾光集 Lumo 服务端")
    parser.add_argument("--no-tray", action="store_true", help="不启动系统托盘")
    parser.add_argument("--host", default=settings.host)
    parser.add_argument("--port", type=int, default=settings.port)
    args = parser.parse_args()

    stop_event = threading.Event()

    def _shutdown(*_):
        stop_event.set()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    if not args.no_tray and sys.platform == "win32":
        from photovault.tray import start_tray
        start_tray(on_exit=_shutdown)

    print(f"拾光集 Lumo 服务启动: http://127.0.0.1:{args.port}/  (数据目录: {settings.data_dir})")
    config = uvicorn.Config(app, host=args.host, port=args.port, log_level="info")
    server = uvicorn.Server(config)

    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()

    try:
        while server_thread.is_alive() and not stop_event.wait(0.5):
            pass
    except KeyboardInterrupt:
        pass

    server.should_exit = True
    server_thread.join(timeout=5)
    print("拾光集 Lumo 已退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
