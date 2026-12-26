"""Hard verification gate (poteto-vibe-dev Stage 2).

Exit codes:
  0 = all checks passed
  2 = hard gate violation (structured JSON printed to stdout)
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import zipfile
from typing import Any, Dict, List

from docx import Document
from lxml import etree

from desensitizer.engine.redactor import restore_text
from desensitizer.engine.report import build_audit_report, render_audit_html
from desensitizer.models import PresetMode, RedactionOptions
from desensitizer.parsers.docx_proc import redact_docx
from desensitizer.parsers.text_proc import redact_text_file

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

# Synthetic bilingual A-share + HKEX prospectus fixture
_PROSPECTUS_SECRETS = [
    "北京星辰科技有限公司",
    "星辰科技",
    "Starlight Holdings Limited",
    "Starlight",
    "A123456(7)",
    "H01234567",
    "11010519491231002X",
    "91110108MA01ABCD23",
    "6222021001123456789",
    "(2025)京0105民初1234号",
    "HCA 1234/2025",
    "ZL202410123456.7",
    "2024SR0123456",
    "京(2024)朝阳区不动产权第0012345号",
    "张三",
    "CHAN Tai Man",
]

_PROSPECTUS_WHITELIST = [
    "中国证监会",
    "香港联合交易所有限公司",
    "The Stock Exchange of Hong Kong Limited",
    "Securities and Futures Commission",
]

_SAMPLE_PROSPECTUS_TEXT = """招股说明书（申报稿）

释义：
星辰科技 指 北京星辰科技有限公司
Starlight means Starlight Holdings Limited

一、发行人基本情况
北京星辰科技有限公司（以下简称“星辰科技”）拟申请在深圳证券交易所创业板上市，同时其控股股东 Starlight Holdings Limited ("Starlight" or the "Company") 亦拟向香港联合交易所有限公司（The Stock Exchange of Hong Kong Limited）递交申请。
本招股书遵循中国证监会及 Securities and Futures Commission 的相关指引。

统一社会信用代码：91110108MA01ABCD23
执行董事：张三，身份证号：11010519491231002X
独立非执行董事：Mr. CHAN Tai Man，HKID: A123456(7)，回乡证：H01234567
收款银行账号：6222021001123456789

