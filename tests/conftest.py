"""Shared pytest fixtures generating realistic Chinese legal document samples."""

from __future__ import annotations

import io
from pathlib import Path

import pymupdf as fitz
import pytest
from docx import Document
from openpyxl import Workbook
from PIL import Image, ImageDraw, ImageFont

from desensitizer.parsers.base import find_windows_cjk_font

# Valid 18-digit GB 11643-1999 test ID card number (checksum verified)
SAMPLE_ID_CARD = "11010519491231002X"
SAMPLE_USCC = "91110108MA01ABCD23"
SAMPLE_COMPANY_A = "北京星辰科技有限公司"
SAMPLE_COMPANY_B = "上海远景律师事务所"
SAMPLE_PERSON_A = "张三"
SAMPLE_PERSON_B = "李四"
SAMPLE_PHONE = "13800138000"
SAMPLE_EMAIL = "zhangsan@xingchen-tech.com"
SAMPLE_BANK = "6222021001123456789"
SAMPLE_ADDRESS = "北京市海淀区中关村大街18号8层"

SAMPLE_CONTRACT_TEXT = f"""股权转让协议

甲方（出让方）：{SAMPLE_COMPANY_A}
统一社会信用代码：{SAMPLE_USCC}
法定代表人：{SAMPLE_PERSON_A}
身份证号：{SAMPLE_ID_CARD}
联系电话：{SAMPLE_PHONE}
电子邮箱：{SAMPLE_EMAIL}
住所地：{SAMPLE_ADDRESS}
银行账号：{SAMPLE_BANK}

乙方（受让方）：{SAMPLE_COMPANY_B}
联系人：{SAMPLE_PERSON_B}

双方约定交易对价为人民币100万元整。本协议由{SAMPLE_COMPANY_A}与{SAMPLE_COMPANY_B}于2026年12月26日签署。
特别说明：星海秘密项目 为内部代号。
"""


@pytest.fixture
def sample_txt_bytes() -> bytes:
    return SAMPLE_CONTRACT_TEXT.encode("utf-8")


@pytest.fixture
def sample_docx_bytes() -> bytes:
    doc = Document()
    # Header with company name
    section = doc.sections[0]
    section.header.paragraphs[0].text = f"{SAMPLE_COMPANY_A} 机密合同"

    # Paragraph with company name intentionally split across 3 runs (first bold)
    p = doc.add_paragraph()
    p.add_run("甲方：")
    r1 = p.add_run("北京星辰")
    r1.bold = True
    r2 = p.add_run("科技")
    r3 = p.add_run("有限公司")
    p.add_run("，法定代表人：")
    p.add_run(SAMPLE_PERSON_A)

    # Table with sensitive info
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "统一社会信用代码"
    table.cell(0, 1).text = SAMPLE_USCC
    table.cell(1, 0).text = "银行账号"
    table.cell(1, 1).text = SAMPLE_BANK

    # Footer
    section.footer.paragraphs[0].text = f"联系电话：{SAMPLE_PHONE}"

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


@pytest.fixture
def sample_xlsx_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "股东名册"
    ws.append(["股东名称", "法定代表人/联系人", "出资金额(万元)", "联系电话"])
    ws.append([SAMPLE_COMPANY_A, SAMPLE_PERSON_A, 100, SAMPLE_PHONE])
    ws.append([SAMPLE_COMPANY_B, SAMPLE_PERSON_B, 200, "13900139000"])
    ws.append(["合计", "", "=SUM(C2:C3)", ""])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture
def sample_pdf_bytes() -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    font_path = find_windows_cjk_font()
    if font_path:
        page.insert_font(fontname="cjk", fontfile=font_path)
        fname = "cjk"
    else:
        fname = "helv"

    lines = [
        f"Contract Party: {SAMPLE_COMPANY_A}" if fname == "helv" else f"甲方：{SAMPLE_COMPANY_A}",
        f"USCC: {SAMPLE_USCC}",
        f"ID: {SAMPLE_ID_CARD}",
        f"Phone: {SAMPLE_PHONE}",
        f"Email: {SAMPLE_EMAIL}",
        f"Bank: {SAMPLE_BANK}",
    ]
    y = 72
    for line in lines:
        page.insert_text((72, y), line, fontname=fname, fontsize=12)
        y += 28
    out = doc.tobytes()
    doc.close()
    return out


@pytest.fixture
def sample_png_bytes() -> bytes:
    img = Image.new("RGB", (900, 260), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    font_path = find_windows_cjk_font()
    font = ImageFont.truetype(font_path, 28) if font_path else ImageFont.load_default()
    draw.text((30, 30), f"Phone: {SAMPLE_PHONE}", fill=(0, 0, 0), font=font)
    draw.text((30, 85), f"Email: {SAMPLE_EMAIL}", fill=(0, 0, 0), font=font)
    draw.text((30, 140), f"USCC: {SAMPLE_USCC}", fill=(0, 0, 0), font=font)
    draw.text((30, 195), f"ID: {SAMPLE_ID_CARD}", fill=(0, 0, 0), font=font)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
