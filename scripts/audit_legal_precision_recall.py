"""Multi-genre natural-language Precision + Recall + Boundary audit for legal docs.

Uses 100% synthetic fictional data across 12 legal/IPO document genres to catch:
1. Recall failures (leaked secrets: bare repeated names, conjunction-adjacent names,
   addresses with 住所在/位于/坐落于, companies, law firms, IDs, phones, banks, case numbers).
2. Precision failures (must-keep legal procedural terms, statutes in 《...》, road/place
   names, judicial/regulatory bodies, common legal verbs/nouns falsely redacted).
3. Entity-boundary bugs (company names swallowing verb/amount/clause fragments, etc.).
"""

from __future__ import annotations

import io
import json
import re
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

from docx import Document

from desensitizer.models import EntityCategory, MappingEntry, PresetMode, RedactionOptions
from desensitizer.parsers.docx_proc import redact_docx
from desensitizer.parsers.text_proc import redact_text_file


@dataclass
class AuditCase:
    name: str
    preset: PresetMode
    paragraphs: List[str]
    secrets: List[str]
    must_keep: List[str]
    as_docx: bool = True
    notes: str = ""
    forbidden_company_substrings: List[str] = field(
        default_factory=lambda: ["支付", "转账", "轉帳", "汇款", "匯款", "委托", "委託", "聘请", "聘請", "元律师", "元借款", "同意将", "拟将", "，", "。", "；", "\n"]
    )


