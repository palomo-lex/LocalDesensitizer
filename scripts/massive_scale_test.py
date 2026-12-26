"""Massive-scale offline stress test across ALL formats, presets, strategies, and safeguards.

Workloads:
  1. 1,000 legal documents (.txt): 700 contracts/charters + 300 litigation/arbitration/notarial
     - 800 PLACEHOLDER (0 leaks, whitelist intact, 100% lossless round-trip)
     - 200 DELIVERY_MASK (0 leaks, valid masks)
  2. 20 mixed-format batch packages (100 files: .txt/.docx/.xlsx/.pptx/.pdf) with shared session
  3. 1 mega 500-page-equivalent IPO prospectus (.docx):
     5,000 paragraphs + 80 tables + 80 comments + 80 footnotes + 50 Track Changes + 30 textboxes
  4. 1 mega 200-page bilingual IPO prospectus (.pdf): true text-stream redaction + metadata strip
  5. 1 mega 10,000-row shareholder/financial register (.xlsx): formula preservation + metadata strip
  6. 1 mega 100-slide pitch deck (.pptx): cross-run text + tables + notes + metadata strip + restore
  7. 20 real OCR + red-stamp images (.png): 10 text OCR + 10 stamped (100% red-pixel masking)
"""

from __future__ import annotations

import io
import json
import random
import sys
import time
import zipfile
from typing import Any, Dict, List, Tuple

import numpy as np
import pymupdf as fitz
from docx import Document
from lxml import etree
from openpyxl import Workbook, load_workbook
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.util import Inches

from desensitizer.engine.redactor import RedactionSession, restore_text
from desensitizer.engine.report import scan_output_for_leaks
from desensitizer.models import PresetMode, RedactionOptions, RedactionStrategy
from desensitizer.parsers.base import find_windows_cjk_font
from desensitizer.parsers.docx_proc import redact_docx
from desensitizer.parsers.ocr_proc import redact_image
from desensitizer.parsers.pdf_proc import redact_pdf
from desensitizer.parsers.pptx_proc import redact_pptx, restore_pptx
from desensitizer.parsers.text_proc import redact_text_file
from desensitizer.parsers.xlsx_proc import redact_xlsx

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_ID_WEIGHTS = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
_ID_CHECK = "10X98765432"
_CITIES = ["北京", "上海", "深圳", "杭州", "苏州", "广州", "成都", "南京", "武汉", "厦门"]
_BRANDS = [
    "星辰", "远景", "华云", "明德", "天枢", "海豚", "青岚", "盛科", "启航", "博雅",
    "智行", "瑞丰", "锦程", "恒源", "聚光", "新程", "致远", "辰光", "弘毅", "信达",
]
_SURNAMES = list("张王李赵陈刘杨黄周吴徐孙胡朱高林何郭马罗梁宋郑谢韩唐冯于董萧")
_GIVEN = ["明", "华", "伟", "芳", "磊", "静", "敏", "涛", "浩", "宇", "欣", "嘉", "杰", "婷", "峰", "晨"]
_CONTRACT_TYPES = [
    "股权转让协议", "增资扩股协议", "公司章程", "房屋租赁合同", "借款及担保合同",
    "劳动及竞业限制协议", "软件许可协议", "有限合伙协议", "股权激励计划", "股东会决议",
]
_PROVINCES = list("京沪粤苏浙鲁川渝闽鄂")


def _valid_id(rng: random.Random) -> str:
    area = rng.choice(["110105", "310115", "440305", "330106", "510107"])
    y, m, d, seq = rng.randint(1965, 2002), rng.randint(1, 12), rng.randint(1, 28), rng.randint(100, 999)
    body = f"{area}{y:04d}{m:02d}{d:02d}{seq:03d}"
    return body + _ID_CHECK[sum(int(body[i]) * _ID_WEIGHTS[i] for i in range(17)) % 11]


def _company(rng: random.Random, idx: int) -> str:
    return f"{rng.choice(_CITIES)}{rng.choice(_BRANDS)}{idx:04d}科技有限公司"


def _person(rng: random.Random) -> str:
    return rng.choice(_SURNAMES) + rng.choice(_GIVEN) + (rng.choice(_GIVEN) if rng.random() < 0.5 else "")


