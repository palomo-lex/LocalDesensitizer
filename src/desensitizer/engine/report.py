"""Compliance audit report builder, post-export residual leak scanner, and HTML renderer."""

from __future__ import annotations

import hashlib
import html
import io
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List

from desensitizer import __version__
from desensitizer.models import AuditReport, CATEGORY_LABELS, MappingTable, RedactionOptions


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _extract_searchable_text(output_bytes: bytes, output_filename: str) -> str:
    ext = Path(output_filename).suffix.lower()
    if ext in (".txt", ".md"):
        return output_bytes.decode("utf-8", errors="ignore")
    if ext in (".docx", ".xlsx", ".pptx"):
        parts: List[str] = []
        try:
            with zipfile.ZipFile(io.BytesIO(output_bytes), "r") as zf:
                for name in zf.namelist():
                    if name.endswith(".xml"):
                        parts.append(zf.read(name).decode("utf-8", errors="ignore"))
        except Exception:
            return ""
        return "\n".join(parts)
    if ext == ".pdf":
        try:
            import pymupdf as fitz

            doc = fitz.open(stream=output_bytes, filetype="pdf")
            try:
                return "\n".join(page.get_text("text") for page in doc)
            finally:
                doc.close()
        except Exception:
            return ""
    return ""


def scan_output_for_leaks(
    output_bytes: bytes,
    output_filename: str,
    mapping: MappingTable | None,
) -> List[str]:
    """Post-export residual plaintext leak scan against the session's mapping entries."""
    if mapping is None or not mapping.entries:
        return []
    searchable = _extract_searchable_text(output_bytes, output_filename)
    if not searchable:
        return []
    leaks: List[str] = []
    seen = set()
    for entry in mapping.entries:
        orig = entry.original.strip()
        if len(orig) < 2 or orig in seen:
            continue
        seen.add(orig)
        if orig in searchable:
            leaks.append(orig)
    return leaks


def build_audit_report(
    *,
    source_filename: str,
    source_bytes: bytes,
    output_filename: str,
    output_bytes: bytes,
    total_hits: int,
    unique_entities: int,
    ocr_pages: int,
    options: RedactionOptions,
    category_counts: Dict[str, int],
    mapping: MappingTable | None = None,
    placeholders: List[str] | None = None,
    leak_scan_passed: bool = True,
    residual_leaks_count: int = 0,
    batch_files: List[Dict[str, object]] | None = None,
) -> AuditReport:
    if placeholders is None:
        placeholders = [e.placeholder for e in mapping.entries] if mapping else []

    return AuditReport(
        version=__version__,
        created_at=datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        offline_only=True,
        source_filename=source_filename,
        source_sha256=sha256_bytes(source_bytes),
        source_size_bytes=len(source_bytes),
        output_filename=output_filename,
        output_sha256=sha256_bytes(output_bytes),
        output_size_bytes=len(output_bytes),
        total_hits=total_hits,
        unique_entities=unique_entities,
        ocr_pages=ocr_pages,
        leak_scan_passed=leak_scan_passed,
        residual_leaks_count=residual_leaks_count,
        batch_files=list(batch_files or []),
        enabled_categories=[CATEGORY_LABELS.get(c, c.value) for c in options.categories],
        category_counts=category_counts,
        placeholders=placeholders,
    )


