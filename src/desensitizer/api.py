"""FastAPI local backend serving single & batch desensitization APIs and SPA frontend.

Heavy engine/parser imports are deferred to request handlers for fast cold startup.
"""

from __future__ import annotations

import io
import sys
import threading
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from desensitizer import __version__
from desensitizer.models import (
    AnalyzeResponse,
    BatchAnalyzeResponse,
    BatchFileSummary,
    MappingTable,
    RedactionOptions,
    RedactionStrategy,
    RestoreTextRequest,
    RestoreTextResponse,
)


def get_web_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "desensitizer" / "web"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent / "web"


def _parse_options(options_json: str) -> RedactionOptions:
    if not options_json or not options_json.strip():
        return RedactionOptions()
    try:
        return RedactionOptions.model_validate_json(options_json)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"选项参数无效：{exc}") from exc


def _content_disposition_attachment(filename: str) -> str:
    ascii_fallback = "".join(ch if ord(ch) < 128 else "_" for ch in filename) or "download.bin"
    utf8_quoted = quote(filename, safe="")
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{utf8_quoted}"


def _dedupe_zip_name(name: str, used: set[str]) -> str:
    if name not in used:
        used.add(name)
        return name
    p = Path(name)
    idx = 2
    while True:
        cand = f"{p.stem}_{idx}{p.suffix}"
        if cand not in used:
            used.add(cand)
            return cand
        idx += 1


app = FastAPI(title="本地合规脱敏", version=__version__)


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "offline": True, "version": __version__}


@app.post("/api/analyze", response_model=AnalyzeResponse)
async def api_analyze(
    file: UploadFile = File(...),
    options: str = Form(default="{}"),
) -> AnalyzeResponse:
    from desensitizer.parsers import analyze_file

    opts = _parse_options(options)
    filename = file.filename or "document.txt"
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="上传文件为空。")
    try:
        result = analyze_file(data, filename, opts)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"文件解析失败：{exc}") from exc

    return AnalyzeResponse(
        filename=filename,
        file_type=result.file_type,
        file_size=len(data),
        total_hits=result.total_hits,
        unique_count=result.unique_count,
        ocr_pages=result.ocr_pages,
        category_counts=result.category_counts,
        entities=result.entities,
        preview_snippet=result.preview_snippet,
    )


@app.post("/api/analyze/batch", response_model=BatchAnalyzeResponse)
async def api_analyze_batch(
    files: List[UploadFile] = File(...),
    options: str = Form(default="{}"),
) -> BatchAnalyzeResponse:
    from desensitizer.engine.redactor import RedactionSession
    from desensitizer.parsers import analyze_file

    if not files:
        raise HTTPException(status_code=400, detail="请至少上传一个文件。")
    opts = _parse_options(options)
    session = RedactionSession(strategy=opts.strategy)
    summaries: List[BatchFileSummary] = []
    snippets: List[str] = []
    ocr_pages = 0

    for uf in files:
        fname = uf.filename or "document.txt"
        data = await uf.read()
        if not data:
            raise HTTPException(status_code=400, detail=f"文件为空：{fname}")
        try:
            res = analyze_file(data, fname, opts, session=session)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"{fname}：{exc}") from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"{fname} 解析失败：{exc}") from exc
        ocr_pages += res.ocr_pages
        summaries.append(
            BatchFileSummary(
                filename=fname,
                file_type=res.file_type,
                file_size=len(data),
                total_hits=res.total_hits,
                ocr_pages=res.ocr_pages,
            )
        )
        if res.preview_snippet and len("\n".join(snippets)) < 1200:
            snippets.append(f"=== {fname} ===\n{res.preview_snippet[:350]}")

    groups = session.get_entity_groups()
    return BatchAnalyzeResponse(
        file_count=len(summaries),
        total_hits=session.total_hits,
        unique_count=len(groups),
        ocr_pages=ocr_pages,
        files=summaries,
        category_counts=session.get_category_counts(),
        entities=groups,
        preview_snippet="\n\n".join(snippets)[:1200],
    )