def run_1000_legal_docs() -> Dict[str, Any]:
    rng = random.Random(202612)
    t0 = time.perf_counter()
    total_hits = 0
    leaks = 0
    wl_errors = 0
    roundtrip_errors = 0
    mask_errors = 0

    for i in range(1000):
        co_a = _company(rng, i * 2 + 1)
        co_b = _company(rng, i * 2 + 2)
        p_a, p_b = _person(rng), _person(rng)
        id_a = _valid_id(rng)
        uscc = f"91110108MA01{i:04d}23"
        phone = f"138{rng.randint(10000000, 99999999)}"
        email = f"legal{i}@deal{i}.example.com"
        bank = f"6222021001{rng.randint(100000000, 999999999)}"
        is_litigation = i >= 700
        use_mask = i >= 800

        if is_litigation:
            case_no = f"(2025)京0105民初{1000 + i}号"
            arb_no = f"〔2024〕中国贸仲京裁字第{i:04d}号"
            bar_no = f"131012020101{i:05d}"
            plate = f"{rng.choice(_PROVINCES)}A·{10000 + i}"
            text = (
                f"北京市朝阳区人民法院\n民事判决书\n{case_no}\n"
                f"原告：{p_a}，身份证号：{id_a}。\n"
                f"被告：{co_a}，统一社会信用代码：{uscc}。\n"
                f"委托诉讼代理人：{p_b}，执业证号：{bar_no}，邮箱：{email}。\n"
                f"涉案车牌：{plate}，关联仲裁：{arb_no}，收款银行账号：{bank}。\n"
                f"本案亦抄送北京仲裁委员会与 {co_b}。\n"
            )
            secrets = [co_a, co_b, id_a, uscc, email, bank, case_no, arb_no, bar_no, plate]
            whitelist = ["北京市朝阳区人民法院", "北京仲裁委员会"]
            preset = PresetMode.LEGAL_INSTRUMENT
        else:
            ctype = _CONTRACT_TYPES[i % len(_CONTRACT_TYPES)]
            text = (
                f"{ctype}\n甲方：{co_a}\n统一社会信用代码：{uscc}\n法定代表人：{p_a}\n"
                f"身份证号：{id_a}\n联系电话：{phone}\n电子邮箱：{email}\n银行账号：{bank}\n"
                f"乙方：{co_b}\n联系人：{p_b}\n"
                f"报中国证监会及香港联合交易所有限公司备案。\n"
            )
            secrets = [co_a, co_b, id_a, uscc, phone, email, bank]
            whitelist = ["中国证监会", "香港联合交易所有限公司"]
            preset = PresetMode.IPO_PROSPECTUS

        strategy = RedactionStrategy.DELIVERY_MASK if use_mask else RedactionStrategy.PLACEHOLDER
        opts = RedactionOptions(preset=preset, strategy=strategy)
        res = redact_text_file(text.encode("utf-8"), f"doc_{i:04d}.txt", opts)
        out = res.output_bytes.decode("utf-8")
        total_hits += res.total_hits

        if any(s in out for s in secrets):
            leaks += 1
        if any(w not in out for w in whitelist):
            wl_errors += 1
        if use_mask:
            if "某有限公司" not in out:
                mask_errors += 1
        else:
            restored, _ = restore_text(out, res.mapping)  # type: ignore[arg-type]
            if restored != text:
                roundtrip_errors += 1

    elapsed = time.perf_counter() - t0
    return {
        "docs": 1000,
        "contracts": 700,
        "legal_instruments": 300,
        "placeholder_mode": 800,
        "delivery_mask_mode": 200,
        "total_hits": total_hits,
        "docs_with_leaks": leaks,
        "whitelist_errors": wl_errors,
        "roundtrip_errors": roundtrip_errors,
        "mask_errors": mask_errors,
        "seconds": round(elapsed, 3),
        "docs_per_sec": round(1000 / elapsed, 1),
    }


