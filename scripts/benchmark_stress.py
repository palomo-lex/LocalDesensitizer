"""Full-scale stress benchmark for local-desensitizer (100% synthetic offline data).

Measures real wall-clock timings on:
1. 100 diverse legal contracts / charters (.txt) across 10 legal categories
2. 1 large 300-page-equivalent IPO prospectus (.docx): 2,000 paragraphs, 30 tables,
   30 comments, 30 footnotes, 15 textboxes, split runs, Definitions table
3. 1 large 80-page bilingual IPO prospectus (.pdf)
4. 1 large 2,000-row shareholder & financial register (.xlsx) with formulas
"""

from __future__ import annotations

import io
import json
import random
import time
import zipfile
from typing import List, Tuple

import pymupdf as fitz
from docx import Document
from lxml import etree
from openpyxl import Workbook

from desensitizer.models import PresetMode, RedactionOptions
from desensitizer.parsers.docx_proc import redact_docx
from desensitizer.parsers.pdf_proc import redact_pdf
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
    "劳动及竞业限制协议", "软件许可协议", "有限合伙协议", "民事起诉状", "股东会决议",
]


def make_valid_id_card(rng: random.Random) -> str:
    area = rng.choice(["110105", "310115", "440305", "330106", "510107"])
    year = rng.randint(1965, 2002)
    month = rng.randint(1, 12)
    day = rng.randint(1, 28)
    seq = rng.randint(100, 999)
    body = f"{area}{year:04d}{month:02d}{day:02d}{seq:03d}"
    chk = _ID_CHECK[sum(int(body[i]) * _ID_WEIGHTS[i] for i in range(17)) % 11]
    return body + chk


def make_company(rng: random.Random, idx: int) -> str:
    return f"{rng.choice(_CITIES)}{rng.choice(_BRANDS)}{idx:02d}科技有限公司"


def make_person(rng: random.Random) -> str:
    return rng.choice(_SURNAMES) + rng.choice(_GIVEN) + (rng.choice(_GIVEN) if rng.random() < 0.5 else "")


def generate_100_contracts(seed: int = 42) -> List[Tuple[str, bytes, List[str]]]:
    rng = random.Random(seed)
    docs: List[Tuple[str, bytes, List[str]]] = []
    for i in range(100):
        ctype = _CONTRACT_TYPES[i % len(_CONTRACT_TYPES)]
        co_a = make_company(rng, i * 2 + 1)
        co_b = make_company(rng, i * 2 + 2)
        p_a = make_person(rng)
        p_b = make_person(rng)
        id_a = make_valid_id_card(rng)
        uscc = f"91110108MA01{i:04d}23"
        phone = f"138{rng.randint(10000000, 99999999)}"
        email = f"contact{i}@corp{i}.example.com"
        bank = f"6222021001{rng.randint(100000000, 999999999)}"
        addr = f"北京市海淀区中关村大街{i + 10}号{i % 20 + 1}层"
        text = (
            f"{ctype}\n\n"
            f"甲方：{co_a}\n"
            f"统一社会信用代码：{uscc}\n"
            f"法定代表人：{p_a}\n"
            f"身份证号：{id_a}\n"
            f"联系电话：{phone}\n"
            f"电子邮箱：{email}\n"
            f"住所地：{addr}\n"
            f"银行账号：{bank}\n\n"
            f"乙方：{co_b}\n"
            f"联系人：{p_b}\n\n"
            f"本协议由{co_a}与{co_b}签署，并报中国证监会及香港联合交易所有限公司备案。\n"
            f"交易金额为人民币{(i + 1) * 50}万元整。\n"
        )
        secrets = [co_a, co_b, uscc, id_a, phone, email, bank]
        docs.append((f"{i+1:03d}_{ctype}.txt", text.encode("utf-8"), secrets))
    return docs


