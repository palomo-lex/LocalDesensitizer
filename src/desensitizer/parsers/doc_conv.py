"""Offline legacy Word (.doc) -> .docx converter using local WPS, Word, or LibreOffice.

Key speed & reliability design:
1. Disguised OOXML `.docx` renamed as `.doc` (`PK\\x03\\x04`) passes through in 0 ms.
2. Primary Windows launcher is `cscript.exe //nologo` VBScript (~58 ms startup vs
   ~1,826 ms for bare `powershell.exe`!), running with `cwd=tmp_dir` and bare ASCII
   relative filenames so Chinese Windows usernames never break COM or encoding.
3. Batch helper `convert_docs_batch()` converts ALL uncached `.doc` files inside ONE
   WPS/Word COM session (~840 ms/doc vs ~4.6 s/doc cold!).
4. Bounded in-memory SHA-256 LRU cache ensures preview -> export converts each file once.
5. Macros disabled (`AutomationSecurity = 3`), read-only open, hard timeout, and clean
   PowerShell fallback only if `cscript` is unavailable or blocked.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

_PK_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_RTF_MAGIC = b"{\\rtf"
_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

_CACHE_LOCK = threading.Lock()
_DOC_CACHE: "OrderedDict[str, bytes]" = OrderedDict()
_CACHE_MAX_ITEMS = 16
_CACHE_MAX_BYTES = 64 * 1024 * 1024


def _cache_get(key: str) -> Optional[bytes]:
    with _CACHE_LOCK:
        val = _DOC_CACHE.get(key)
        if val is not None:
            _DOC_CACHE.move_to_end(key)
        return val


def _cache_put(key: str, docx_bytes: bytes) -> None:
    if len(docx_bytes) > _CACHE_MAX_BYTES:
        return
    with _CACHE_LOCK:
        _DOC_CACHE[key] = docx_bytes
        _DOC_CACHE.move_to_end(key)
        total = sum(len(v) for v in _DOC_CACHE.values())
        while len(_DOC_CACHE) > _CACHE_MAX_ITEMS or total > _CACHE_MAX_BYTES:
            _, evicted = _DOC_CACHE.popitem(last=False)
            total -= len(evicted)


# Pure-ASCII VBScript using relative args via cwd=tmp_dir (immune to Chinese user paths)
_VBS_BATCH_SCRIPT = """Option Explicit
Dim fso, app, doc, progId, i, src, dst, errMsg
If WScript.Arguments.Count < 3 Then WScript.Quit 2
progId = WScript.Arguments(0)
Set fso = CreateObject("Scripting.FileSystemObject")
On Error Resume Next
Set app = CreateObject(progId)
If Err.Number <> 0 Then
  WScript.StdErr.WriteLine "CREATE_ERR: " & Err.Description
  WScript.Quit 3
End If
app.Visible = False
app.DisplayAlerts = 0
app.AutomationSecurity = 3
app.ScreenUpdating = False
On Error GoTo 0
For i = 1 To WScript.Arguments.Count - 1 Step 2
  src = fso.GetAbsolutePathName(WScript.Arguments(i))
  dst = fso.GetAbsolutePathName(WScript.Arguments(i + 1))
  Set doc = Nothing
  On Error Resume Next
  Err.Clear
  Set doc = app.Documents.Open(src, False, True, False)
  If Err.Number = 0 And Not (doc Is Nothing) Then
    Err.Clear
    doc.SaveAs dst, 16
    If Err.Number <> 0 Then
      errMsg = Err.Description
      Err.Clear
      doc.SaveAs2 dst, 16
    End If
    doc.Close 0
    Set doc = Nothing
  End If
  On Error GoTo 0
Next
On Error Resume Next
app.Quit
Set app = Nothing
"""

_PS_CONVERT_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$progId = $env:DOC_PROGID
$src = $env:DOC_SRC
$dst = $env:DOC_DST
$app = $null
$doc = $null
try {
    $app = New-Object -ComObject $progId
    try { $app.Visible = $false } catch {}
    try { $app.DisplayAlerts = 0 } catch {}
    try { $app.AutomationSecurity = 3 } catch {}
    $doc = $app.Documents.Open($src, $false, $true, $false)
    try { $doc.SaveAs2($dst, 16) } catch { $doc.SaveAs($dst, 16) }
    $doc.Close(0)
    $doc = $null
} finally {
    if ($null -ne $doc) {
        try { $doc.Close(0) } catch {}
        try { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($doc) } catch {}
    }
    if ($null -ne $app) {
        try { $app.Quit() } catch {}
        try { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($app) } catch {}
    }
}
"""