def run_20_mixed_batches() -> Dict[str, Any]:
    t0 = time.perf_counter()
    total_files = 0
    total_hits = 0
    total_leaks = 0
    consistency_errors = 0
    meta_errors = 0
    opts = RedactionOptions(preset=PresetMode.IPO_PROSPECTUS, strip_metadata=True)

    for b in range(20):
        co = f"北京盛科{b:03d}科技有限公司"
        sess = RedactionSession()

        # .txt
        r_txt = redact_text_file(f"合同：{co}，电话：1380013{b:04d}".encode("utf-8"), f"b{b}.txt", opts, session=sess)
        # .docx
        doc = Document()
        doc.core_properties.author = f"Lawyer{b}"
        doc.add_paragraph(f"章程：{co}")
        dbuf = io.BytesIO()
        doc.save(dbuf)
        r_docx = redact_docx(dbuf.getvalue(), f"b{b}.docx", opts, session=sess)
        # .xlsx
        wb = Workbook()
        wb.properties.creator = f"Analyst{b}"
        wb.active["A1"] = co
        xbuf = io.BytesIO()
        wb.save(xbuf)
        r_xlsx = redact_xlsx(xbuf.getvalue(), f"b{b}.xlsx", opts, session=sess)
        # .pptx
        prs = Presentation()
        prs.core_properties.author = f"Banker{b}"
        sl = prs.slides.add_slide(prs.slide_layouts[6])
        sl.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(1)).text_frame.text = co
        pbuf = io.BytesIO()
        prs.save(pbuf)
        r_pptx = redact_pptx(pbuf.getvalue(), f"b{b}.pptx", opts, session=sess)
        # .pdf
        pdf = fitz.open()
        pg = pdf.new_page()
        pg.insert_text((72, 72), f"Party: Starlight{b} Holdings Limited")
        pdf.set_metadata({"author": f"Counsel{b}"})
        pdf_raw = pdf.tobytes()
        pdf.close()
        r_pdf = redact_pdf(pdf_raw, f"b{b}.pdf", opts, session=sess)

        # Shared placeholder check
        co_ph = next(e.placeholder for e in r_txt.mapping.entries if e.original == co)  # type: ignore[union-attr]
        if co_ph not in r_txt.output_bytes.decode("utf-8"):
            consistency_errors += 1
        d_out = Document(io.BytesIO(r_docx.output_bytes))
        if co_ph not in d_out.paragraphs[0].text:
            consistency_errors += 1
        if d_out.core_properties.author:
            meta_errors += 1
        w_out = load_workbook(io.BytesIO(r_xlsx.output_bytes))
        if co_ph not in str(w_out.active["A1"].value):
            consistency_errors += 1
        if w_out.properties.creator:
            meta_errors += 1
        p_out = Presentation(io.BytesIO(r_pptx.output_bytes))
        if co_ph not in p_out.slides[0].shapes[0].text_frame.text:
            consistency_errors += 1
        if p_out.core_properties.author:
            meta_errors += 1
        pdf_out = fitz.open(stream=r_pdf.output_bytes, filetype="pdf")
        if (pdf_out.metadata or {}).get("author"):
            meta_errors += 1
        pdf_out.close()

        for res in (r_txt, r_docx, r_xlsx, r_pptx, r_pdf):
            total_files += 1
            total_hits += res.total_hits
            total_leaks += len(scan_output_for_leaks(res.output_bytes, res.output_filename, res.mapping))

    return {
        "batch_packages": 20,
        "total_files": total_files,
        "total_hits": total_hits,
        "residual_leaks": total_leaks,
        "consistency_errors": consistency_errors,
        "metadata_errors": meta_errors,
        "seconds": round(time.perf_counter() - t0, 3),
    }