def build_audit_cases() -> List[AuditCase]:
    return [
        AuditCase(
            name="01_商事仲裁裁决书",
            preset=PresetMode.LEGAL_INSTRUMENT,
            paragraphs=[
                "江南仲裁委员会",
                "裁决书",
                "(2026)江仲域字第9901号",
                "申请人：林涛，住所在清河市青山区明德路18号4幢201室，公民身份号码11010519491231002X。",
                "委托代理人：周明，蓝海星辰律师事务所律师。",
                "被申请人：沈毅，住所在清河市云川区文昌东路99号10幢1208室。",
                "被申请人：许洁，住所在清河市云川区中山北路66号5幢802室。",
                "本会向被申请人沈毅、许洁送达了仲裁通知书、仲裁申请书副本、仲裁员手册、独任仲裁员选定书。",
                "根据《中华人民共和国仲裁法》和《江南仲裁委员会仲裁规则》（以下简称仲裁规则）的规定，本会指定仲裁员吴静组成仲裁庭，适用简易程序不公开开庭审理。",
                "申请人林涛及其委托代理人周明到庭参加庭审，被申请人沈毅、许洁未到庭参加庭审。",
                "经审理查明：林涛与沈毅、许洁签订借款合同，借款本金50万元，月利率1.28%，以位于清河市云川区翠湖路西侧示例国际城7幢403室不动产提供抵押担保。",
                "林涛在庭审中陈述，2024年10月前利息已结清，另查，2026年6月10日，林涛与蓝海星辰律师事务所签订委托代理合同，并支付了20000元律师费给蓝海星辰律师事务所。",
                "根据《中华人民共和国民法典》《最高人民法院关于审理民间借贷案件适用法律若干问题的规定》之规定，本会认为上述合同合法有效。",
                "裁决如下：一、被申请人沈毅、许洁返还申请人林涛借款本金及利息；二、如沈毅、许洁未按期履行，林涛有权就坐落于清河市云川区翠湖路西侧示例国际城7幢403室房屋折价或者拍卖、变卖价款优先受偿。",
                "本会认为，双方位于行业领先地位的表述不应误判为地址。",
                "首席仲裁员：吴静  书记员：朱婉仪",
            ],
            secrets=[
                "(2026)江仲域字第9901号", "林涛", "周明", "沈毅", "许洁", "吴静", "朱婉仪",
                "蓝海星辰律师事务所", "11010519491231002X",
                "清河市青山区明德路18号4幢201室",
                "清河市云川区文昌东路99号10幢1208室",
                "清河市云川区中山北路66号5幢802室",
                "清河市云川区翠湖路西侧示例国际城7幢403室",
            ],
            must_keep=[
                "江南仲裁委员会", "裁决书", "申请人：", "被申请人：", "委托代理人：",
                "仲裁通知书", "仲裁申请书副本", "仲裁员手册", "独任仲裁员选定书",
                "《中华人民共和国仲裁法》", "《江南仲裁委员会仲裁规则》", "仲裁规则",
                "仲裁庭", "简易程序", "不公开开庭审理", "到庭参加庭审", "经审理查明",
                "在庭审中陈述", "另查", "委托代理合同", "并支付了20000元律师费给",
                "《中华人民共和国民法典》", "《最高人民法院关于审理民间借贷案件适用法律若干问题的规定》",
                "合法有效", "裁决如下", "优先受偿", "位于行业领先地位", "书记员：",
            ],
        ),
        AuditCase(
            name="02_一审民事判决书",
            preset=PresetMode.LEGAL_INSTRUMENT,
            paragraphs=[
                "清河市青山区人民法院",
                "民事判决书",
                "(2025)苏0105民初3344号",
                "原告：郑浩，男，住址在清河市青山区解放南路22号2单元501室。",
                "委托诉讼代理人：陆峰，清风明月律师事务所律师，执业证号：13201201810998877。",
                "被告：曹敏，女，住所在清河市江宁区和平西路108号3幢102室。",
                "第三人：清河市恒达贸易有限公司。",
                "原告郑浩诉称，被告曹敏未依约归还货款。被告曹敏辩称，部分款项已通过转账汇入第三人账户。",
                "经审理查明，本院认为，依据《中华人民共和国民事诉讼法》第一百四十七条及《最高人民法院关于民事诉讼证据的若干规定》，原告的诉讼请求予以支持，被告反诉请求依法驳回。",
                "本案案件受理费、保全费、公告送达费及评估费由被告曹敏负担；如不服本判决，可在上诉期限内提交上诉状。",
                "判决主文：被告曹敏于本判决生效后十日内支付货款给清河市恒达贸易有限公司，并向原告郑浩赔偿损失。",
                "审判长：孟涛  审判员：傅宁  书记员：谭雪",
            ],
            secrets=[
                "(2025)苏0105民初3344号", "郑浩", "陆峰", "曹敏", "孟涛", "傅宁", "谭雪",
                "清风明月律师事务所", "清河市恒达贸易有限公司", "13201201810998877",
                "清河市青山区解放南路22号2单元501室",
                "清河市江宁区和平西路108号3幢102室",
            ],
            must_keep=[
                "清河市青山区人民法院", "民事判决书", "原告：", "被告：", "第三人：",
                "诉称", "辩称", "经审理查明", "本院认为", "《中华人民共和国民事诉讼法》",
                "《最高人民法院关于民事诉讼证据的若干规定》", "诉讼请求", "反诉请求",
                "予以支持", "依法驳回", "案件受理费", "保全费", "公告送达费", "评估费",
                "上诉期限", "上诉状", "判决主文", "支付货款给", "赔偿损失",
                "审判长：", "审判员：", "书记员：",
            ],
        ),
        AuditCase(
            name="03_执行裁定与调解书",
            preset=PresetMode.LEGAL_INSTRUMENT,
            paragraphs=[
                "清河市中级人民法院",
                "执行裁定书",
                "(2026)苏01执1122号",
                "申请执行人：潘磊，身份证号：310115199001011234",
                "被执行人：魏强，车牌号：苏A·88990，收款账号：6222 0210 0111 2222 333",
                "本院在执行申请执行人潘磊与被执行人魏强民间借贷纠纷一案中，已查封被执行人名下位于清河市武侯区龙泉新村15幢602室房产，并裁定予以拍卖、变卖。",
                "若被执行人魏强未在履行期限内清偿债务，则加倍支付迟延履行期间的债务利息；经审查符合条件，依法终结本次执行程序。",
                "调解方案与和解协议达成后，申请执行人潘磊不得就同一执行标的重复申请强制执行。",
                "审判员：曾敏  法官助理：董航",
            ],
            secrets=[
                "(2026)苏01执1122号", "潘磊", "魏强", "曾敏", "董航",
                "苏A·88990", "6222 0210 0111 2222 333",
                "清河市武侯区龙泉新村15幢602室",
            ],
            must_keep=[
                "清河市中级人民法院", "执行裁定书", "申请执行人：", "被执行人：",
                "查封", "拍卖", "变卖", "履行期限", "清偿债务", "债务利息",
                "终结本次执行程序", "调解方案", "和解协议", "执行标的", "强制执行",
                "审判员：", "法官助理：",
            ],
        ),
        AuditCase(
            name="04_刑事附带民事判决书",
            preset=PresetMode.LEGAL_INSTRUMENT,
            paragraphs=[
                "清河市云川区人民检察院指控被告人蒋勇犯诈骗罪，于2025年8月1日提起公诉。",
                "被告人：蒋勇，辩护人：熊斌，瑞诚安律律师事务所律师。",
                "被害人：廖芳，法定代理人：蔡明。",
                "证人高杰与鉴定人秦涛出具证言及鉴定意见，证实涉案资金去向。",
                "本院认为，根据《中华人民共和国刑法》及《中华人民共和国刑事诉讼法》规定，被告人蒋勇退赔全部违法所得，量刑时予以从轻处罚。",
                "公诉机关提交的起诉书事实清楚，证据确实、充分，依法判处有期徒刑并处缓刑及罚金。",
                "审判长：彭宇  书记员：苏晴",
            ],
            secrets=["蒋勇", "熊斌", "廖芳", "蔡明", "高杰", "秦涛", "彭宇", "苏晴", "瑞诚安律律师事务所"],
            must_keep=[
                "清河市云川区人民检察院", "被告人：", "辩护人：", "被害人：", "法定代理人：",
                "证言", "鉴定意见", "本院认为", "《中华人民共和国刑法》",
                "《中华人民共和国刑事诉讼法》", "退赔", "量刑", "从轻处罚", "公诉机关",
                "起诉书", "证据确实", "有期徒刑", "缓刑", "罚金",
            ],
        ),
        AuditCase(
            name="05_律师函与起诉状",
            preset=PresetMode.LEGAL_INSTRUMENT,
            paragraphs=[
                "律师函",
                "致：南山智联科技有限公司",
                "本所受委托人丁浩委托，就贵司与丁浩之间的技术开发合同纠纷事宜，依法致函如下。",
                "如贵司未在收到本函七日内将违约金及赔偿款汇入丁浩账户，本所将代表委托人丁浩向有管辖权的人民法院提起诉讼并申请财产保全。",
                "本函由云帆海正律师事务所签字律师叶晨发出，联系邮箱：yechen@yunfan-demo.example，联系电话：13800138999。",
                "民事起诉状称：争议焦点在于合同解除权是否成立，以及违约责任、连带责任与诉讼费用的承担。",
            ],
            secrets=["南山智联科技有限公司", "丁浩", "云帆海正律师事务所", "叶晨", "yechen@yunfan-demo.example", "13800138999"],
            must_keep=[
                "律师函", "贵司", "委托人", "技术开发合同纠纷", "违约金", "赔偿款",
                "有管辖权的人民法院", "财产保全", "民事起诉状", "争议焦点",
                "合同解除权", "违约责任", "连带责任", "诉讼费用",
            ],
        ),
        AuditCase(
            name="06_公证书与授权委托书",
            preset=PresetMode.LEGAL_INSTRUMENT,
            paragraphs=[
                "上海市东方公证处",
                "公证书",
                "(2026)沪东证字第5566号",
                "申请人：邹涛，护照号：E12345678，住所在上海市徐汇区建国中路50号11楼。",
                "授权委托书载明：委托人邹涛授权受托人卢娜代为办理不动产抵押登记并签字盖章。",
                "公证员：田刚",
                "兹证明上述申请人的签字属实，公证费及送达回证已归档。",
            ],
            secrets=["(2026)沪东证字第5566号", "邹涛", "E12345678", "卢娜", "田刚", "上海市徐汇区建国中路50号11楼"],
            must_keep=[
                "上海市东方公证处", "公证书", "申请人：", "授权委托书", "委托人",
                "受托人", "不动产抵押登记", "签字盖章", "公证员：", "兹证明", "公证费", "送达回证",
            ],
        ),
        AuditCase(
            name="07_借款与抵押担保合同",
            preset=PresetMode.GENERAL,
            paragraphs=[
                "借款及抵押担保合同",
                "借款人：云栖新材料股份有限公司（以下简称“云栖新材”）",
                "贷款人：海川商业银行股份有限公司",
                "保证人：郑文博，地址：杭州市西湖区高新大道128号幸福花园8幢301室。",
                "第一条 借款与放款：贷款人将借款500万元转账至云栖新材指定账户，先息后本，逾期加收罚息与复利。",
                "第二条 担保条款：若云栖新材违约，抵押人以坐落于杭州市西湖区朝阳小区3幢902室的不动产设定抵押，不动产权证号：浙(2024)杭州市不动产权第0012345号。",
                "第三条 争议解决：适用《中华人民共和国民法典》，提交北京仲裁委员会仲裁解决，云栖新材应承担律师代理费与仲裁费。",
            ],
            secrets=[
                "云栖新材料股份有限公司", "云栖新材", "海川商业银行股份有限公司", "郑文博",
                "杭州市西湖区高新大道128号幸福花园8幢301室",
                "杭州市西湖区朝阳小区3幢902室",
            ],
            must_keep=[
                "借款及抵押担保合同", "借款人：", "贷款人：", "保证人：",
                "先息后本", "罚息", "复利", "担保条款", "抵押人",
                "《中华人民共和国民法典》", "北京仲裁委员会", "律师代理费", "仲裁费",
            ],
        ),
        AuditCase(
            name="08_股权转让与增资协议",
            preset=PresetMode.IPO_PROSPECTUS,
            paragraphs=[
                "股权转让及增资协议",
                "转让方（甲方）：星海创新科技有限公司（以下简称“星海科技”）",
                "受让方（乙方）：明德远航投资合伙企业（有限合伙）（以下简称“明德远航”）",
                "法定代表人：张伟；执行事务合伙人：李明；统一社会信用代码：91310115MA1K4ABCDE。",
                "第一条 标的股权：星海科技同意将其持有的云图数据股份有限公司（以下简称“云图数据”）15%股权转让予明德远航，并委托天衡信达会计师事务所审计、向华信联合律师事务所支付100000元专项顾问费给华信联合律师事务所。",
                "第二条 陈述与保证：在过渡期内，目标公司不得违反《中华人民共和国公司法》《中华人民共和国证券法》之强制性规定，交割先决条件满足后方得办理变更登记。",
                "第三条 保密义务与不可抗力：双方就本次交易及云图数据商业秘密承担保密义务。",
            ],
            secrets=[
                "星海创新科技有限公司", "星海科技",
                "明德远航投资合伙企业（有限合伙）", "明德远航",
                "云图数据股份有限公司", "云图数据",
                "天衡信达会计师事务所", "华信联合律师事务所",
                "张伟", "李明", "91310115MA1K4ABCDE",
            ],
            must_keep=[
                "股权转让及增资协议", "转让方", "受让方", "标的股权",
                "陈述与保证", "过渡期", "目标公司",
                "《中华人民共和国公司法》", "《中华人民共和国证券法》",
                "强制性规定", "先决条件", "变更登记", "保密义务", "不可抗力", "商业秘密",
                "并委托", "支付100000元专项顾问费给",
            ],
        ),
        AuditCase(
            name="09_房屋租赁合同",
            preset=PresetMode.GENERAL,
            paragraphs=[
                "房屋租赁合同",
                "出租方：金湾置业有限公司",
                "承租方：晨光数字传媒有限公司",
                "出租方将其位于深圳市南山区科技园南区和平广场A座1201室房屋出租给承租方使用。",
                "租期三年，含免租期与装修期，押金两个月租金，未经同意不得转租；水电费、燃气费及物业管理费由承租方承担，逾期按日支付滞纳金。",
                "双方确认通知送达地址：深圳市南山区海韵花园5栋1803室，联系人：黄敏，电话：13900139001。",
            ],
            secrets=[
                "金湾置业有限公司", "晨光数字传媒有限公司",
                "深圳市南山区科技园南区和平广场A座1201室",
                "深圳市南山区海韵花园5栋1803室",
                "黄敏", "13900139001",
            ],
            must_keep=[
                "房屋租赁合同", "出租方：", "承租方：", "免租期", "装修期",
                "押金", "转租", "水电费", "燃气费", "物业管理费", "滞纳金", "通知送达地址",
            ],
        ),
        AuditCase(
            name="10_劳动合同与竞业限制",
            preset=PresetMode.LEGAL_INSTRUMENT,
            paragraphs=[
                "劳动合同及竞业限制协议",
                "用人单位：启智云联科技有限公司",
                "劳动者：王磊，身份证号：11010519491231002X。",
                "岗位为高级研发工程师，试用期三个月；如依据《中华人民共和国劳动合同法》解除劳动合同，用人单位须依法支付经济补偿金。",
                "劳动者王磊在离职后两年内履行竞业限制义务，保护用人单位商业秘密；发生纠纷可向劳动争议仲裁委员会申请仲裁。",
                "双方就社保、公积金、年终奖及加班工资标准无异议。",
            ],
            secrets=["启智云联科技有限公司", "王磊", "11010519491231002X"],
            must_keep=[
                "劳动合同及竞业限制协议", "用人单位：", "劳动者：", "高级研发工程师",
                "试用期", "《中华人民共和国劳动合同法》", "解除劳动合同", "经济补偿金",
                "竞业限制义务", "商业秘密", "劳动争议仲裁委员会", "社保", "公积金",
            ],
        ),
        AuditCase(
            name="11_港股招股书繁体摘要",
            preset=PresetMode.IPO_PROSPECTUS,
            paragraphs=[
                "星河雲數控股有限公司（以下簡稱「星河控股」）擬向香港聯合交易所有限公司遞交主板上市申請。",
                "獨家保薦人為維港資本有限公司，申報會計師為安信會計師事務所，核數師意見符合《上市規則》及《公司條例》規定。",
                "獨立非執行董事：陳大文；執行董事：林志豪；公司秘書：黃麗華。",
                "於最後實際可行日期，星河控股擬將其持有的輝騰科技有限公司100%股權轉讓予星河控股，並將港幣500萬元顧問費支付予維港資本有限公司。",
                "本集團已就 (2025) HCA 1234/2025 訴訟諮詢中國證監會及香港證券及期貨事務監察委員會指引。",
                "控股股東陳大文所持股份於報告期內無質押，位於行業領先地位。",
            ],
            secrets=[
                "星河雲數控股有限公司", "星河控股", "維港資本有限公司",
                "安信會計師事務所", "輝騰科技有限公司",
                "陳大文", "林志豪", "黃麗華", "HCA 1234/2025",
            ],
            must_keep=[
                "香港聯合交易所有限公司", "香港證券及期貨事務監察委員會", "中國證監會",
                "獨家保薦人", "申報會計師", "《上市規則》", "《公司條例》",
                "獨立非執行董事", "執行董事", "公司秘書", "最後實際可行日期",
                "控股股東", "報告期內", "位於行業領先地位", "支付予",
            ],
        ),
        AuditCase(
            name="12_英文跨境交易与双语条款",
            preset=PresetMode.IPO_PROSPECTUS,
            paragraphs=[
                "This Agreement is entered into between Horizon Cloud Holdings Limited (\"Horizon\") and Meridian Capital Limited (\"Meridian\") pursuant to the Listing Rules of The Stock Exchange of Hong Kong Limited.",
                "Executive Director Mr. CHAN Tai Man and Company Secretary Ms. WONG Mei Ling confirmed compliance with Securities and Futures Commission and China Securities Regulatory Commission requirements.",
                "In case of dispute, claims shall be submitted under HCA 4567/2025 in Hong Kong; HKID: A123456(7), Tel: +852 9123 4567, Email: legal@horizon-demo.example.",
                "Payment shall be made by Horizon to Meridian; the parties remain leading players in the Cayman Islands market.",
            ],
            secrets=[
                "Horizon Cloud Holdings Limited", "Horizon", "Meridian Capital Limited", "Meridian",
                "CHAN Tai Man", "WONG Mei Ling", "HCA 4567/2025",
                "A123456(7)", "+852 9123 4567", "legal@horizon-demo.example",
            ],
            must_keep=[
                "The Stock Exchange of Hong Kong Limited",
                "Securities and Futures Commission",
                "China Securities Regulatory Commission",
                "Listing Rules", "Executive Director", "Company Secretary",
                "Cayman Islands", "Hong Kong",
            ],
        ),
    ]