def _available_com_progids() -> List[str]:
    if sys.platform != "win32":
        return []
    import winreg

    found: List[str] = []
    # Prefer KWPS (WPS) when installed — starts ~1.9x faster than Word COM on Windows
    for prog in ("KWPS.Application", "Word.Application"):
        try:
            key = winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog)
            winreg.CloseKey(key)
            found.append(prog)
        except OSError:
            continue
    return found


def _find_soffice() -> Optional[str]:
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    if sys.platform == "win32":
        for cand in (
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        ):
            if Path(cand).exists():
                return cand
    return None


def _run_cscript_batch(
    prog_id: str,
    tmp_dir: Path,
    pairs: Sequence[Tuple[str, str]],
    timeout: float,
) -> Optional[str]:
    cscript = shutil.which("cscript") or r"C:\Windows\System32\cscript.exe"
    if not Path(cscript).exists():
        return "cscript 不可用"
    vbs = tmp_dir / "conv.vbs"
    vbs.write_text(_VBS_BATCH_SCRIPT, encoding="ascii")
    args: List[str] = [cscript, "//nologo", "conv.vbs", prog_id]
    for src_name, dst_name in pairs:
        args.extend([src_name, dst_name])
    try:
        proc = subprocess.run(
            args,
            cwd=str(tmp_dir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return f"{prog_id} 转换超时（>{int(timeout)}s）"
    except Exception as exc:
        return f"cscript/{prog_id} 启动失败：{exc}"
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="ignore").strip() or f"exit {proc.returncode}"
        return f"cscript/{prog_id} 失败：{err[:160]}"
    return None


def _convert_via_ps_fallback(prog_id: str, src: Path, dst: Path, timeout: float) -> Optional[str]:
    env = os.environ.copy()
    env["DOC_PROGID"] = prog_id
    env["DOC_SRC"] = str(src)
    env["DOC_DST"] = str(dst)
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_CONVERT_SCRIPT],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return f"{prog_id} 转换超时（>{int(timeout)}s）"
    except Exception as exc:
        return f"{prog_id} 启动失败：{exc}"
    if dst.exists() and dst.stat().st_size > 0 and dst.read_bytes()[:4] == _PK_MAGIC:
        return None
    err = proc.stderr.decode("utf-8", errors="ignore").strip() or proc.stdout.decode("utf-8", errors="ignore").strip()
    return f"{prog_id} 失败：{err[:160] or f'exit {proc.returncode}'}"