def run_mega_docx_500p() -> Dict[str, Any]:
    doc = Document()
    doc.core_properties.author = "MegaCounsel"
    doc.core_properties.title = "MegaProspectus"

    def_tbl = doc.add_table(rows=3, cols=2)
    def_tbl.cell(0, 0).text, def_tbl.cell(0, 1).text = "星辰科技", "北京星辰科技有限公司"
    def_tbl.cell(1, 0).text, def_tbl.cell(1, 1).text = "Starlight", "Starlight Holdings Limited"
    def_tbl.cell(2, 0).text, def_tbl.cell(2, 1).text = "远景律所", "上海远景律师事务所"

    for i in range(5000):
        if i % 10 == 0:
            p = doc.add_paragraph()
            p.add_run(f"第{i}段：")
            r1 = p.add_run("北京星辰")
            r1.bold = True
            p.add_run("科技有限公司（以下简称“星辰科技”）与 Starlight Holdings Limited 拟向香港联合交易所有限公司递交申请，")
            p.add_run("独立非执行董事 Mr. CHAN Tai Man，案号 HCA 1234/2025，专利 ZL202410123456.7。")
        elif i % 100 == 1:
            p = doc.add_paragraph("修订段：")
            p._element.append(
                etree.fromstring(f'<w:ins xmlns:w="{_W_NS}" w:id="{i}" w:author="Partner"><w:r><w:t>星辰科技 13800138000</w:t></w:r></w:ins>')
            )
            p._element.append(
                etree.fromstring(f'<w:del xmlns:w="{_W_NS}" w:id="{i+9000}" w:author="Partner"><w:r><w:delText>上海远景律师事务所</w:delText></w:r></w:del>')
            )
        else:
            doc.add_paragraph(
                f"第{i}段：报告期内业务运行平稳，研发投入持续增长，客户结构保持多元化，内部控制制度符合上市规则要求。"
            )

    for t in range(80):
        tbl = doc.add_table(rows=2, cols=2)
        tbl.cell(0, 0).text, tbl.cell(0, 1).text = "银行账号", f"622202100112345{t:04d}"
        tbl.cell(1, 0).text, tbl.cell(1, 1).text = "联系邮箱", f"mega{t}@xingchen.example.com"

    for b in range(30):
        doc.element.body.append(
            etree.fromstring(
                f'<w:p xmlns:w="{_W_NS}" xmlns:v="urn:schemas-microsoft-com:vml"><w:r><w:pict><v:shape><v:textbox>'
                f'<w:txbxContent><w:p><w:r><w:t>文本框{b}：星辰科技 ZL202410123456.7</w:t></w:r></w:p></w:txbxContent>'
                f'</v:textbox></v:shape></w:pict></w:r></w:p>'
            )
        )

    buf = io.BytesIO()
    doc.save(buf)
    comments_xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:comments xmlns:w="{_W_NS}">'
        + "".join(
            f'<w:comment w:id="{i}" w:author="C"><w:p><w:r><w:t>批注{i}：核实星辰科技与 Mr. CHAN Tai Man</w:t></w:r></w:p></w:comment>'
            for i in range(80)
        )
        + "</w:comments>"
    ).encode("utf-8")
    footnotes_xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:footnotes xmlns:w="{_W_NS}">'
        + "".join(
            f'<w:footnote w:id="{i+1}"><w:p><w:r><w:t>脚注{i+1}：HCA 1234/2025 北京星辰科技有限公司</w:t></w:r></w:p></w:footnote>'
            for i in range(80)
        )
        + "</w:footnotes>"
    ).encode("utf-8")

    out_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(buf.getvalue()), "r") as zin, zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                data = data.decode("utf-8").replace(
                    "</Types>",
                    '<Override PartName="/word/comments.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>'
                    '<Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/></Types>',
                ).encode("utf-8")
            elif item.filename == "word/_rels/document.xml.rels":
                data = data.decode("utf-8").replace(
                    "</Relationships>",
                    '<Relationship Id="rId901" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" Target="comments.xml"/>'
                    '<Relationship Id="rId902" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/></Relationships>',
                ).encode("utf-8")
            zout.writestr(item, data)
        zout.writestr("word/comments.xml", comments_xml)
        zout.writestr("word/footnotes.xml", footnotes_xml)

    raw = out_buf.getvalue()
    t0 = time.perf_counter()
    res = redact_docx(raw, "500页招股书.docx", RedactionOptions(preset=PresetMode.IPO_PROSPECTUS, strip_metadata=True))
    elapsed = time.perf_counter() - t0
    leaks = scan_output_for_leaks(res.output_bytes, res.output_filename, res.mapping)
    out_doc = Document(io.BytesIO(res.output_bytes))
    return {
        "paragraphs": 5000,
        "tables": 80,
        "comments": 80,
        "footnotes": 80,
        "track_changes": 50,
        "textboxes": 30,
        "total_hits": res.total_hits,
        "residual_leaks": len(leaks),
        "metadata_stripped": not out_doc.core_properties.author and not out_doc.core_properties.title,
        "seconds": round(elapsed, 3),
    }