def generate_large_prospectus_docx(
    paragraphs: int = 2000,
    tables: int = 30,
    comments: int = 30,
    footnotes: int = 30,
    textboxes: int = 15,
) -> bytes:
    doc = Document()
    # Definitions table
    def_tbl = doc.add_table(rows=4, cols=2)
    def_tbl.cell(0, 0).text = "星辰科技"
    def_tbl.cell(0, 1).text = "北京星辰科技有限公司"
    def_tbl.cell(1, 0).text = "Starlight"
    def_tbl.cell(1, 1).text = "Starlight Holdings Limited"
    def_tbl.cell(2, 0).text = "远景律所"
    def_tbl.cell(2, 1).text = "上海远景律师事务所"
    def_tbl.cell(3, 0).text = "发行人"
    def_tbl.cell(3, 1).text = "北京星辰科技有限公司"

    for i in range(paragraphs):
        if i % 10 == 0:
            p = doc.add_paragraph()
            p.add_run(f"第{i}段：")
            r1 = p.add_run("北京星辰")
            r1.bold = True
            p.add_run("科技有限公司（以下简称“星辰科技”）")
            p.add_run("与 Starlight Holdings Limited 拟向香港联合交易所有限公司递交申请，")
            p.add_run("独立非执行董事 Mr. CHAN Tai Man，案号 HCA 1234/2025，专利 ZL202410123456.7。")
        elif i % 7 == 0:
            doc.add_paragraph(
                f"第{i}段：本集团遵循中国证监会及 Securities and Futures Commission 指引，"
                f"报告期内星辰科技与远景律所就 (2025)京0105民初1234号 事项出具法律意见。"
            )
        else:
            doc.add_paragraph(
                f"第{i}段：报告期内业务运行平稳，研发投入持续增长，客户结构保持多元化，"
                f"内部控制制度符合主板及创业板上市规则要求，未发生重大不利变动。"
            )

    for t in range(tables):
        tbl = doc.add_table(rows=3, cols=2)
        tbl.cell(0, 0).text = "银行账号"
        tbl.cell(0, 1).text = f"622202100112345{t:04d}"
        tbl.cell(1, 0).text = "统一社会信用代码"
        tbl.cell(1, 1).text = f"91110108MA01{t:04d}23"
        tbl.cell(2, 0).text = "联系邮箱"
        tbl.cell(2, 1).text = f"ipo{t}@xingchen.example.com"

    for b in range(textboxes):
        tbx_xml = f"""
        <w:p xmlns:w="{_W_NS}" xmlns:v="urn:schemas-microsoft-com:vml">
          <w:r><w:pict><v:shape><v:textbox><w:txbxContent>
            <w:p><w:r><w:t>文本框{b}：星辰科技 专利 ZL202410123456.7</w:t></w:r></w:p>
          </w:txbxContent></v:textbox></v:shape></w:pict></w:r>
        </w:p>"""
        doc.element.body.append(etree.fromstring(tbx_xml))

    buf = io.BytesIO()
    doc.save(buf)

    comment_items = "".join(
        f'<w:comment w:id="{i}" w:author="Counsel"><w:p><w:r><w:t>批注{i}：核实星辰科技与 Mr. CHAN Tai Man。</w:t></w:r></w:p></w:comment>'
        for i in range(comments)
    )
    footnote_items = "".join(
        f'<w:footnote w:id="{i+1}"><w:p><w:r><w:t>脚注{i+1}：HCA 1234/2025 由北京星辰科技有限公司披露。</w:t></w:r></w:p></w:footnote>'
        for i in range(footnotes)
    )
    comments_xml = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:comments xmlns:w="{_W_NS}">{comment_items}</w:comments>'.encode("utf-8")
    footnotes_xml = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:footnotes xmlns:w="{_W_NS}">{footnote_items}</w:footnotes>'.encode("utf-8")

    out_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(buf.getvalue()), "r") as zin, zipfile.ZipFile(
        out_buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                ct = data.decode("utf-8").replace(
                    "</Types>",
                    '<Override PartName="/word/comments.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>'
                    '<Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/></Types>',
                )
                data = ct.encode("utf-8")
            elif item.filename == "word/_rels/document.xml.rels":
                rels = data.decode("utf-8").replace(
                    "</Relationships>",
                    '<Relationship Id="rId901" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" Target="comments.xml"/>'
                    '<Relationship Id="rId902" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/></Relationships>',
                )
                data = rels.encode("utf-8")
            zout.writestr(item, data)
        zout.writestr("word/comments.xml", comments_xml)
        zout.writestr("word/footnotes.xml", footnotes_xml)
    return out_buf.getvalue()


def generate_large_pdf(pages: int = 80) -> bytes:
    doc = fitz.open()
    for p in range(pages):
        page = doc.new_page()
        lines = [
            f"IPO Prospectus Page {p + 1}",
            "Issuer: Starlight Holdings Limited (\"Starlight\" or the \"Company\")",
            "Regulator: Securities and Futures Commission / The Stock Exchange of Hong Kong Limited",
            "Independent Non-executive Director: Mr. CHAN Tai Man",
            f"HKID: A123456(7)   Case: HCA {1000 + p}/2025",
            f"Patent: ZL20241012{p:04d}.7   Email: ir{p}@starlight.example.com",
            f"Phone: +852 9123 {p:04d}   USCC: 91110108MA01{p:04d}23",
        ]
        y = 72
        for line in lines:
            page.insert_text((72, y), line, fontname="helv", fontsize=11)
            y += 24
    out = doc.tobytes()
    doc.close()
    return out


def generate_large_xlsx(rows: int = 2000) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "股东名册"
    ws.append(["股东名称", "法定代表人", "出资金额", "联系电话", "电子邮箱"])
    rng = random.Random(7)
    for r in range(rows):
        ws.append([
            make_company(rng, r),
            make_person(rng),
            r + 100,
            f"139{rng.randint(10000000, 99999999)}",
            f"sh{r}@example.com",
        ])
    ws.append(["合计", "", f"=SUM(C2:C{rows+1})", "", ""])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def main() -> None:
    ipo_opts = RedactionOptions(preset=PresetMode.IPO_PROSPECTUS)
    gen_opts = RedactionOptions(preset=PresetMode.GENERAL)

    # 1. 100 contracts
    contracts = generate_100_contracts()
    t0 = time.perf_counter()
    total_hits_100 = 0
    leaks_100 = 0
    for name, raw, secrets in contracts:
        res = redact_text_file(raw, name, gen_opts)
        total_hits_100 += res.total_hits
        out = res.output_bytes.decode("utf-8")
        if any(s in out for s in secrets):
            leaks_100 += 1
    t_contracts = time.perf_counter() - t0

    # 2. Large 300-page-equivalent docx
    docx_bytes = generate_large_prospectus_docx()
    t0 = time.perf_counter()
    dres = redact_docx(docx_bytes, "300页模拟招股书.docx", ipo_opts)
    t_docx = time.perf_counter() - t0

    # 3. Large 80-page bilingual PDF
    pdf_bytes = generate_large_pdf(80)
    t0 = time.perf_counter()
    pres = redact_pdf(pdf_bytes, "80页港股模拟招股书.pdf", ipo_opts)
    t_pdf = time.perf_counter() - t0

    # 4. Large 2,000-row XLSX
    xlsx_bytes = generate_large_xlsx(2000)
    t0 = time.perf_counter()
    xres = redact_xlsx(xlsx_bytes, "2000行股东名册.xlsx", gen_opts)
    t_xlsx = time.perf_counter() - t0

    report = {
        "contracts_100": {
            "seconds": round(t_contracts, 3),
            "total_hits": total_hits_100,
            "docs_with_leaks": leaks_100,
        },
        "docx_2000p_30t_ipo": {
            "seconds": round(t_docx, 3),
            "size_kb": round(len(docx_bytes) / 1024, 1),
            "total_hits": dres.total_hits,
            "unique_entities": dres.unique_entities,
        },
        "pdf_80p_bilingual_ipo": {
            "seconds": round(t_pdf, 3),
            "size_kb": round(len(pdf_bytes) / 1024, 1),
            "total_hits": pres.total_hits,
            "unique_entities": pres.unique_entities,
        },
        "xlsx_2000r": {
            "seconds": round(t_xlsx, 3),
            "size_kb": round(len(xlsx_bytes) / 1024, 1),
            "total_hits": xres.total_hits,
            "unique_entities": xres.unique_entities,
        },
        "total_seconds": round(t_contracts + t_docx + t_pdf + t_xlsx, 3),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
