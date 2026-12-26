"""Tests for text-layer PDF embedded red stamp masking and async progress job endpoints."""

from __future__ import annotations

import io
import json
import time
import zipfile

import numpy as np
import pymupdf as fitz
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from desensitizer.api import app
from desensitizer.models import PresetMode, RedactionOptions
from desensitizer.parsers.pdf_proc import redact_pdf

client = TestClient(app)


def test_text_layer_pdf_embedded_red_stamp_masked():
    # Build a synthetic circular red stamp image
    stamp = Image.new("RGB", (180, 180), color=(255, 255, 255))
    draw = ImageDraw.Draw(stamp)
    draw.ellipse((15, 15, 165, 165), outline=(220, 25, 25), width=10)
    draw.rectangle((70, 70, 110, 110), fill=(220, 25, 25))
    sbuf = io.BytesIO()
    stamp.save(sbuf, format="PNG")

    # Build text-layer PDF containing both searchable sensitive text AND the red stamp image
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 80), "Issuer: Starlight Holdings Limited", fontname="helv", fontsize=12)
    page.insert_text((72, 110), "Phone: 13800138000", fontname="helv", fontsize=12)
    page.insert_image(fitz.Rect(320, 300, 480, 460), stream=sbuf.getvalue())
    raw_pdf = doc.tobytes()
    doc.close()

    res = redact_pdf(
        raw_pdf,
        "text_with_stamp.pdf",
        RedactionOptions(preset=PresetMode.IPO_PROSPECTUS, mask_red_stamps=True),
    )
    assert res.category_counts.get("红章遮盖", 0) >= 1

    out_doc = fitz.open(stream=res.output_bytes, filetype="pdf")
    out_page = out_doc[0]
    extracted = out_page.get_text("text")
    assert "Starlight Holdings Limited" not in extracted
    assert "13800138000" not in extracted

    # Render page and verify zero red stamp pixels remain in the stamp region
    pix = out_page.get_pixmap(dpi=100, alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    out_doc.close()
    red_left = int(np.sum((arr[:, :, 0] > 180) & (arr[:, :, 1] < 80) & (arr[:, :, 2] < 80)))
    assert red_left == 0


def test_async_redact_job_progress_and_download():
    f1 = ("a.txt", "甲方：北京星辰科技有限公司，电话：13800138000".encode("utf-8"), "text/plain")
    f2 = ("b.txt", "乙方：北京星辰科技有限公司，邮箱：ir@example.com".encode("utf-8"), "text/plain")

    create = client.post(
        "/api/jobs/redact",
        files=[("files", f1), ("files", f2)],
        data={"options": json.dumps({"preset": "general"})},
    )
    assert create.status_code == 200
    job_id = create.json()["job_id"]
    assert create.json()["total_files"] == 2

    # Poll until finished
    status = None
    for _ in range(50):
        st = client.get(f"/api/jobs/{job_id}")
        assert st.status_code == 200
        status = st.json()
        if status["status"] == "done":
            break
        time.sleep(0.05)

    assert status is not None and status["status"] == "done"
    assert status["progress"] == 100
    assert status["completed_files"] == 2
    assert status["leak_scan_passed"] is True

    dl = client.get(f"/api/jobs/{job_id}/download")
    assert dl.status_code == 200
    assert dl.headers["x-leak-scan-passed"] == "true"
    with zipfile.ZipFile(io.BytesIO(dl.content)) as zf:
        names = set(zf.namelist())
        assert "a_脱敏版.txt" in names
        assert "b_脱敏版.txt" in names
        assert "mapping.json" in names
        assert "audit_report.json" in names
        assert "脱敏合规报告.html" in names
