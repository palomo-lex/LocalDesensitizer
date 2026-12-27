"""Desktop entrypoint: starts local 127.0.0.1 FastAPI server and opens pywebview window."""

from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn

from desensitizer.api import app


def _log_startup_error(msg: str) -> None:
    try:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "LocalDesensitizer"
        base.mkdir(parents=True, exist_ok=True)
        with (base / "startup.log").open("a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def _ensure_stdio() -> None:
    """In PyInstaller --windowed builds, sys.stdout/stderr are None."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def find_free_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


def wait_for_server(url: str, timeout: float = 10.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/api/health", timeout=0.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.02)
    return False


def start_server(host: str, port: int) -> uvicorn.Server:
    _ensure_stdio()
    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="warning",
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    return server


def main() -> None:
    _ensure_stdio()
    parser = argparse.ArgumentParser(description="本地 AI 合规脱敏工具（100% 离线运行）")
    parser.add_argument("--web", action="store_true", help="使用系统浏览器打开而非桌面窗口")
    parser.add_argument("--port", type=int, default=0, help="指定本地监听端口（默认自动分配）")
    args = parser.parse_args()

    host = "127.0.0.1"
    port = args.port or find_free_port(host)
    url = f"http://{host}:{port}"

    server = start_server(host, port)

    if args.web:
        if not wait_for_server(url):
            raise RuntimeError(f"本地服务启动失败：{url}")
        print(f"本地合规脱敏已启动：{url}（按 Ctrl+C 退出）")
        webbrowser.open(url)
        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            server.should_exit = True
        return

    try:
        # Overlap pywebview (.NET CLR / WebView2) import with uvicorn startup
        import webview

        # Allow native SaveFileDialog downloads in Edge WebView2 (disabled by default)
        webview.settings["ALLOW_DOWNLOADS"] = True

        if not wait_for_server(url):
            raise RuntimeError(f"本地服务启动失败：{url}")
        webview.create_window(
            "本地合规脱敏",
            url,
            width=1180,
            height=700,
            min_size=(900, 560),
        )
        webview.start(gui="edgechromium")
    except Exception:
        _log_startup_error(f"pywebview failed, falling back to browser:\n{traceback.format_exc()}")
        if not wait_for_server(url):
            raise RuntimeError(f"本地服务启动失败：{url}")
        print(f"桌面窗口初始化失败，回退至浏览器打开：{url}")
        webbrowser.open(url)
        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    finally:
        server.should_exit = True


if __name__ == "__main__":
    main()