def run_mega_pdf_200p() -> Dict[str, Any]:
    doc = fitz.open()
    for p in range(200):
        page = doc.new_page()
        lines = [
            f"HKEX Prospectus Page {p + 1}",
            'Issuer: Starlight Holdings Limited ("Starlight" or the "Company")',
            "Regulator: The Stock Exchange of Hong Kong Limited / Securities and Futures Commission",
            "Independent Non-executive Director: Mr. CHAN Tai Man",
            f"HKID: A123456(7)   Case: HCA {1000 + p}/2025",
            f"Patent: ZL20241012{p:04d}.7   Email: ir{p}@starlight.example.com",
        ]
        for idx, line in enumerate(lines):
            page.insert_text((72, 72 + idx * 24), line, fontname="helv", fontsize=11)
    doc.set_metadata({"author": "BigLawPartner", "title": "Draft200"})
    raw = doc.tobytes()
    doc.close()

    t0 = time.perf_counter()
    res = redact_pdf(raw, "200页双语招股书.pdf", RedactionOptions(preset=PresetMode.IPO_PROSPECTUS, strip_metadata=True))
    elapsed = time.perf_counter() - t0
    leaks = scan_output_for_leaks(res.output_bytes, res.output_filename, res.mapping)
    out_doc = fitz.open(stream=res.output_bytes, filetype="pdf")
    meta = out_doc.metadata or {}
    out_doc.close()
    return {
        "pages": 200,
        "total_hits": res.total_hits,
        "unique_entities": res.unique_entities,
        "residual_leaks": len(leaks),
        "metadata_stripped": not meta.get("author") and not meta.get("title"),
        "seconds": round(elapsed, 3),
    }


def run_mega_xlsx_10000r() -> Dict[str, Any]:
    rng = random.Random(99)
    wb = Workbook()
    wb.properties.creator = "MegaAnalyst"
    ws = wb.active
    ws.title = "万行股东名册"
    ws.append(["股东名称", "法定代表人", "出资金额", "联系电话", "电子邮箱"])
    for r in range(10000):
        ws.append([_company(rng, r), _person(rng), r + 10, f"139{rng.randint(10000000, 99999999)}", f"u{r}@example.com"])
    ws.append(["合计", "", "=SUM(C2:C10001)", "", ""])
    buf = io.BytesIO()
    wb.save(buf)

    t0 = time.perf_counter()
    res = redact_xlsx(buf.getvalue(), "10000行台账.xlsx", RedactionOptions(strip_metadata=True))
    elapsed = time.perf_counter() - t0
    out_wb = load_workbook(io.BytesIO(res.output_bytes), data_only=False)
    formula_ok = out_wb["万行股东名册"]["C10002"].value == "=SUM(C2:C10001)"
    meta_ok = not out_wb.properties.creator
    return {
        "rows": 10000,
        "total_hits": res.total_hits,
        "unique_entities": res.unique_entities,
        "formula_preserved": formula_ok,
        "metadata_stripped": meta_ok,
        "seconds": round(elapsed, 3),
    }


def run_mega_pptx_100s() -> Dict[str, Any]:
    prs = Presentation()
    prs.core_properties.author = "MegaBanker"
    for s in range(100):
        sl = prs.slides.add_slide(prs.slide_layouts[6])
        tb = sl.shapes.add_textbox(Inches(1), Inches(1), Inches(7), Inches(1.2))
        p = tb.text_frame.paragraphs[0]
        r1 = p.add_run()
        r1.text = "北京星辰"
        r1.font.bold = True
        r2 = p.add_run()
        r2.text = f"科技有限公司 第{s+1}页 1380013{s:04d}"
        tbl = sl.shapes.add_table(2, 2, Inches(1), Inches(3), Inches(6), Inches(1)).table
        tbl.cell(0, 0).text, tbl.cell(0, 1).text = "信用代码", f"91110108MA01{s:04d}23"
        tbl.cell(1, 0).text, tbl.cell(1, 1).text = "邮箱", f"deck{s}@example.com"
        sl.notes_slide.notes_text_frame.text = f"备注：Starlight Holdings Limited Slide {s+1}"
    buf = io.BytesIO()
    prs.save(buf)

    t0 = time.perf_counter()
    res = redact_pptx(buf.getvalue(), "100页路演.pptx", RedactionOptions(preset=PresetMode.IPO_PROSPECTUS, strip_metadata=True))
    elapsed = time.perf_counter() - t0
    leaks = scan_output_for_leaks(res.output_bytes, res.output_filename, res.mapping)
    out_prs = Presentation(io.BytesIO(res.output_bytes))
    _, restored_cnt = restore_pptx(res.output_bytes, res.mapping)  # type: ignore[arg-type]
    return {
        "slides": 100,
        "total_hits": res.total_hits,
        "residual_leaks": len(leaks),
        "metadata_stripped": not out_prs.core_properties.author,
        "restored_replacements": restored_cnt,
        "seconds": round(elapsed, 3),
    }