@app.post("/api/redact")
async def api_redact(
    file: UploadFile = File(...),
    options: str = Form(default="{}"),
) -> Response:
    from desensitizer.engine.report import (
        build_audit_report,
        render_audit_html,
        scan_output_for_leaks,
    )
    from desensitizer.parsers import redact_file

    opts = _parse_options(options)
    filename = file.filename or "document.txt"
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="上传文件为空。")
    try:
        result = redact_file(data, filename, opts)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"脱敏处理失败：{exc}") from exc

    leaks = scan_output_for_leaks(result.output_bytes, result.output_filename, result.mapping)
    leak_ok = len(leaks) == 0

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(result.output_filename, result.output_bytes)

        if result.extra_text is not None and result.extra_text_filename:
            zf.writestr(result.extra_text_filename, result.extra_text.encode("utf-8"))

        if opts.reversible and opts.strategy == RedactionStrategy.PLACEHOLDER and result.mapping is not None:
            zf.writestr(
                "mapping.json",
                result.mapping.model_dump_json(indent=2).encode("utf-8"),
            )

        if opts.generate_report:
            report = build_audit_report(
                source_filename=filename,
                source_bytes=data,
                output_filename=result.output_filename,
                output_bytes=result.output_bytes,
                total_hits=result.total_hits,
                unique_entities=result.unique_entities,
                ocr_pages=result.ocr_pages,
                options=opts,
                category_counts=result.category_counts,
                mapping=result.mapping,
                placeholders=result.placeholders,
                leak_scan_passed=leak_ok,
                residual_leaks_count=len(leaks),
            )
            zf.writestr(
                "audit_report.json",
                report.model_dump_json(indent=2).encode("utf-8"),
            )
            zf.writestr(
                "脱敏合规报告.html",
                render_audit_html(report).encode("utf-8"),
            )

    stem = Path(filename).stem
    zip_name = f"{stem}_脱敏交付包.zip"
    return Response(
        content=zip_buf.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": _content_disposition_attachment(zip_name),
            "X-Total-Hits": str(result.total_hits),
            "X-Unique-Entities": str(result.unique_entities),
            "X-OCR-Pages": str(result.ocr_pages),
            "X-Leak-Scan-Passed": "true" if leak_ok else "false",
        },
    )


@app.post("/api/redact/batch")
async def api_redact_batch(
    files: List[UploadFile] = File(...),
    options: str = Form(default="{}"),
) -> Response:
    from desensitizer.engine.redactor import RedactionSession
    from desensitizer.engine.report import (
        build_audit_report,
        render_audit_html,
        scan_output_for_leaks,
        sha256_bytes,
    )
    from desensitizer.parsers import redact_file

    if not files:
        raise HTTPException(status_code=400, detail="请至少上传一个文件。")
    opts = _parse_options(options)
    session = RedactionSession(strategy=opts.strategy)
    used_names: set[str] = set()
    batch_records: List[Dict[str, object]] = []
    total_src_bytes = 0
    total_out_bytes = 0
    total_ocr_pages = 0
    total_leaks = 0

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for uf in files:
            fname = uf.filename or "document.txt"
            data = await uf.read()
            if not data:
                raise HTTPException(status_code=400, detail=f"文件为空：{fname}")
            try:
                res = redact_file(data, fname, opts, session=session)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"{fname}：{exc}") from exc
            except Exception as exc:
                raise HTTPException(status_code=500, detail=f"{fname} 脱敏失败：{exc}") from exc

            out_name = _dedupe_zip_name(res.output_filename, used_names)
            zf.writestr(out_name, res.output_bytes)
            if res.extra_text is not None and res.extra_text_filename:
                extra_name = _dedupe_zip_name(res.extra_text_filename, used_names)
                zf.writestr(extra_name, res.extra_text.encode("utf-8"))

            leaks = scan_output_for_leaks(res.output_bytes, out_name, res.mapping)
            total_leaks += len(leaks)
            total_src_bytes += len(data)
            total_out_bytes += len(res.output_bytes)
            total_ocr_pages += res.ocr_pages
            batch_records.append(
                {
                    "source": fname,
                    "source_sha256": sha256_bytes(data),
                    "output": out_name,
                    "output_sha256": sha256_bytes(res.output_bytes),
                    "hits": res.total_hits,
                    "ocr_pages": res.ocr_pages,
                    "leak_scan_passed": len(leaks) == 0,
                    "residual_leaks_count": len(leaks),
                }
            )

        agg_src_digest = "".join(str(r["source_sha256"]) for r in batch_records).encode("utf-8")
        agg_out_digest = "".join(str(r["output_sha256"]) for r in batch_records).encode("utf-8")
        shared_mapping = session.build_mapping_table(
            f"批量任务（共 {len(batch_records)} 份文件）",
            sha256_bytes(agg_src_digest),
        )
        if opts.reversible and opts.strategy == RedactionStrategy.PLACEHOLDER:
            zf.writestr(
                "mapping.json",
                shared_mapping.model_dump_json(indent=2).encode("utf-8"),
            )

        if opts.generate_report:
            report = build_audit_report(
                source_filename=f"批量任务（共 {len(batch_records)} 份文件）",
                source_bytes=agg_src_digest,
                output_filename="批量脱敏交付包.zip",
                output_bytes=agg_out_digest,
                total_hits=session.total_hits,
                unique_entities=len(shared_mapping.entries),
                ocr_pages=total_ocr_pages,
                options=opts,
                category_counts=session.get_category_counts(),
                mapping=shared_mapping,
                leak_scan_passed=(total_leaks == 0),
                residual_leaks_count=total_leaks,
                batch_files=batch_records,
            )
            report.source_size_bytes = total_src_bytes
            report.output_size_bytes = total_out_bytes
            zf.writestr(
                "audit_report.json",
                report.model_dump_json(indent=2).encode("utf-8"),
            )
            zf.writestr(
                "脱敏合规报告.html",
                render_audit_html(report).encode("utf-8"),
            )

    zip_name = f"批量脱敏交付包_{len(batch_records)}份.zip"
    return Response(
        content=zip_buf.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": _content_disposition_attachment(zip_name),
            "X-Total-Hits": str(session.total_hits),
            "X-Unique-Entities": str(len(shared_mapping.entries)),
            "X-OCR-Pages": str(total_ocr_pages),
            "X-Leak-Scan-Passed": "true" if total_leaks == 0 else "false",
        },
    )