二、重大诉讼与核心资产
星辰科技与 Starlight 曾涉及 (2025)京0105民初1234号 案件及 HCA 1234/2025 诉讼。
星辰科技拥有专利 ZL202410123456.7、软著 2024SR0123456 及京(2024)朝阳区不动产权第0012345号房产。
"""


def _build_deep_docx_bytes() -> bytes:
    """Build a synthetic .docx containing comments, footnotes, and a textbox."""
    doc = Document()
    doc.add_paragraph("北京星辰科技有限公司（以下简称“星辰科技”）招股说明书批注测试。")

    # Add VML textbox in body XML
    tbx_xml = f"""
    <w:p xmlns:w="{_W_NS}" xmlns:v="urn:schemas-microsoft-com:vml">
      <w:r>
        <w:pict>
          <v:shape>
            <v:textbox>
              <w:txbxContent>
                <w:p><w:r><w:t>文本框秘密：星辰科技 专利 ZL202410123456.7</w:t></w:r></w:p>
              </w:txbxContent>
            </v:textbox>
          </v:shape>
        </w:pict>
      </w:r>
    </w:p>
    """
    doc.element.body.append(etree.fromstring(tbx_xml))

    buf = io.BytesIO()
    doc.save(buf)

    # Inject word/comments.xml and word/footnotes.xml into the .docx ZIP package
    comments_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
    <w:comments xmlns:w="{_W_NS}">
      <w:comment w:id="0" w:author="Partner">
        <w:p><w:r><w:t>批注提醒：请核实星辰科技与 Mr. CHAN Tai Man 的关联交易。</w:t></w:r></w:p>
      </w:comment>
    </w:comments>
    """.encode("utf-8")

    footnotes_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
    <w:footnotes xmlns:w="{_W_NS}">
      <w:footnote w:id="1">
        <w:p><w:r><w:t>脚注：案号 HCA 1234/2025 已由北京星辰科技有限公司披露。</w:t></w:r></w:p>
      </w:footnote>
    </w:footnotes>
    """.encode("utf-8")

    out_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(buf.getvalue()), "r") as zin, zipfile.ZipFile(
        out_buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                ct = data.decode("utf-8")
                overrides = (
                    '<Override PartName="/word/comments.xml" '
                    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>'
                    '<Override PartName="/word/footnotes.xml" '
                    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>'
                )
                ct = ct.replace("</Types>", overrides + "</Types>")
                data = ct.encode("utf-8")
            elif item.filename == "word/_rels/document.xml.rels":
                rels = data.decode("utf-8")
                extra = (
                    '<Relationship Id="rId901" '
                    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" '
                    'Target="comments.xml"/>'
                    '<Relationship Id="rId902" '
                    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" '
                    'Target="footnotes.xml"/>'
                )
                rels = rels.replace("</Relationships>", extra + "</Relationships>")
                data = rels.encode("utf-8")
            zout.writestr(item, data)
        zout.writestr("word/comments.xml", comments_xml)
        zout.writestr("word/footnotes.xml", footnotes_xml)

    return out_buf.getvalue()


def run_gate(stage: str = "all") -> Dict[str, Any]:
    violations: List[Dict[str, str]] = []
    opts = RedactionOptions(preset=PresetMode.IPO_PROSPECTUS)

    # 1. Text prospectus leaks + whitelist + round-trip + audit report
    if stage in ("all", "prospectus"):
        res = redact_text_file(
            _SAMPLE_PROSPECTUS_TEXT.encode("utf-8"),
            "招股书.txt",
            opts,
        )
        redacted_text = res.output_bytes.decode("utf-8")

        for secret in _PROSPECTUS_SECRETS:
            if secret in redacted_text:
                violations.append(
                    {"check": "prospectus_secret_leak", "field": "text", "value": secret}
                )
        for keep in _PROSPECTUS_WHITELIST:
            if keep not in redacted_text:
                violations.append(
                    {"check": "whitelist_over_redacted", "field": "text", "value": keep}
                )

        if res.mapping is None:
            violations.append({"check": "mapping_missing", "field": "mapping", "value": "None"})
        else:
            restored, _ = restore_text(redacted_text, res.mapping)
            if restored != _SAMPLE_PROSPECTUS_TEXT:
                violations.append(
                    {"check": "roundtrip_mismatch", "field": "restore_text", "value": "diff"}
                )

            report = build_audit_report(
                source_filename="招股书.txt",
                source_bytes=_SAMPLE_PROSPECTUS_TEXT.encode("utf-8"),
                output_filename=res.output_filename,
                output_bytes=res.output_bytes,
                total_hits=res.total_hits,
                unique_entities=res.unique_entities,
                ocr_pages=res.ocr_pages,
                options=opts,
                category_counts=res.category_counts,
                mapping=res.mapping,
            )
            html_report = render_audit_html(report)
            for secret in _PROSPECTUS_SECRETS:
                if secret in html_report:
                    violations.append(
                        {"check": "report_plaintext_leak", "field": "html", "value": secret}
                    )

    # 2. Word deep XML regions (comments, footnotes, textboxes)
    if stage in ("all", "docx_deep"):
        raw_docx = _build_deep_docx_bytes()
        dres = redact_docx(raw_docx, "招股书底稿.docx", opts)
        with zipfile.ZipFile(io.BytesIO(dres.output_bytes), "r") as zf:
            for part_name, forbidden in (
                ("word/document.xml", ["北京星辰科技有限公司", "星辰科技", "ZL202410123456.7"]),
                ("word/comments.xml", ["星辰科技", "CHAN Tai Man"]),
                ("word/footnotes.xml", ["HCA 1234/2025", "北京星辰科技有限公司"]),
            ):
                if part_name not in zf.namelist():
                    violations.append(
                        {"check": "docx_part_missing", "field": part_name, "value": "missing"}
                    )
                    continue
                xml_text = zf.read(part_name).decode("utf-8")
                for secret in forbidden:
                    if secret in xml_text:
                        violations.append(
                            {
                                "check": "docx_deep_secret_leak",
                                "field": part_name,
                                "value": secret,
                            }
                        )

    # 3. Traditional Chinese HKEX prospectus check
    if stage in ("all", "hkex_traditional"):
        tc_text = (
            "招股章程（申請版本）\n"
            "明德控股有限公司（以下簡稱「明德控股」）擬向香港聯合交易所有限公司申請上市，\n"
            "並遵守香港證券及期貨事務監察委員會的規定。\n"
            "獨立非執行董事：陳大文，HKID: B765432(1)，案號 HCA 987/2025。\n"
            "銀行帳號：6222021001999888777，聯繫人：明德控股。\n"
        )
        tc_res = redact_text_file(tc_text.encode("utf-8"), "hkex_tc.txt", opts)
        tc_out = tc_res.output_bytes.decode("utf-8")
        for secret in ("明德控股有限公司", "明德控股", "B765432(1)", "HCA 987/2025", "6222021001999888777"):
            if secret in tc_out:
                violations.append(
                    {"check": "hkex_tc_secret_leak", "field": "text", "value": secret}
                )
        for keep in ("香港聯合交易所有限公司", "香港證券及期貨事務監察委員會"):
            if keep not in tc_out:
                violations.append(
                    {"check": "hkex_tc_whitelist_over_redacted", "field": "text", "value": keep}
                )

    # 4. Legal instrument (litigation / arbitration / notarial) check
    if stage in ("all", "legal_instrument"):
        li_opts = RedactionOptions(preset=PresetMode.LEGAL_INSTRUMENT)
        li_text = (
            "北京市朝阳区人民法院\n"
            "民事判决书\n"
            "(2025)京0105民初1234号\n"
            "原告：张三，男，身份证号：11010519491231002X。\n"
            "被告：北京星辰科技有限公司，统一社会信用代码：91110108MA01ABCD23。\n"
            "委托诉讼代理人：李四，上海远景律师事务所律师，执业证号：13101202010123456。\n"
            "涉案车辆车牌：京A·12345，相关仲裁案号：〔2024〕中国贸仲京裁字第0567号，\n"
            "另一案件提交北京仲裁委员会及中国国际经济贸易仲裁委员会审理，公证号：(2025)京长安内经证字第1234号。\n"
            "审判长：王五  审判员：赵六  书记员：孙七\n"
        )
        li_res = redact_text_file(li_text.encode("utf-8"), "judgment.txt", li_opts)
        li_out = li_res.output_bytes.decode("utf-8")
        for secret in (
            "(2025)京0105民初1234号",
            "〔2024〕中国贸仲京裁字第0567号",
            "(2025)京长安内经证字第1234号",
            "张三",
            "李四",
            "王五",
            "赵六",
            "孙七",
            "11010519491231002X",
            "13101202010123456",
            "京A·12345",
            "北京星辰科技有限公司",
            "上海远景律师事务所",
        ):
            if secret in li_out:
                violations.append(
                    {"check": "legal_instrument_secret_leak", "field": "text", "value": secret}
                )
        for keep in ("北京市朝阳区人民法院", "北京仲裁委员会", "中国国际经济贸易仲裁委员会"):
            if keep not in li_out:
                violations.append(
                    {"check": "legal_instrument_whitelist_over_redacted", "field": "text", "value": keep}
                )

    # 5. Batch shared session + PPTX + Metadata stripping + Leak scan
    if stage in ("all", "batch_pptx_meta"):
        from pptx import Presentation
        from pptx.util import Inches
        from desensitizer.engine.redactor import RedactionSession
        from desensitizer.engine.report import scan_output_for_leaks
        from desensitizer.parsers.pptx_proc import redact_pptx

        prs = Presentation()
        prs.core_properties.author = "保密律师张三"
        prs.core_properties.title = "北京星辰科技有限公司路演材料"
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        tb = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(2))
        tb.text_frame.text = "项目方：北京星辰科技有限公司，电话：13800138000"
        slide.notes_slide.notes_text_frame.text = "备注：Starlight Holdings Limited"
        pbuf = io.BytesIO()
        prs.save(pbuf)

        shared_sess = RedactionSession()
        r1 = redact_text_file("甲方：北京星辰科技有限公司".encode("utf-8"), "a.txt", opts, session=shared_sess)
        r2 = redact_pptx(pbuf.getvalue(), "b.pptx", opts, session=shared_sess)

        # Shared placeholder consistency
        if "[公司A]" not in r1.output_bytes.decode("utf-8"):
            violations.append({"check": "batch_shared_placeholder", "field": "a.txt", "value": "missing [公司A]"})
        prs_out = Presentation(io.BytesIO(r2.output_bytes))
        if prs_out.core_properties.author or prs_out.core_properties.title:
            violations.append({"check": "pptx_metadata_not_stripped", "field": "core_properties", "value": prs_out.core_properties.author})

        leaks = scan_output_for_leaks(r2.output_bytes, r2.output_filename, r2.mapping)
        for lk in leaks:
            violations.append({"check": "pptx_leak_scan", "field": "b.pptx", "value": lk})

    # 6. Word Track Changes (w:ins/w:del) + Delivery mask strategy + Red stamp masking
    if stage in ("all", "track_mask_stamp"):
        from PIL import Image, ImageDraw
        from desensitizer.models import RedactionStrategy
        from desensitizer.parsers.ocr_proc import detect_red_stamp_bboxes

        # 6a. Track changes
        tdoc = Document()
        tp = tdoc.add_paragraph("正文：")
        tp._element.append(
            etree.fromstring(
                f'<w:ins xmlns:w="{_W_NS}" w:id="1" w:author="Lawyer"><w:r><w:t>北京星辰科技有限公司</w:t></w:r></w:ins>'
            )
        )
        tp._element.append(
            etree.fromstring(
                f'<w:del xmlns:w="{_W_NS}" w:id="2" w:author="Lawyer"><w:r><w:delText>13800138000</w:delText></w:r></w:del>'
            )
        )
        tbuf = io.BytesIO()
        tdoc.save(tbuf)
        tres = redact_docx(tbuf.getvalue(), "track.docx", opts)
        with zipfile.ZipFile(io.BytesIO(tres.output_bytes), "r") as zf:
            txml = zf.read("word/document.xml").decode("utf-8")
        if "北京星辰科技有限公司" in txml or "13800138000" in txml:
            violations.append({"check": "docx_track_changes_leak", "field": "w:ins/w:del", "value": "leaked"})

        # 6b. Delivery mask strategy
        mask_opts = RedactionOptions(strategy=RedactionStrategy.DELIVERY_MASK)
        mres = redact_text_file(
            "法定代表人：张三，电话：13800138000，公司：北京星辰科技有限公司".encode("utf-8"),
            "mask.txt",
            mask_opts,
        )
        mout = mres.output_bytes.decode("utf-8")
        if "张三" in mout or "13800138000" in mout or "北京星辰科技有限公司" in mout:
            violations.append({"check": "delivery_mask_leak", "field": "mask.txt", "value": mout})
        if "张某" not in mout or "138****8000" not in mout or "某有限公司" not in mout:
            violations.append({"check": "delivery_mask_format", "field": "mask.txt", "value": mout})

        # 6c. Red stamp detection
        simg = Image.new("RGB", (400, 300), color=(255, 255, 255))
        sdraw = ImageDraw.Draw(simg)
        sdraw.ellipse((200, 120, 330, 250), outline=(220, 25, 25), width=8)
        sdraw.rectangle((245, 170, 285, 200), fill=(220, 25, 25))
        sbuf = io.BytesIO()
        simg.save(sbuf, format="PNG")
        sboxes = detect_red_stamp_bboxes(sbuf.getvalue())
        if not sboxes:
            violations.append({"check": "red_stamp_not_detected", "field": "png", "value": "0 boxes"})

    return {
        "stage": stage,
        "status": "pass" if not violations else "fail",
        "violation_count": len(violations),
        "violations": violations,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Hard compliance verification gate")
    parser.add_argument(
        "--stage",
        choices=("all", "prospectus", "docx_deep", "hkex_traditional", "legal_instrument", "batch_pptx_meta", "track_mask_stamp"),
        default="all",
    )
    args = parser.parse_args()
    result = run_gate(args.stage)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result["violation_count"] == 0 else 2)


if __name__ == "__main__":
    main()
