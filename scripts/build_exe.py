"""Build slimmer standalone Windows desktop bundle + portable ZIP + desktop shortcut script."""

from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
ENTRY = SRC / "desensitizer" / "main.py"
WEB_DIR = SRC / "desensitizer" / "web"

_SHORTCUT_BAT = """@echo off
chcp 65001 >nul
powershell -NoProfile -Command "$ws = New-Object -ComObject WScript.Shell; $s = $ws.CreateShortcut([Environment]::GetFolderPath('Desktop') + '\\本地合规脱敏工具.lnk'); $s.TargetPath = '%~dp0LocalDesensitizer.exe'; $s.WorkingDirectory = '%~dp0'; $s.Description = '本地 AI 合规脱敏工具（100% 离线）'; $s.Save()"
echo 已在桌面创建“本地合规脱敏工具”快捷方式。
pause
"""


def _dir_size_mb(path: Path) -> float:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) / (1024 * 1024)


def main() -> None:
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        "LocalDesensitizer",
        "--paths",
        str(SRC),
        "--add-data",
        f"{WEB_DIR};desensitizer/web",
        "--collect-data",
        "jieba",
        "--collect-data",
        "rapidocr_onnxruntime",
        "--collect-data",
        "pptx",
        "--exclude-module",
        "tkinter",
        "--exclude-module",
        "matplotlib",
        "--exclude-module",
        "scipy",
        "--exclude-module",
        "IPython",
        "--exclude-module",
        "pytest",
        "--hidden-import",
        "pptx",
        "--hidden-import",
        "uvicorn.logging",
        "--hidden-import",
        "uvicorn.loops",
        "--hidden-import",
        "uvicorn.loops.auto",
        "--hidden-import",
        "uvicorn.protocols",
        "--hidden-import",
        "uvicorn.protocols.http",
        "--hidden-import",
        "uvicorn.protocols.http.auto",
        "--hidden-import",
        "uvicorn.protocols.websockets",
        "--hidden-import",
        "uvicorn.protocols.websockets.auto",
        "--hidden-import",
        "uvicorn.lifespan",
        "--hidden-import",
        "uvicorn.lifespan.on",
        "--hidden-import",
        "webview",
        "--hidden-import",
        "onnxruntime",
        "--hidden-import",
        "jieba.posseg",
        "--hidden-import",
        "desensitizer.parsers.text_proc",
        "--hidden-import",
        "desensitizer.parsers.docx_proc",
        "--hidden-import",
        "desensitizer.parsers.xlsx_proc",
        "--hidden-import",
        "desensitizer.parsers.pptx_proc",
        "--hidden-import",
        "desensitizer.parsers.pdf_proc",
        "--hidden-import",
        "desensitizer.parsers.ocr_proc",
        "--hidden-import",
        "desensitizer.engine.redactor",
        "--hidden-import",
        "desensitizer.engine.report",
        "--hidden-import",
        "desensitizer.engine.detector",
        "--hidden-import",
        "desensitizer.engine.presets",
        str(ENTRY),
    ]
    print("Running:", " ".join(cmd))
    subprocess.run(cmd, cwd=str(ROOT), check=True)

    dist_dir = ROOT / "dist" / "LocalDesensitizer"
    exe_path = dist_dir / "LocalDesensitizer.exe"
    bat_path = dist_dir / "创建桌面快捷方式.bat"
    bat_path.write_text(_SHORTCUT_BAT, encoding="utf-8-sig")

    zip_path = ROOT / "dist" / "LocalDesensitizer-Windows-x64.zip"
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file in dist_dir.rglob("*"):
            if file.is_file():
                zf.write(file, arcname=str(Path("LocalDesensitizer") / file.relative_to(dist_dir)))

    print(f"\nBuild complete: {exe_path}")
    print(f"Folder size: {_dir_size_mb(dist_dir):.1f} MB")
    print(f"Portable ZIP: {zip_path} ({zip_path.stat().st_size / (1024 * 1024):.1f} MB)")


if __name__ == "__main__":
    main()