def run_20_ocr_and_stamp_images() -> Dict[str, Any]:
    font_path = find_windows_cjk_font()
    font = ImageFont.truetype(font_path, 26) if font_path else ImageFont.load_default()
    opts = RedactionOptions(preset=PresetMode.IPO_PROSPECTUS, enable_ocr=True, mask_red_stamps=True)
    t0 = time.perf_counter()
    text_leaks = 0
    stamp_red_remaining = 0
    total_hits = 0

    for i in range(10):
        img = Image.new("RGB", (880, 160), color=(255, 255, 255))
        draw = ImageDraw.Draw(img)
        phone = f"1380013{i:04d}"
        email = f"ocr{i}@test-ipo.com"
        draw.text((28, 28), f"Tel: {phone}", fill=(0, 0, 0), font=font)
        draw.text((28, 86), f"Email: {email}", fill=(0, 0, 0), font=font)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        res = redact_image(buf.getvalue(), f"ocr_{i}.png", opts)
        total_hits += res.total_hits
        if phone in (res.extra_text or "") or email in (res.extra_text or ""):
            text_leaks += 1

    for i in range(10):
        img = Image.new("RGB", (500, 300), color=(255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.text((24, 24), f"HKID: A12345{i}(7)", fill=(0, 0, 0), font=font)
        sx, sy = 260 + (i % 3) * 15, 110 + (i % 2) * 15
        draw.ellipse((sx, sy, sx + 130, sy + 130), outline=(220, 25, 25), width=9)
        draw.rectangle((sx + 48, sy + 48, sx + 82, sy + 82), fill=(220, 25, 25))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        res = redact_image(buf.getvalue(), f"stamp_{i}.png", opts)
        total_hits += res.total_hits
        arr = np.array(Image.open(io.BytesIO(res.output_bytes)).convert("RGB"))
        roi = arr[sy : sy + 130, sx : sx + 130]
        red_left = int(np.sum((roi[:, :, 0] > 180) & (roi[:, :, 1] < 80) & (roi[:, :, 2] < 80)))
        if red_left > 0:
            stamp_red_remaining += 1

    return {
        "total_images": 20,
        "text_ocr_images": 10,
        "red_stamp_images": 10,
        "total_hits": total_hits,
        "text_leaks": text_leaks,
        "stamps_with_red_remaining": stamp_red_remaining,
        "seconds": round(time.perf_counter() - t0, 3),
    }


def main() -> None:
    t_all = time.perf_counter()
    results = {
        "legal_docs_1000": run_1000_legal_docs(),
        "mixed_batches_20x5": run_20_mixed_batches(),
        "mega_docx_500p": run_mega_docx_500p(),
        "mega_pdf_200p": run_mega_pdf_200p(),
        "mega_xlsx_10000r": run_mega_xlsx_10000r(),
        "mega_pptx_100s": run_mega_pptx_100s(),
        "ocr_and_stamps_20": run_20_ocr_and_stamp_images(),
    }
    results["grand_total_seconds"] = round(time.perf_counter() - t_all, 3)
    print(json.dumps(results, ensure_ascii=False, indent=2))

    # Strict pass check
    assert results["legal_docs_1000"]["docs_with_leaks"] == 0
    assert results["legal_docs_1000"]["whitelist_errors"] == 0
    assert results["legal_docs_1000"]["roundtrip_errors"] == 0
    assert results["legal_docs_1000"]["mask_errors"] == 0
    assert results["mixed_batches_20x5"]["residual_leaks"] == 0
    assert results["mixed_batches_20x5"]["consistency_errors"] == 0
    assert results["mixed_batches_20x5"]["metadata_errors"] == 0
    assert results["mega_docx_500p"]["residual_leaks"] == 0
    assert results["mega_docx_500p"]["metadata_stripped"] is True
    assert results["mega_pdf_200p"]["residual_leaks"] == 0
    assert results["mega_pdf_200p"]["metadata_stripped"] is True
    assert results["mega_xlsx_10000r"]["formula_preserved"] is True
    assert results["mega_xlsx_10000r"]["metadata_stripped"] is True
    assert results["mega_pptx_100s"]["residual_leaks"] == 0
    assert results["mega_pptx_100s"]["metadata_stripped"] is True
    assert results["ocr_and_stamps_20"]["text_leaks"] == 0
    assert results["ocr_and_stamps_20"]["stamps_with_red_remaining"] == 0


if __name__ == "__main__":
    main()
