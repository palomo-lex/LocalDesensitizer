"""Tests for IPO Prospectus Mode (HKEX + A-share), deep docx XML, and hard gate."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import zipfile

from fastapi.testclient import TestClient

from desensitizer.api import app
from desensitizer.engine.presets import extract_defined_aliases, is_whitelisted_entity
from desensitizer.gate import _build_deep_docx_bytes, run_gate
from desensitizer.models import PresetMode, RedactionOptions
from desensitizer.parsers.docx_proc import redact_docx, restore_docx
from desensitizer.parsers.text_proc import redact_text_file

client = TestClient(app)


def test_alias_extraction_bilingual():
    text = """
星辰科技 指 北京星辰科技有限公司
"Starlight" means Starlight Holdings Limited
上海远景律师事务所（以下简称“远景律所”或“发行人律师”）
"""
    aliases = extract_defined_aliases(text)
    assert aliases.get("星辰科技") == "北京星辰科技有限公司"
    assert aliases.get("Starlight") == "Starlight Holdings Limited"
    assert aliases.get("远景律所") == "上海远景律师事务所"
    # Generic stopword must NOT be extracted
    assert "发行人律师" not in aliases


def test_public_entity_whitelist():
    assert is_whitelisted_entity("香港联合交易所有限公司") is True
    assert is_whitelisted_entity("中国证监会") is True
    assert is_whitelisted_entity("The Stock Exchange of Hong Kong Limited") is True
    assert is_whitelisted_entity("Securities and Futures Commission") is True
    assert is_whitelisted_entity("北京星辰科技有限公司") is False
    assert is_whitelisted_entity("Starlight Holdings Limited") is False


def test_docx_comments_footnotes_textboxes_redacted_and_restored():
    raw_docx = _build_deep_docx_bytes()
    opts = RedactionOptions(preset=PresetMode.IPO_PROSPECTUS)
    res = redact_docx(raw_docx, "招股书底稿.docx", opts)
    assert res.mapping is not None

    with zipfile.ZipFile(io.BytesIO(res.output_bytes), "r") as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
        comments_xml = zf.read("word/comments.xml").decode("utf-8")
        footnotes_xml = zf.read("word/footnotes.xml").decode("utf-8")

    assert "北京星辰科技有限公司" not in doc_xml
    assert "星辰科技" not in doc_xml
    assert "ZL202410123456.7" not in doc_xml
    assert "星辰科技" not in comments_xml
    assert "CHAN Tai Man" not in comments_xml
    assert "HCA 1234/2025" not in footnotes_xml
    assert "北京星辰科技有限公司" not in footnotes_xml

    # Restore round-trip brings secrets back inside comments/footnotes/textboxes too
    restored_bytes, count = restore_docx(res.output_bytes, res.mapping)
    assert count >= 5
    with zipfile.ZipFile(io.BytesIO(restored_bytes), "r") as zf:
        assert "CHAN Tai Man" in zf.read("word/comments.xml").decode("utf-8")
        assert "HCA 1234/2025" in zf.read("word/footnotes.xml").decode("utf-8")
        assert "ZL202410123456.7" in zf.read("word/document.xml").decode("utf-8")


def test_api_ipo_prospectus_preset():
    sample = (
        "北京星辰科技有限公司（以下简称“星辰科技”）拟赴香港联合交易所有限公司上市，"
        "独立非执行董事 Mr. CHAN Tai Man，HKID: A123456(7)，案号 HCA 1234/2025。"
    ).encode("utf-8")

    resp = client.post(
        "/api/analyze",
        files={"file": ("ipo.txt", sample, "text/plain")},
        data={"options": json.dumps({"preset": "ipo_prospectus"})},
    )
    assert resp.status_code == 200
    data = resp.json()
    found = {e["value"] for e in data["entities"]}
    assert "北京星辰科技有限公司" in found
    assert "星辰科技" in found
    assert "CHAN Tai Man" in found
    assert "A123456(7)" in found
    assert "HCA 1234/2025" in found
    # Whitelisted exchange must NOT be flagged
    assert "香港联合交易所有限公司" not in found


def test_hard_gate_cli_passes():
    result = run_gate("all")
    assert result["status"] == "pass"
    assert result["violation_count"] == 0

    proc = subprocess.run(
        [sys.executable, "-m", "desensitizer.gate", "--stage", "all"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    assert payload["status"] == "pass"