_JOBS: Dict[str, Dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()
_MAX_JOBS = 10


def _update_job(job_id: str, **fields: Any) -> None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is not None:
            job.update(fields)


def _prune_old_jobs() -> None:
    with _JOBS_LOCK:
        while len(_JOBS) > _MAX_JOBS:
            oldest = next(iter(_JOBS))
            _JOBS.pop(oldest, None)


class _JobCancelledError(Exception):
    """Raised internally when a user requests cooperative job cancellation."""


_CANCEL_EVENTS: Dict[str, threading.Event] = {}


def _is_cancelled(job_id: str) -> bool:
    ev = _CANCEL_EVENTS.get(job_id)
    return ev is not None and ev.is_set()


def _check_cancelled(job_id: str) -> None:
    if _is_cancelled(job_id):
        raise _JobCancelledError("任务已取消。")


def _run_redact_job(job_id: str, file_items: List[tuple[str, bytes]], opts: RedactionOptions) -> None:
    from desensitizer.engine.redactor import RedactionSession
    from desensitizer.engine.report import (
        build_audit_report,
        render_audit_html,
        scan_output_for_leaks,
        sha256_bytes,
    )
    from desensitizer.parsers import redact_file

    total = len(file_items)
    try:
        if total == 1:
            fname, data = file_items[0]
            _update_job(job_id, progress=10, stage=f"正在脱敏：{fname}")

            def _single_redact_cb(cur: int, tot: int, label: str) -> None:
                _check_cancelled(job_id)
                pct = 10 + int((cur / max(tot, 1)) * 62)
                _update_job(job_id, progress=pct, stage=f"正在脱敏 {fname} · {label}")

            _check_cancelled(job_id)
            res = redact_file(data, fname, opts, progress_cb=_single_redact_cb)
            _check_cancelled(job_id)
            _update_job(job_id, progress=75, stage="正在执行导出前二次复扫…")
            leaks = scan_output_for_leaks(res.output_bytes, res.output_filename, res.mapping)
            leak_ok = len(leaks) == 0

            zip_buf = io.BytesIO()
            with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(res.output_filename, res.output_bytes)
                if res.extra_text is not None and res.extra_text_filename:
                    zf.writestr(res.extra_text_filename, res.extra_text.encode("utf-8"))
                if opts.reversible and opts.strategy == RedactionStrategy.PLACEHOLDER and res.mapping is not None:
                    zf.writestr("mapping.json", res.mapping.model_dump_json(indent=2).encode("utf-8"))
                if opts.generate_report:
                    report = build_audit_report(
                        source_filename=fname,
                        source_bytes=data,
                        output_filename=res.output_filename,
                        output_bytes=res.output_bytes,
                        total_hits=res.total_hits,
                        unique_entities=res.unique_entities,
                        ocr_pages=res.ocr_pages,
                        options=opts,
                        category_counts=res.category_counts,
                        mapping=res.mapping,
                        placeholders=res.placeholders,
                        leak_scan_passed=leak_ok,
                        residual_leaks_count=len(leaks),
                    )
                    zf.writestr("audit_report.json", report.model_dump_json(indent=2).encode("utf-8"))
                    zf.writestr("脱敏合规报告.html", render_audit_html(report).encode("utf-8"))

            zip_name = f"{Path(fname).stem}_脱敏交付包.zip"
            _update_job(
                job_id,
                status="done",
                progress=100,
                stage="处理完成，正在下载…",
                completed_files=1,
                total_hits=res.total_hits,
                leak_scan_passed=leak_ok,
                zip_bytes=zip_buf.getvalue(),
                zip_filename=zip_name,
            )
            return

        doc_payloads = [data for fname, data in file_items if Path(fname).suffix.lower() == ".doc"]
        if len(doc_payloads) >= 2:
            from desensitizer.parsers.doc_conv import convert_docs_batch

            _update_job(job_id, progress=4, stage=f"正在批量转换 {len(doc_payloads)} 份老版 .doc（单次会话加速）…")
            convert_docs_batch(doc_payloads)
            _check_cancelled(job_id)

        session = RedactionSession(strategy=opts.strategy)
        used_names: set[str] = set()
        batch_records: List[Dict[str, object]] = []
        skipped_files: List[Dict[str, str]] = []
        total_src_bytes = 0
        total_out_bytes = 0
        total_ocr_pages = 0
        total_leaks = 0

        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for idx, (fname, data) in enumerate(file_items, start=1):
                _check_cancelled(job_id)
                base_pct = int(((idx - 1) / total) * 85) + 5
                span_pct = max(1, int(85 / total))
                _update_job(job_id, progress=base_pct, stage=f"正在脱敏第 {idx}/{total} 份：{fname}", completed_files=idx - 1)

                def _batch_redact_cb(cur: int, tot: int, label: str, _b=base_pct, _s=span_pct, _i=idx, _fn=fname) -> None:
                    _check_cancelled(job_id)
                    pct = _b + int((cur / max(tot, 1)) * _s)
                    _update_job(job_id, progress=min(pct, 90), stage=f"正在脱敏第 {_i}/{total} 份：{_fn} · {label}")

                try:
                    res = redact_file(data, fname, opts, session=session, progress_cb=_batch_redact_cb)
                except _JobCancelledError:
                    raise
                except Exception as file_exc:
                    skipped_files.append({"filename": fname, "reason": str(file_exc)})
                    _update_job(job_id, skipped_files=list(skipped_files))
                    continue

                out_name = _dedupe_zip_name(res.output_filename, used_names)
                zf.writestr(out_name, res.output_bytes)
                if res.extra_text is not None and res.extra_text_filename:
                    extra_name = _dedupe_zip_name(res.extra_text_filename, used_names)
                    zf.writestr(extra_name, res.extra_text.encode("utf-8"))

                leaks = scan_output_for_leaks(res.output_bytes, out_name, res.mapping)
                total_leaks += len(leaks)
                total_src_bytes += len(data)
                total_out_bytes += len(res.output_bytes)
                total_ocr_pages += res.ocr_pages
                batch_records.append(
                    {
                        "source": fname,
                        "source_sha256": sha256_bytes(data),
                        "output": out_name,
                        "output_sha256": sha256_bytes(res.output_bytes),
                        "hits": res.total_hits,
                        "ocr_pages": res.ocr_pages,
                        "leak_scan_passed": len(leaks) == 0,
                        "residual_leaks_count": len(leaks),
                    }
                )

            if not batch_records:
                reasons = "；".join(f"{s['filename']}: {s['reason']}" for s in skipped_files)
                raise ValueError(f"所有文件均处理失败：{reasons}")

            _check_cancelled(job_id)

            _update_job(job_id, progress=92, stage="正在打包总映射表与合规报告…", completed_files=total)
            agg_src = "".join(str(r["source_sha256"]) for r in batch_records).encode("utf-8")
            agg_out = "".join(str(r["output_sha256"]) for r in batch_records).encode("utf-8")
            shared_mapping = session.build_mapping_table(
                f"批量任务（共 {len(batch_records)} 份文件）",
                sha256_bytes(agg_src),
            )
            if opts.reversible and opts.strategy == RedactionStrategy.PLACEHOLDER:
                zf.writestr("mapping.json", shared_mapping.model_dump_json(indent=2).encode("utf-8"))
            if opts.generate_report:
                report = build_audit_report(
                    source_filename=f"批量任务（共 {len(batch_records)} 份文件）",
                    source_bytes=agg_src,
                    output_filename="批量脱敏交付包.zip",
                    output_bytes=agg_out,
                    total_hits=session.total_hits,
                    unique_entities=len(shared_mapping.entries),
                    ocr_pages=total_ocr_pages,
                    options=opts,
                    category_counts=session.get_category_counts(),
                    mapping=shared_mapping,
                    leak_scan_passed=(total_leaks == 0),
                    residual_leaks_count=total_leaks,
                    batch_files=batch_records,
                )
                report.source_size_bytes = total_src_bytes
                report.output_size_bytes = total_out_bytes
                zf.writestr("audit_report.json", report.model_dump_json(indent=2).encode("utf-8"))
                zf.writestr("脱敏合规报告.html", render_audit_html(report).encode("utf-8"))

        _update_job(
            job_id,
            status="done",
            progress=100,
            stage="处理完成，正在下载…",
            completed_files=len(batch_records),
            skipped_files=skipped_files,
            total_hits=session.total_hits,
            leak_scan_passed=(total_leaks == 0),
            zip_bytes=zip_buf.getvalue(),
            zip_filename=f"批量脱敏交付包_{len(batch_records)}份.zip",
        )
    except _JobCancelledError:
        _update_job(job_id, status="cancelled", stage="任务已取消", error="用户已取消任务。")
    except Exception as exc:
        _update_job(job_id, status="error", progress=100, stage="处理失败", error=str(exc))
    finally:
        _CANCEL_EVENTS.pop(job_id, None)


def _run_analyze_job(job_id: str, file_items: List[tuple[str, bytes]], opts: RedactionOptions) -> None:
    from desensitizer.engine.redactor import RedactionSession
    from desensitizer.parsers import analyze_file

    total = len(file_items)
    try:
        if total == 1:
            fname, data = file_items[0]
            _update_job(job_id, progress=10, stage=f"正在本地解析扫描：{fname}")

            def _single_analyze_cb(cur: int, tot: int, label: str) -> None:
                _check_cancelled(job_id)
                pct = 10 + int((cur / max(tot, 1)) * 84)
                _update_job(job_id, progress=pct, stage=f"正在扫描 {fname} · {label}")

            _check_cancelled(job_id)
            res = analyze_file(data, fname, opts, progress_cb=_single_analyze_cb)
            _check_cancelled(job_id)
            payload = AnalyzeResponse(
                filename=fname,
                file_type=res.file_type,
                file_size=len(data),
                total_hits=res.total_hits,
                unique_count=res.unique_count,
                ocr_pages=res.ocr_pages,
                category_counts=res.category_counts,
                entities=res.entities,
                preview_snippet=res.preview_snippet,
            ).model_dump()
            _update_job(
                job_id,
                status="done",
                progress=100,
                stage="扫描完成",
                completed_files=1,
                total_hits=res.total_hits,
                result=payload,
            )
            return

        doc_payloads = [data for fname, data in file_items if Path(fname).suffix.lower() == ".doc"]
        if len(doc_payloads) >= 2:
            from desensitizer.parsers.doc_conv import convert_docs_batch

            _update_job(job_id, progress=4, stage=f"正在批量转换 {len(doc_payloads)} 份老版 .doc（单次会话加速）…")
            convert_docs_batch(doc_payloads)
            _check_cancelled(job_id)

        session = RedactionSession(strategy=opts.strategy)
        summaries: List[BatchFileSummary] = []
        skipped_files: List[Dict[str, str]] = []
        snippets: List[str] = []
        ocr_pages = 0

        for idx, (fname, data) in enumerate(file_items, start=1):
            _check_cancelled(job_id)
            base_pct = int(((idx - 1) / total) * 85) + 5
            span_pct = max(1, int(85 / total))
            _update_job(
                job_id,
                progress=base_pct,
                stage=f"正在扫描第 {idx}/{total} 份：{fname}",
                completed_files=idx - 1,
            )

            def _batch_analyze_cb(cur: int, tot: int, label: str, _b=base_pct, _s=span_pct, _i=idx, _fn=fname) -> None:
                _check_cancelled(job_id)
                pct = _b + int((cur / max(tot, 1)) * _s)
                _update_job(job_id, progress=min(pct, 92), stage=f"正在扫描第 {_i}/{total} 份：{_fn} · {label}")

            try:
                res = analyze_file(data, fname, opts, session=session, progress_cb=_batch_analyze_cb)
            except _JobCancelledError:
                raise
            except Exception as file_exc:
                skipped_files.append({"filename": fname, "reason": str(file_exc)})
                _update_job(job_id, skipped_files=list(skipped_files))
                continue

            ocr_pages += res.ocr_pages
            summaries.append(
                BatchFileSummary(
                    filename=fname,
                    file_type=res.file_type,
                    file_size=len(data),
                    total_hits=res.total_hits,
                    ocr_pages=res.ocr_pages,
                )
            )
            if res.preview_snippet and len("\n".join(snippets)) < 1200:
                snippets.append(f"=== {fname} ===\n{res.preview_snippet[:350]}")

        if not summaries:
            reasons = "；".join(f"{s['filename']}: {s['reason']}" for s in skipped_files)
            raise ValueError(f"所有文件均扫描失败：{reasons}")

        _check_cancelled(job_id)
        _update_job(job_id, progress=94, stage="正在汇总去重命中清单…", completed_files=len(summaries))
        groups = session.get_entity_groups()
        payload = BatchAnalyzeResponse(
            file_count=len(summaries),
            total_hits=session.total_hits,
            unique_count=len(groups),
            ocr_pages=ocr_pages,
            files=summaries,
            category_counts=session.get_category_counts(),
            entities=groups,
            preview_snippet="\n\n".join(snippets)[:1200],
        ).model_dump()
        _update_job(
            job_id,
            status="done",
            progress=100,
            stage="扫描完成",
            completed_files=len(summaries),
            skipped_files=skipped_files,
            total_hits=session.total_hits,
            result=payload,
        )
    except _JobCancelledError:
        _update_job(job_id, status="cancelled", stage="扫描已取消", error="用户已取消扫描。")
    except Exception as exc:
        _update_job(job_id, status="error", progress=100, stage="扫描失败", error=str(exc))
    finally:
        _CANCEL_EVENTS.pop(job_id, None)


@app.post("/api/jobs/analyze")
async def api_jobs_analyze(
    files: List[UploadFile] = File(...),
    options: str = Form(default="{}"),
) -> dict:
    if not files:
        raise HTTPException(status_code=400, detail="请至少上传一个文件。")
    opts = _parse_options(options)
    file_items: List[tuple[str, bytes]] = []
    for uf in files:
        fname = uf.filename or "document.txt"
        data = await uf.read()
        if not data:
            raise HTTPException(status_code=400, detail=f"文件为空：{fname}")
        file_items.append((fname, data))

    job_id = uuid.uuid4().hex
    _CANCEL_EVENTS[job_id] = threading.Event()
    with _JOBS_LOCK:
        _JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "progress": 5,
            "stage": "任务已创建，正在准备扫描…",
            "completed_files": 0,
            "total_files": len(file_items),
            "skipped_files": [],
            "total_hits": 0,
            "leak_scan_passed": True,
            "zip_bytes": None,
            "zip_filename": "",
            "result": None,
            "error": None,
        }
    _prune_old_jobs()

    threading.Thread(
        target=_run_analyze_job,
        args=(job_id, file_items, opts),
        daemon=True,
    ).start()
    return {"job_id": job_id, "total_files": len(file_items)}