def run_case(case: AuditCase) -> Dict[str, object]:
    opts = RedactionOptions(preset=case.preset, reversible=True)
    if case.as_docx:
        doc = Document()
        for line in case.paragraphs:
            doc.add_paragraph(line)
        buf = io.BytesIO()
        doc.save(buf)
        res = redact_docx(buf.getvalue(), f"{case.name}.docx", opts)
        out_doc = Document(io.BytesIO(res.output_bytes))
        out_text = "\n".join(p.text for p in out_doc.paragraphs)
    else:
        raw = "\n".join(case.paragraphs).encode("utf-8")
        res = redact_text_file(raw, f"{case.name}.txt", opts)
        out_text = res.output_bytes.decode("utf-8")

    leaks = [s for s in case.secrets if s in out_text]
    false_positives = [mk for mk in case.must_keep if mk not in out_text]

    bad_boundaries: List[str] = []
    entries: List[MappingEntry] = res.mapping.entries if res.mapping else []
    for ent in entries:
        if ent.category == EntityCategory.COMPANY:
            for sub in case.forbidden_company_substrings:
                if sub in ent.original:
                    bad_boundaries.append(f"COMPANY[{ent.original!r}] contains {sub!r}")
                    break
            if len(ent.original) > 35 and ent.original.isascii() is False:
                bad_boundaries.append(f"COMPANY[{ent.original!r}] unusually long ({len(ent.original)})")

    # Also list any PERSON entry that isn't a known secret (catches unexpected false positives!)
    secret_blob = " ".join(case.secrets)
    unexpected_persons = [
        f"{e.original} ({e.count}x)"
        for e in entries
        if e.category == EntityCategory.PERSON and e.original not in secret_blob
    ]
    unexpected_companies = [
        f"{e.original} ({e.count}x)"
        for e in entries
        if e.category == EntityCategory.COMPANY and e.original not in secret_blob
    ]
    unexpected_addresses = [
        f"{e.original} ({e.count}x)"
        for e in entries
        if e.category == EntityCategory.ADDRESS and e.original not in secret_blob
    ]

    return {
        "name": case.name,
        "total_hits": res.total_hits,
        "unique_entities": len(entries),
        "secrets_total": len(case.secrets),
        "leaks": leaks,
        "must_keep_total": len(case.must_keep),
        "false_positives": false_positives,
        "bad_boundaries": bad_boundaries,
        "unexpected_persons": unexpected_persons,
        "unexpected_companies": unexpected_companies,
        "unexpected_addresses": unexpected_addresses,
    }


