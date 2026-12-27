"""Tests for legacy Word (.doc) support including disguised OOXML and real COM conversion."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from docx import Document

from desensitizer.models import PresetMode, RedactionOptions
from desensitizer.parsers import SUPPORTED_EXTS, analyze_file, redact_file, restore_file
from desensitizer.parsers.doc_conv import _available_com_progids, convert_doc_to_docx


def _make_sample_docx_bytes() -> bytes:
    doc = Document()
    doc.add_paragraph("江南仲裁委员会")
    doc.add_paragraph("申请人：林涛，住所在清河市青山区明德路18号4幢201室。")
    doc.add_paragraph("委托代理人：周明，蓝海星辰律师事务所律师。")
    doc.add_paragraph("经审理查明：林涛与蓝海星辰律师事务所签订合同，并支付了20000元律师费给蓝海星辰律师事务所。")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_doc_extension_supported_and_invalid_rejected():
    assert ".doc" in SUPPORTED_EXTS
    with pytest.raises(ValueError, match="无效或已损坏"):
        convert_doc_to_docx(b"not-a-valid-doc-file")
    with pytest.raises(ValueError, match="为空"):
        convert_doc_to_docx(b"")


def test_disguised_docx_with_doc_extension():
    raw = _make_sample_docx_bytes()
    opts = RedactionOptions(preset=PresetMode.LEGAL_INSTRUMENT)
    a_res = analyze_file(raw, "示例合同.doc", opts)
    assert a_res.file_type == "doc"
    assert a_res.total_hits >= 4

    r_res = redact_file(raw, "示例合同.doc", opts)
    assert r_res.output_filename.endswith(".docx")
    assert r_res.mapping is not None
    assert r_res.mapping.source_filename == "示例合同.doc"

    out_doc = Document(io.BytesIO(r_res.output_bytes))
    out_text = "\n".join(p.text for p in out_doc.paragraphs)
    assert "林涛" not in out_text
    assert "蓝海星辰律师事务所" not in out_text
    assert "申请人：" in out_text
    assert "经审理查明" in out_text
    assert "并支付了20000元律师费给" in out_text

    restored_bytes, out_name, _, count = restore_file(r_res.output_bytes, r_res.output_filename, r_res.mapping)
    assert out_name.endswith(".docx")
    assert count >= 4
    restored_doc = Document(io.BytesIO(restored_bytes))
    restored_text = "\n".join(p.text for p in restored_doc.paragraphs)
    assert "林涛" in restored_text
    assert "蓝海星辰律师事务所" in restored_text


@pytest.mark.skipif(
    sys.platform != "win32" or not _available_com_progids(),
    reason="Requires Windows with Microsoft Word or WPS COM installed",
)
def test_real_binary_doc_roundtrip_via_local_office():
    docx_bytes = _make_sample_docx_bytes()
    prog_id = _available_com_progids()[0]
    ps_script = r"""
    $ErrorActionPreference = 'Stop'
    $app = $null; $doc = $null
    try {
        $app = New-Object -ComObject $env:DOC_PROGID
        try { $app.Visible = $false } catch {}
        try { $app.DisplayAlerts = 0 } catch {}
        try { $app.AutomationSecurity = 3 } catch {}
        $doc = $app.Documents.Open($env:DOC_SRC, $false, $true, $false)
        # wdFormatDocument97 = 0 (.doc binary)
        try { $doc.SaveAs2($env:DOC_DST, 0) } catch { $doc.SaveAs($env:DOC_DST, 0) }
        $doc.Close(0); $doc = $null
    } finally {
        if ($null -ne $doc) { try { $doc.Close(0) } catch {} }
        if ($null -ne $app) { try { $app.Quit(0) } catch { try { $app.Quit() } catch {} } }
        [GC]::Collect()
    }
    """
    with tempfile.TemporaryDirectory(prefix="real_doc_test_") as tmp:
        src = Path(tmp) / "seed.docx"
        doc_path = Path(tmp) / "real.doc"
        src.write_bytes(docx_bytes)
        env = os.environ.copy()
        env["DOC_PROGID"] = prog_id
        env["DOC_SRC"] = str(src)
        env["DOC_DST"] = str(doc_path)
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            env=env,
            stdin=subprocess.DEVNULL,
            check=True,
            timeout=45,
        )
        real_doc_bytes = doc_path.read_bytes()

    # Confirm it is genuinely OLE2 binary Word 97-2003 format
    assert real_doc_bytes[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

    opts = RedactionOptions(preset=PresetMode.LEGAL_INSTRUMENT)
    r_res = redact_file(real_doc_bytes, "真实测试裁决书.doc", opts)
    assert r_res.output_filename == "真实测试裁决书_脱敏版.docx"
    out_doc = Document(io.BytesIO(r_res.output_bytes))
    out_text = "\n".join(p.text for p in out_doc.paragraphs)
    assert "林涛" not in out_text
    assert "周明" not in out_text
    assert "蓝海星辰律师事务所" not in out_text
    assert "清河市青山区明德路18号4幢201室" not in out_text
    assert "申请人：" in out_text
    assert "并支付了20000元律师费给" in out_text
    assert "江南仲裁委员会" in out_text