@app.post("/api/jobs/redact")
async def api_jobs_redact(
    files: List[UploadFile] = File(...),
    options: str = Form(default="{}"),
) -> dict:
    if not files:
        raise HTTPException(status_code=400, detail="请至少上传一个文件。")
    opts = _parse_options(options)
    file_items: List[tuple[str, bytes]] = []
    for uf in files:
        fname = uf.filename or "document.txt"
        data = await uf.read()
        if not data:
            raise HTTPException(status_code=400, detail=f"文件为空：{fname}")
        file_items.append((fname, data))

    job_id = uuid.uuid4().hex
    _CANCEL_EVENTS[job_id] = threading.Event()
    with _JOBS_LOCK:
        _JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "progress": 2,
            "stage": "任务已创建，正在准备…",
            "completed_files": 0,
            "total_files": len(file_items),
            "skipped_files": [],
            "total_hits": 0,
            "leak_scan_passed": True,
            "zip_bytes": None,
            "zip_filename": "脱敏交付包.zip",
            "error": None,
        }
    _prune_old_jobs()

    threading.Thread(
        target=_run_redact_job,
        args=(job_id, file_items, opts),
        daemon=True,
    ).start()
    return {"job_id": job_id, "total_files": len(file_items)}


@app.post("/api/jobs/{job_id}/cancel")
def api_job_cancel(job_id: str) -> dict:
    ev = _CANCEL_EVENTS.get(job_id)
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="任务不存在或已过期。")
        if job["status"] != "running":
            return {"job_id": job_id, "status": job["status"]}
        if ev is not None:
            ev.set()
        job["stage"] = "正在取消任务…"
    return {"job_id": job_id, "status": "cancelling"}