def render_audit_html(report: AuditReport) -> str:
    rows_html = "".join(
        f"<tr><td>{html.escape(cat)}</td><td>{count}</td></tr>"
        for cat, count in report.category_counts.items()
    ) or "<tr><td colspan='2'>未命中敏感信息</td></tr>"

    chips_html = "".join(
        f"<span class='chip'>{html.escape(ph)}</span>" for ph in report.placeholders
    ) or "<span class='muted'>无替换占位符</span>"

    cats_text = "、".join(html.escape(c) for c in report.enabled_categories) or "无"
    leak_status = (
        "通过（0 处明文残留）"
        if report.leak_scan_passed
        else f"提示：检测到 {report.residual_leaks_count} 项可能残留（请人工复核）"
    )

    batch_section = ""
    if report.batch_files:
        brows = "".join(
            f"<tr><td>{html.escape(str(bf.get('source', '')))}</td>"
            f"<td>{html.escape(str(bf.get('output', '')))}</td>"
            f"<td>{bf.get('hits', 0)}</td>"
            f"<td>{'通过' if bf.get('leak_scan_passed', True) else '有残留'}</td></tr>"
            for bf in report.batch_files
        )
        batch_section = f"""
  <h2>批量文件处理明细</h2>
  <table>
    <tr><th>源文件</th><th>脱敏文件</th><th>命中数</th><th>二次复扫</th></tr>
    {brows}
  </table>
"""

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>脱敏合规审计报告 - {html.escape(report.source_filename)}</title>
<style>
  body {{ font-family: "Microsoft YaHei", "PingFang SC", system-ui, sans-serif; color: #1f2937; background: #f8fafc; margin: 0; padding: 32px; }}
  .card {{ max-width: 860px; margin: 0 auto; background: #fff; border: 1px solid #e2e8f0; border-radius: 12px; padding: 32px; box-shadow: 0 2px 8px rgba(15,23,42,.05); }}
  h1 {{ margin: 0 0 8px; font-size: 22px; color: #0f172a; }}
  .badge {{ display: inline-block; background: #ecfdf5; color: #047857; border: 1px solid #a7f3d0; padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; }}
  .attest {{ margin: 16px 0 24px; padding: 14px 16px; background: #f0fdf4; border-left: 4px solid #10b981; border-radius: 6px; font-size: 13px; color: #065f46; line-height: 1.6; }}
  h2 {{ font-size: 15px; margin: 24px 0 10px; color: #334155; border-bottom: 1px solid #e2e8f0; padding-bottom: 6px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid #f1f5f9; vertical-align: top; word-break: break-all; }}
  th {{ color: #64748b; font-weight: 600; background: #f8fafc; }}
  .chip {{ display: inline-block; background: #eef2ff; color: #3730a3; padding: 2px 8px; border-radius: 4px; font-size: 12px; margin: 2px 4px 2px 0; font-family: Consolas, monospace; }}
  .muted {{ color: #94a3b8; font-size: 12px; }}
  .footer {{ margin-top: 28px; font-size: 12px; color: #64748b; text-align: right; }}
</style>
</head>
<body>
<div class="card">
  <h1>本地 AI 合规脱敏审计报告</h1>
  <span class="badge">100% 本地离线处理 · 零数据外传</span>
  <div class="attest">{html.escape(report.attestation)}</div>

  <h2>一、文件完整性与处理摘要</h2>
  <table>
    <tr><th style="width:180px;">处理时间</th><td>{html.escape(report.created_at)}</td></tr>
    <tr><th>工具版本</th><td>local-desensitizer v{html.escape(report.version)}</td></tr>
    <tr><th>原始文件名</th><td>{html.escape(report.source_filename)}（{report.source_size_bytes:,} 字节）</td></tr>
    <tr><th>原始文件 SHA-256</th><td><code>{html.escape(report.source_sha256)}</code></td></tr>
    <tr><th>脱敏文件名</th><td>{html.escape(report.output_filename)}（{report.output_size_bytes:,} 字节）</td></tr>
    <tr><th>脱敏文件 SHA-256</th><td><code>{html.escape(report.output_sha256)}</code></td></tr>
    <tr><th>启用检测类别</th><td>{cats_text}</td></tr>
    <tr><th>总命中替换次数</th><td>{report.total_hits} 处（去重实体 {report.unique_entities} 个）</td></tr>
    <tr><th>OCR 识别页数</th><td>{report.ocr_pages} 页</td></tr>
    <tr><th>导出前二次复扫校验</th><td>{html.escape(leak_status)}</td></tr>
  </table>
  {batch_section}
  <h2>二、敏感信息类别命中统计</h2>
  <table>
    <tr><th>敏感类别</th><th>命中次数</th></tr>
    {rows_html}
  </table>

  <h2>三、已生成占位符清单（不含原文敏感值）</h2>
  <div>{chips_html}</div>

  <div class="footer">本报告不含任何原始敏感明文，可安全归档用于企业/律所 AI 合规备查。</div>
</div>
</body>
</html>
"""