def main() -> None:
    cases = build_audit_cases()
    results = [run_case(c) for c in cases]

    tot_sec = sum(r["secrets_total"] for r in results)
    tot_leaks = sum(len(r["leaks"]) for r in results)
    tot_mk = sum(r["must_keep_total"] for r in results)
    tot_fp = sum(len(r["false_positives"]) for r in results)
    tot_bb = sum(len(r["bad_boundaries"]) for r in results)
    tot_up = sum(len(r["unexpected_persons"]) for r in results)
    tot_uc = sum(len(r["unexpected_companies"]) for r in results)
    tot_ua = sum(len(r["unexpected_addresses"]) for r in results)

    print(f"=== AUDIT SUMMARY: {len(results)} genres ===")
    print(f"Secrets Recall : {tot_sec - tot_leaks}/{tot_sec} ({(tot_sec - tot_leaks) / tot_sec * 100:.1f}%)  leaks={tot_leaks}")
    print(f"Must-Keep Pres : {tot_mk - tot_fp}/{tot_mk} ({(tot_mk - tot_fp) / tot_mk * 100:.1f}%)  false_positives={tot_fp}")
    print(f"Bad Boundaries : {tot_bb}")
    print(f"Unexpected Ent : PERSON={tot_up}  COMPANY={tot_uc}  ADDRESS={tot_ua}")
    print()

    for r in results:
        issues = (
            r["leaks"]
            or r["false_positives"]
            or r["bad_boundaries"]
            or r["unexpected_persons"]
            or r["unexpected_companies"]
            or r["unexpected_addresses"]
        )
        status = "ISSUES" if issues else "CLEAN"
        print(f"[{status}] {r['name']} (hits={r['total_hits']}, uniq={r['unique_entities']})")
        if r["leaks"]:
            print(f"  LEAKS              : {r['leaks']}")
        if r["false_positives"]:
            print(f"  MUST_KEEP BROKEN   : {r['false_positives']}")
        if r["bad_boundaries"]:
            print(f"  BAD BOUNDARIES     : {r['bad_boundaries']}")
        if r["unexpected_persons"]:
            print(f"  UNEXPECTED PERSON  : {r['unexpected_persons']}")
        if r["unexpected_companies"]:
            print(f"  UNEXPECTED COMPANY : {r['unexpected_companies']}")
        if r["unexpected_addresses"]:
            print(f"  UNEXPECTED ADDRESS : {r['unexpected_addresses']}")


if __name__ == "__main__":
    main()