@app.get("/api/jobs/{job_id}")
def api_job_status(job_id: str) -> dict:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="任务不存在或已过期。")
        return {k: v for k, v in job.items() if k not in ("zip_bytes", "result")}


@app.get("/api/jobs/{job_id}/result")
def api_job_result(job_id: str) -> dict:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="任务不存在或已过期。")
        if job["status"] != "done" or job.get("result") is None:
            raise HTTPException(status_code=409, detail=job.get("error") or "扫描尚未完成。")
        return job["result"]


@app.get("/api/jobs/{job_id}/download")
def api_job_download(job_id: str) -> Response:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="任务不存在或已过期。")
        if job["status"] != "done" or job["zip_bytes"] is None:
            raise HTTPException(status_code=409, detail=job.get("error") or "任务尚未完成。")
        zip_bytes = job["zip_bytes"]
        zip_name = job["zip_filename"]
        hits = job["total_hits"]
        leak_ok = job["leak_scan_passed"]

    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": _content_disposition_attachment(zip_name),
            "X-Total-Hits": str(hits),
            "X-Leak-Scan-Passed": "true" if leak_ok else "false",
        },
    )


@app.post("/api/restore/text", response_model=RestoreTextResponse)
def api_restore_text(payload: RestoreTextRequest) -> RestoreTextResponse:
    from desensitizer.engine.redactor import restore_text

    restored, count = restore_text(payload.text, payload.mapping)
    return RestoreTextResponse(restored_text=restored, replacements_count=count)


@app.post("/api/restore/file")
async def api_restore_file(
    file: UploadFile = File(...),
    mapping_file: UploadFile = File(...),
) -> Response:
    from desensitizer.parsers import restore_file

    filename = file.filename or "document.txt"
    data = await file.read()
    mapping_bytes = await mapping_file.read()
    if not data or not mapping_bytes:
        raise HTTPException(status_code=400, detail="待还原文件或映射表为空。")
    try:
        mapping = MappingTable.model_validate_json(mapping_bytes.decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"mapping.json 格式无效：{exc}") from exc

    try:
        out_bytes, out_name, media_type, count = restore_file(data, filename, mapping)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"文件还原失败：{exc}") from exc

    return Response(
        content=out_bytes,
        media_type=media_type,
        headers={
            "Content-Disposition": _content_disposition_attachment(out_name),
            "X-Replacements-Count": str(count),
        },
    )


_web_dir = get_web_dir()
if _web_dir.exists():
    app.mount("/static", StaticFiles(directory=str(_web_dir)), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(_web_dir / "index.html")