def _convert_via_soffice(soffice: str, src: Path, out_dir: Path, timeout: float) -> Optional[str]:
    dst = out_dir / (src.stem + ".docx")
    try:
        proc = subprocess.run(
            [soffice, "--headless", "--convert-to", "docx", "--outdir", str(out_dir), str(src)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return f"LibreOffice 转换超时（>{int(timeout)}s）"
    except Exception as exc:
        return f"LibreOffice 启动失败：{exc}"
    if dst.exists() and dst.stat().st_size > 0 and dst.read_bytes()[:4] == _PK_MAGIC:
        return None
    err = proc.stderr.decode("utf-8", errors="ignore").strip()
    return f"LibreOffice 失败：{err[:160] or f'exit {proc.returncode}'}"


def _is_valid_docx_file(path: Path) -> bool:
    return path.exists() and path.stat().st_size > 0 and path.read_bytes()[:4] == _PK_MAGIC


def convert_docs_batch(doc_bytes_list: Sequence[bytes], timeout_per_file: float = 45.0) -> Dict[str, bytes]:
    """Batch-convert multiple uncached `.doc` payloads inside ONE COM session and populate cache.

    Returns mapping `{sha256_hex: docx_bytes}` for all successfully converted valid items.
    """
    todo: Dict[str, bytes] = {}
    results: Dict[str, bytes] = {}
    for data in doc_bytes_list:
        if not data or data[:4] == _PK_MAGIC:
            continue
        is_ole = data[:8] == _OLE_MAGIC
        is_rtf = data.lstrip()[:5].lower() == _RTF_MAGIC
        if not (is_ole or is_rtf):
            continue
        key = hashlib.sha256(data).hexdigest()
        cached = _cache_get(key)
        if cached is not None:
            results[key] = cached
        else:
            todo[key] = data

    if not todo:
        return results

    prog_ids = _available_com_progids()
    soffice = _find_soffice()
    if not prog_ids and not soffice:
        return results

    timeout = max(timeout_per_file, min(180.0, 20.0 + 12.0 * len(todo)))
    with tempfile.TemporaryDirectory(prefix="doc2docx_") as tmp:
        tmp_dir = Path(tmp)
        pending: List[Tuple[str, str, str]] = []
        for idx, (key, data) in enumerate(todo.items()):
            src_name = f"in_{idx}.doc"
            dst_name = f"out_{idx}.docx"
            (tmp_dir / src_name).write_bytes(data)
            pending.append((key, src_name, dst_name))

        # 1. Fast single-session cscript COM batch
        for prog_id in prog_ids:
            if not pending:
                break
            _run_cscript_batch(prog_id, tmp_dir, [(s, d) for _, s, d in pending], timeout=timeout)
            still_pending: List[Tuple[str, str, str]] = []
            for key, s, d in pending:
                out_path = tmp_dir / d
                if _is_valid_docx_file(out_path):
                    out_bytes = out_path.read_bytes()
                    _cache_put(key, out_bytes)
                    results[key] = out_bytes
                else:
                    still_pending.append((key, s, d))
            pending = still_pending

        # 2. LibreOffice fallback for any remaining items
        if pending and soffice:
            still_pending = []
            for key, s, _ in pending:
                _convert_via_soffice(soffice, tmp_dir / s, tmp_dir, timeout=timeout_per_file)
                out_path = tmp_dir / (Path(s).stem + ".docx")
                if _is_valid_docx_file(out_path):
                    out_bytes = out_path.read_bytes()
                    _cache_put(key, out_bytes)
                    results[key] = out_bytes
                else:
                    still_pending.append((key, s, ""))
            pending = still_pending

    return results


def convert_doc_to_docx(data: bytes, timeout: float = 45.0) -> bytes:
    """Convert legacy .doc bytes to .docx bytes locally and offline."""
    if not data:
        raise ValueError("该 .doc 文件为空。")
    if data[:4] == _PK_MAGIC:
        return data
    is_ole = data[:8] == _OLE_MAGIC
    is_rtf = data.lstrip()[:5].lower() == _RTF_MAGIC
    if not (is_ole or is_rtf):
        raise ValueError("该 .doc 文件格式无效或已损坏，无法识别。")

    cache_key = hashlib.sha256(data).hexdigest()
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    prog_ids = _available_com_progids()
    soffice = _find_soffice()
    if not prog_ids and not soffice:
        raise ValueError(
            "当前电脑未检测到 Microsoft Word、WPS 或 LibreOffice，无法自动转换老版 .doc，请手动另存为 .docx 后重试。"
        )

    errors: List[str] = []
    with tempfile.TemporaryDirectory(prefix="doc2docx_") as tmp:
        tmp_dir = Path(tmp)
        src = tmp_dir / "input.doc"
        dst = tmp_dir / "output.docx"
        src.write_bytes(data)

        # 1. Fast cscript VBScript launcher (~58 ms shell startup)
        for prog_id in prog_ids:
            dst.unlink(missing_ok=True)
            err = _run_cscript_batch(prog_id, tmp_dir, [("input.doc", "output.docx")], timeout=timeout)
            if _is_valid_docx_file(dst):
                out_bytes = dst.read_bytes()
                _cache_put(cache_key, out_bytes)
                return out_bytes
            if err:
                errors.append(err)

        # 2. PowerShell fallback only if cscript failed / blocked by policy
        for prog_id in prog_ids:
            dst.unlink(missing_ok=True)
            err = _convert_via_ps_fallback(prog_id, src, dst, timeout=timeout)
            if err is None and _is_valid_docx_file(dst):
                out_bytes = dst.read_bytes()
                _cache_put(cache_key, out_bytes)
                return out_bytes
            if err:
                errors.append(err)

        # 3. LibreOffice fallback
        if soffice:
            soffice_dst = tmp_dir / "input.docx"
            soffice_dst.unlink(missing_ok=True)
            err = _convert_via_soffice(soffice, src, tmp_dir, timeout=timeout)
            if err is None and _is_valid_docx_file(soffice_dst):
                out_bytes = soffice_dst.read_bytes()
                _cache_put(cache_key, out_bytes)
                return out_bytes
            if err:
                errors.append(err)

    raise ValueError(
        f"老版 .doc 自动转换失败（{'；'.join(errors)}）。如文件受密码保护或正被占用，请先关闭或手动另存为 .docx 后重试。"
    )
