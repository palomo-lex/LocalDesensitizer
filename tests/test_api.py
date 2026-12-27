"""FastAPI endpoint tests covering health, analyze, redact ZIP, and restore."""

from __future__ import annotations

import io
import json
import zipfile

from conftest import SAMPLE_COMPANY_A, SAMPLE_PHONE
from fastapi.testclient import TestClient

from desensitizer.api import app

client = TestClient(app)


def test_health_and_frontend():
    resp = client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["offline"] is True

    root = client.get("/")
    assert root.status_code == 200
    assert "本地合规脱敏" in root.text


def test_analyze_redact_and_restore_flow(sample_docx_bytes: bytes, sample_txt_bytes: bytes):
    # Analyze
    r_analyze = client.post(
        "/api/analyze",
        files={"file": ("协议.docx", sample_docx_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        data={"options": json.dumps({"reversible": True})},
    )
    assert r_analyze.status_code == 200
    a_data = r_analyze.json()
    assert a_data["total_hits"] >= 4
    assert a_data["unique_count"] >= 4

    # Redact ZIP bundle
    r_redact = client.post(
        "/api/redact",
        files={"file": ("合同.txt", sample_txt_bytes, "text/plain")},
        data={"options": json.dumps({"reversible": True, "generate_report": True})},
    )
    assert r_redact.status_code == 200
    assert r_redact.headers["content-type"] == "application/zip"

    with zipfile.ZipFile(io.BytesIO(r_redact.content)) as zf:
        names = set(zf.namelist())
        assert "合同_脱敏版.txt" in names
        assert "mapping.json" in names
        assert "audit_report.json" in names
        assert "脱敏合规报告.html" in names

        redacted_text = zf.read("合同_脱敏版.txt").decode("utf-8")
        mapping_bytes = zf.read("mapping.json")
        mapping_obj = json.loads(mapping_bytes.decode("utf-8"))

    assert SAMPLE_COMPANY_A not in redacted_text
    assert SAMPLE_PHONE not in redacted_text

    # Restore text endpoint
    r_restore_text = client.post(
        "/api/restore/text",
        json={"text": redacted_text, "mapping": mapping_obj},
    )
    assert r_restore_text.status_code == 200
    rt = r_restore_text.json()
    assert rt["replacements_count"] >= 4
    assert SAMPLE_COMPANY_A in rt["restored_text"]
    assert SAMPLE_PHONE in rt["restored_text"]

    # Restore file endpoint
    r_restore_file = client.post(
        "/api/restore/file",
        files={
            "file": ("合同_脱敏版.txt", redacted_text.encode("utf-8"), "text/plain"),
            "mapping_file": ("mapping.json", mapping_bytes, "application/json"),
        },
    )
    assert r_restore_file.status_code == 200
    assert SAMPLE_COMPANY_A in r_restore_file.content.decode("utf-8")


def test_start_server_with_none_stdio():
    """Regression test for PyInstaller --windowed where stdout/stderr are None."""
    import sys
    import urllib.request

    from desensitizer.main import find_free_port, start_server, wait_for_server

    orig_out, orig_err = sys.stdout, sys.stderr
    server = None
    try:
        sys.stdout = None  # type: ignore[assignment]
        sys.stderr = None  # type: ignore[assignment]
        port = find_free_port("127.0.0.1")
        url = f"http://127.0.0.1:{port}"
        server = start_server("127.0.0.1", port)
        assert wait_for_server(url, timeout=8.0)
        with urllib.request.urlopen(f"{url}/api/health", timeout=2.0) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["status"] == "ok"
    finally:
        if server is not None:
            server.should_exit = True
        sys.stdout = orig_out
        sys.stderr = orig_err


def test_desktop_allows_downloads():
    """Ensure main.py enables pywebview ALLOW_DOWNLOADS so SaveFileDialog works."""
    from pathlib import Path

    main_src = (
        Path(__file__).resolve().parents[1] / "src" / "desensitizer" / "main.py"
    ).read_text(encoding="utf-8")
    assert 'webview.settings["ALLOW_DOWNLOADS"] = True' in main_src
