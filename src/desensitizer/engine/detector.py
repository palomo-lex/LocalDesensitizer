"""Offline entity detection engine combining custom terms, validated regex,
bilingual legal/IPO context patterns, public-entity whitelist, and jieba POS tagging.
"""

from __future__ import annotations

from functools import lru_cache
import logging
import re
from typing import Dict, List, Optional, Pattern, Set, Tuple

from desensitizer.engine.presets import PUBLIC_ENTITY_WHITELIST, is_whitelisted_entity
from desensitizer.models import DetectedEntity, EntityCategory, RedactionOptions

_PSEG = None


def _get_pseg():
    """Lazy-load jieba & jieba.posseg on first CJK NER call."""
    global _PSEG
    if _PSEG is None:
        import jieba
        import jieba.posseg as pseg

        jieba.setLogLevel(logging.ERROR)
        _PSEG = pseg
    return _PSEG

_HAS_CJK_RE = re.compile(r"[\u4e00-\u9fa5]")
_CJK_CHUNK_RE = re.compile(r"[\u4e00-\u9fa5]{2,}(?:·[\u4e00-\u9fa5]+)*")
# High-frequency Traditional-only characters: jieba's Simplified dictionary treats them as OOV,
# causing pure-Python Viterbi HMM to run 15x-400x slower on Traditional Chinese prospectuses.
_TRAD_HINT_RE = re.compile(
    r"[這個為們與於會發經國進對關時種點長問開實動書證業產資體處學場議價聯權還總萬億應標際條項規組單計結數線該說認調請導變異務構設質電報表號據轉獲環營層確歷顯銀廣賣買車馬鳥魚龍東網頁錄]"
)


@lru_cache(maxsize=8192)
def _nr_in_chunk(chunk: str) -> Tuple[Tuple[str, int, int], ...]:
    """Run jieba POS tagging on a CJK-only chunk and cache person-name spans.

    Uses HMM=True on Simplified Chinese for full person-name recall, and switches
    to HMM=False on chunks containing Traditional-only characters to avoid
    catastrophic Viterbi slowdown on jieba's Simplified dictionary.
    """
    pseg = _get_pseg()
    use_hmm = not bool(_TRAD_HINT_RE.search(chunk))
    out: List[Tuple[str, int, int]] = []
    pos = 0
    for word, flag in pseg.cut(chunk, HMM=use_hmm):
        wlen = len(word)
        if flag == "nr":
            out.append((word, pos, pos + wlen))
        pos += wlen
    return tuple(out)

# Dynamic judicial / arbitration / notarial / public-body whitelist regex
_JUDICIAL_WHITELIST_RE = re.compile(
    r"[\u4e00-\u9fa5]{2,18}(?:人民法院|人民检察院|仲裁委员会|仲裁院|国际仲裁中心|公证处|公安局|司法局)"
)

# Pre-compile combined whitelist regexes once at import time (eliminates 40+ compiles/call)
_WL_CJK = sorted((w for w in PUBLIC_ENTITY_WHITELIST if len(w) >= 3 and not w.isascii()), key=len, reverse=True)
_WL_ASCII = sorted((w for w in PUBLIC_ENTITY_WHITELIST if len(w) >= 3 and w.isascii()), key=len, reverse=True)
_WHITELIST_CJK_RE: Optional[Pattern[str]] = (
    re.compile("|".join(re.escape(w) for w in _WL_CJK)) if _WL_CJK else None
)
_WHITELIST_ASCII_RE: Optional[Pattern[str]] = (
    re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(re.escape(w) for w in _WL_ASCII) + r")(?![A-Za-z0-9])", re.IGNORECASE)
    if _WL_ASCII
    else None
)


@lru_cache(maxsize=64)
def _compile_terms_regex(terms_key: Tuple[str, ...], ascii_boundary: bool = False) -> Optional[Pattern[str]]:
    if not terms_key:
        return None
    ordered = sorted(terms_key, key=len, reverse=True)
    if not ascii_boundary:
        return re.compile("|".join(re.escape(t) for t in ordered))
    parts = [
        rf"(?<![A-Za-z0-9]){re.escape(t)}(?![A-Za-z0-9])" if t.isascii() else re.escape(t)
        for t in ordered
    ]
    return re.compile("|".join(parts))

# Priority order: higher number wins on overlap
CATEGORY_PRIORITY: Dict[EntityCategory, int] = {
    EntityCategory.CUSTOM: 100,
    EntityCategory.ID_CARD: 96,
    EntityCategory.HK_PASSPORT_ID: 95,
    EntityCategory.USCC: 94,
    EntityCategory.CASE_NUMBER: 93,
    EntityCategory.IP_CERT_NO: 92,
    EntityCategory.LAWYER_LICENSE: 91,
    EntityCategory.LICENSE_PLATE: 89,
    EntityCategory.EMAIL: 90,
    EntityCategory.BANK_ACCOUNT: 88,
    EntityCategory.PHONE: 85,
    EntityCategory.COMPANY: 80,
    EntityCategory.DEFINED_ALIAS: 76,
    EntityCategory.ADDRESS: 70,
    EntityCategory.PERSON: 65,
    EntityCategory.AMOUNT: 60,
}

# GB 11643-1999 18-digit Chinese Resident ID checksum weights and codes
_ID_WEIGHTS = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
_ID_CHECK_CODES = "10X98765432"

_ID_CARD_RE = re.compile(
    r"(?<![0-9A-Za-z])([1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx])(?![0-9A-Za-z])"
)

# HKID: A123456(7) or AB123456(7) — with optional parentheses around check digit
_HKID_RE = re.compile(
    r"(?<![0-9A-Za-z])([A-Z]{1,2}\d{6}\s*[（(][0-9A][）)])(?![0-9A-Za-z])"
)

# Context-anchored passport / HK-Macau return permit / Taiwan permit (Simplified & Traditional)
_PASSPORT_CONTEXT_RE = re.compile(
    r"(?:护照号|護照號|护照编号|護照編號|护照|護照|港澳居民来往内地通行证|港澳居民來往內地通行證|回乡证|回鄉證|台湾居民来往大陆通行证|台胞证|台胞證|Passport\s*(?:No\.?|Number)?)"
    r"[：:\s]{0,6}([A-Z0-9]{6,12})"
)

# Unified Social Credit Code (GB 32100-2015) — 18 chars from allowed alphabet
_USCC_RE = re.compile(
    r"(?<![0-9A-Za-z])([159Y][1239][0-9]{6}[0-9A-HJ-NPQRTUWXY]{10})(?![0-9A-Za-z])"
)

# PRC court / arbitration / notarial case numbers + HK court case numbers
_PRC_CASE_RE = re.compile(
    r"(?:[（(\[〔]\s*(?:19|20)\d{2}\s*[）)\]〕]\s*[\u4e00-\u9fa5]{1,12}\d{0,4}[\u4e00-\u9fa5]{1,8}第?\d{1,8}号|"
    r"[\u4e00-\u9fa5]{2,10}(?:案字|裁字|调字|撤字|证字)[（(\[〔]\s*(?:19|20)\d{2}\s*[）)\]〕]第?\d{1,8}号)"
)
_HK_CASE_RE = re.compile(
    r"\b(?:HCA|HCMP|CACV|CACC|DCCC|DCCJ|FCMC|LBTC|KCCC|STCC|ESS|WKCC)\s*\d{1,5}/(?:19|20)\d{2}\b"
)

# Lawyer practice license number (17 digits, context-anchored)
_LAWYER_LICENSE_RE = re.compile(
    r"(?:执业证号|執業證號|律师执业证号|律師執業證號|执业证编号)[：:\s]{0,4}(\d{17})"
)

# PRC license plate number
_LICENSE_PLATE_RE = re.compile(
    r"(?<![A-Za-z0-9\u4e00-\u9fa5])([京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼][A-Z][·•\-]?[A-HJ-NP-Z0-9]{5,6})(?![A-Za-z0-9])"
)

# IP / Patent / Software Copyright / Real Estate Certificate numbers
_PATENT_RE = re.compile(r"\b(?:ZL|CN)\s*(?:19|20)\d{2}[123]\d{7}\.[0-9Xx]\b")
_SOFT_COPYRIGHT_RE = re.compile(r"\b(?:19|20)\d{2}SR\d{5,8}\b")
_REAL_ESTATE_CERT_RE = re.compile(
    r"[\u4e00-\u9fa5]{1,3}[（(](?:19|20)\d{2}[）)][\u4e00-\u9fa5]{2,12}(?:不动产权|房地权证?|国用)第\d{4,10}号"
)

# Mainland mobile + landline + Hong Kong 8-digit phone (+852)
_PHONE_RE = re.compile(
    r"(?<![0-9])((?:\+?86[- ]?)?1[3-9]\d{9}|0\d{2,3}[- ]?\d{7,8}|\+852[- ]?[2356789]\d{3}[- ]?\d{4})(?![0-9])"
)

# Email
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})(?![A-Za-z0-9._%+-])"
)

# Context-aware bank account (12-22 digits, optionally grouped with spaces)
_BANK_CONTEXT_RE = re.compile(
    r"(?:银行账号|銀行帳號|开户账号|開戶帳號|收款账号|收款帳號|付款账号|付款帳號|账户号码|帳戶號碼|账号|帳號|账户|帳戶|卡号|卡號|Account\s*(?:No\.?|Number)?)"
    r"[：:\s]{0,6}(\d[\d\s-]{10,24}\d)"
)
_STANDALONE_BANK_RE = re.compile(r"(?<![0-9A-Za-z])(\d[\d\s-]{10,24}\d)(?![0-9A-Za-z])")
_BANK_LABEL_HINT_RE = re.compile(
    r"(?:银行账号|銀行帳號|开户账号|開戶帳號|收款账号|付款账号|账户号码|账号|帳號|账户|帳戶|卡号|卡號|Account)",
    re.IGNORECASE,
)

# Amount (RMB / HKD / USD / EUR / 万股 / 亿股 / 百万港元)
_AMOUNT_RE = re.compile(
    r"(?:(?:人民币|美元|欧元|港币|港元|RMB|CNY|USD|EUR|HKD|HK\$|US\$|¥|￥|\$|€)\s*"
    r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,4})?\s*(?:亿元|万元|百万元|千元|元|亿港元|百万港元|千港元|万港元|港元|港币|百万美元|万美元|美元|欧元|million|billion)?|"
    r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,4})?\s*(?:亿元|万元|百万元|千元|元|亿港元|百万港元|千港元|万港元|港元|港币|百万美元|万美元|美元|欧元|亿股|万股))"
    r"(?:整)?"
)

# Chinese (Simplified & Traditional) company / institution suffix patterns
_COMPANY_SUFFIX_LIST = (
    r"股份有限公司|有限责任公司|有限責任公司|有限公司|合伙企业（有限合伙）|合伙企业\(有限合伙\)|"
    r"合夥企業（有限合夥）|合夥企業\(有限合夥\)|有限合伙企业|有限合夥企業|合伙企业|合夥企業|"
    r"律师事务所|律師事務所|会计师事务所|會計師事務所|资产管理公司|資產管理公司|基金管理公司|"
    r"集团有限公司|集團有限公司|银行股份有限公司|銀行股份有限公司|农村商业银行|農村商業銀行|"
    r"商业银行|商業銀行|证券股份有限公司|證券股份有限公司|信托有限公司|信託有限公司|"
    r"控股有限公司|研究院|科技有限公司|网络科技有限公司|網絡科技有限公司|"
    r"贸易有限公司|貿易有限公司|实业有限公司|實業有限公司|投资有限公司|投資有限公司|"
    r"咨询有限公司|諮詢有限公司|集团|集團"
)
_COMPANY_SUFFIX_RE = re.compile(
    rf"([\u4e00-\u9fa5A-Za-z0-9（）()·]{{2,28}}?(?:{_COMPANY_SUFFIX_LIST}))"
)

# English / offshore company suffix patterns (HKEX / Cayman / BVI / Delaware)
_EN_COMPANY_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9&\-.,']+(?:\s+[A-Z0-9][A-Za-z0-9&\-.,']*){0,6}\s+"
    r"(?:Holdings\s+Limited|Group\s+Limited|Investment\s+Limited|Capital\s+Limited|"
    r"International\s+Limited|Technology\s+Limited|Technologies\s+Limited|"
    r"Limited|Ltd\.|Inc\.|LLC|Corp\.|Corporation|L\.P\.|LLP|Pte\.\s*Ltd\.))"
)
_EN_PREFIX_STRIP = re.compile(
    r"^(?:Between|With|And|By|From|To|For|Of|In|On|At|As|The|Our|Such|Both|Pursuant\s+to|Entered\s+into\s+by)\s+",
    re.IGNORECASE,
)

# Split off preceding legal-clause fragments (e.g. "星海科技同意将其持有的云图数据股份有限公司")
# Uses explicit Simplified/Traditional clause connectors so real company names stay intact.
_COMPANY_CLAUSE_SPLIT_RE = re.compile(
    r"(?:(?:同意|拟|擬)?(?:将其?|將其?|转让其?|轉讓其?|出售其?|收购其?|收購其?)?"
    r"(?:所?持有|所?拥有|所?擁有|所?控制|收购|收購|设立|設立|投资|投資|委托|委託|聘请|聘請|聘用|指定|下属|下屬|管理|运营|營運|出具|涉及|关于|關於)的|"
    r"(?:同意将|同意將|拟将|擬將|拟收购|擬收購|转让予|轉讓予|转让给|轉讓給|支付给|支付給|以及|或者))"
)

# Trim common legal prefixes accidentally captured before a Chinese company name
_COMPANY_PREFIX_STRIP = re.compile(
    r"^(?:本协议由|本合同由|本协议|本合同|协议由|合同由|发行人系|发行人为|由|向|与|和|及|至|为|系|给|经|被|归|就|在|于|从|自|对|将|委托|授权|转让给|支付给|签署|甲方|乙方|丙方|丁方|出让方|受让方|委托人|受托人|股东|控股股东|关联方|卖方|买方|出租方|承租方|借款人|贷款人|保证人|担保人|发行人|本公司|公司|单位|名称|开户行|开户银行|账户名|户名|收款人|付款人|住所地位于|住所位于|注册于|地址为|注册地址|住所|[（(][一二三四五六七八九十甲乙丙丁出让受让委托受托]{1,4}[）)])[:：\s、，,。；;]*"
)

# Legal, IPO & litigation/arbitration role anchors for Chinese person names
_PERSON_CONTEXT_RE = re.compile(
    r"(?:法定代表人|实际控制人|實際控制人|执行事务合伙人|執行事務合夥人|项目负责人|項目負責人|联系人|聯繫人|经办人|經辦人|负责人|負責人|"
    r"签署人|簽署人|授权代表|授權代表|代表人|签字|簽字|独立非执行董事|獨立非執行董事|非执行董事|非執行董事|执行董事|執行董事|董事|监事|監事|"
    r"联席公司秘书|聯席公司秘書|公司秘书|公司秘書|保荐代表人|保薦代表人|签字律师|簽字律師|签字会计师|簽字會計師|"
    r"核心技术人员|核心技術人員|一致行动人|一致行動人|控股股东|控股股東|总经理|總經理|董事长|董事長|总裁|總裁|"
    r"财务负责人|財務負責人|财务总监|財務總監|董事会秘书|董事會秘書|董秘|"
    r"再审申请人|申请执行人|被执行人|委托诉讼代理人|诉讼代理人|委托代理人|法定代理人|"
    r"被上诉人|上诉人|被申请人|申请人|反诉原告|反诉被告|原审原告|原审被告|"
    r"原告|被告人|被告|第三人|辩护人|被害人|犯罪嫌疑人|证人|鉴定人|"
    r"首席仲裁员|仲裁员|审判长|代理审判员|审判员|书记员|法官助理|公证员|"
    r"自然人|股东|股東|甲方|乙方|丙方|丁方|出让方|受让方|委托人|受托人|借款人|保证人)"
    r"[（(]?[\u4e00-\u9fa5]{0,4}[）)]?[：:\s]{1,4}([\u4e00-\u9fa5·]{2,4})"
    r"(?=[，,。；;\s\n\r（(]|$|身份证|身份證|护照|護照|证件|證件|执业证|電話|电话|手机|手機|联系|聯繫|地址|住址|系|男|女)"
)

# English person name anchored by titles / IPO roles (e.g., Mr. ZHANG San / CHAN Tai Man)
_EN_PERSON_TITLE_RE = re.compile(
    r"\b(?:Mr\.|Ms\.|Mrs\.|Dr\.|Prof\.)\s+([A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+){1,2})\b"
)
_EN_PERSON_ROLE_RE = re.compile(
    r"\b(?:Executive\s+Director|Non-executive\s+Director|Independent\s+Non-executive\s+Director|"
    r"Chairman|Chief\s+Executive\s+Officer|Chief\s+Financial\s+Officer|Company\s+Secretary|"
    r"Joint\s+Company\s+Secretary|Sponsor\s+Representative|Controlling\s+Shareholder)"
    r"\s*[:：\-]?\s+(?:(?:Mr\.|Ms\.|Mrs\.|Dr\.)\s+)?([A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+){1,2})\b"
)
_EN_PERSON_STOPWORDS: Set[str] = {
    "the company", "the board", "the group", "hong kong", "stock exchange",
    "cayman islands", "united states", "new york", "listing rules", "company secretary",
    "executive director", "non executive", "joint sponsors", "sole sponsor",
}

# Address context pattern (Simplified & Traditional)
_ADDRESS_CONTEXT_RE = re.compile(
    r"(?:住所地|注册地址|註冊地址|办公地址|辦公地址|通讯地址|通訊地址|联系地址|聯繫地址|收件地址|居住地址|送达地址|送達地址|主要营业地点|主要營業地點|地址|住所|住址)"
    r"[：:\s]{1,4}([\u4e00-\u9fa5A-Za-z0-9号號楼樓室层層幢栋棟座单元單元路街巷镇鎮乡村鄉村区區县縣市省\-]{6,60})"
    r"(?=[，,。；;\n\r]|$|邮编|郵編|邮政编码|電話|电话|联系|聯繫|法定代表人|传真|傳真)"
)

# Curated Chinese legal/business stopwords that jieba `nr` frequently mislabels as person names
_LEGAL_PERSON_STOPWORDS: Set[str] = {
    "合同", "协议", "甲方", "乙方", "丙方", "丁方", "公司", "有限", "股份",
    "股东", "董事", "监事", "经理", "法定", "代表", "授权", "委托", "受托",
    "出让", "受让", "卖方", "买方", "出租", "承租", "借款", "贷款", "保证",
    "担保", "甲方签", "乙方签", "本合同", "本协议", "章程", "条款", "规定",
    "法律", "法规", "法院", "仲裁", "政府", "机关", "部门", "银行", "账户",
    "账号", "开户", "金额", "价款", "费用", "利息", "违约", "违约金", "赔偿",
    "损失", "责任", "义务", "权利", "知识产权", "保密", "争议", "解决",
    "管辖", "通知", "送达", "生效", "终止", "解除", "变更", "附件", "签署",
    "盖章", "日期", "地址", "住所", "注册", "资本", "股权", "转让", "投资",
    "收益", "分红", "清算", "解散", "审计", "评估", "税务", "发票", "财务",
    "项目", "标的", "资产", "物业", "房屋", "土地", "租赁", "服务", "技术",
    "产品", "软件", "系统", "数据", "信息", "安全", "合规", "律师", "律所",
    "事务所", "会计师", "咨询", "管理", "基金", "信托", "证券", "保险",
    "人民", "中华", "中国", "国家", "北京", "上海", "广州", "深圳", "杭州",
    "南京", "成都", "武汉", "重庆", "天津", "苏州", "香港", "澳门", "台湾",
    "朝阳", "海淀", "浦东", "南山", "福田", "徐汇", "静安", "黄浦", "西湖",
    "高新", "开发", "科技", "网络", "电子", "贸易", "实业", "控股", "集团",
    "万元", "亿元", "美元", "欧元", "港元", "港币", "人民币", "整", "以上", "以下",
    "之前", "之后", "期间", "期限", "年度", "月份", "工作日", "自然日", "书面",
    "双方", "各方", "任何", "其他", "有关", "相关", "具体", "如下", "详见",
    "特别", "约定", "承诺", "声明", "确认", "同意", "不得", "应当", "必须",
    "可以", "无需", "除非", "若", "如", "因", "由", "向", "对", "为",
    "自然人", "联系人", "经办人", "负责人", "代表人", "签署人", "实控人",
    "高管", "员工", "人员", "客户", "用户", "供应商", "承包商", "合伙人",
    "总经", "商务", "市场", "运营", "销售", "采购", "行政", "人事", "法务",
    "风控", "合规官", "董秘", "总裁", "副总裁", "董事长", "副董事长",
    "总经理", "副总经理", "执行", "事务", "秘书", "助理", "顾问", "专家",
    "医生", "教授", "老师", "先生", "女士", "小姐", "同志", "居民", "公民",
    "护照", "证件", "号码", "邮箱", "电话", "手机", "传真", "邮编", "邮政",
    "编码", "开户行", "支行", "分行", "总行", "公章", "私章", "印章", "名章",
    "年", "月", "日", "第", "条", "款", "项", "章", "节", "页", "份",
    "无", "暂无", "空", "不适用", "同上", "略", "待定", "未填", "填写",
    "名称", "姓名", "性别", "民族", "出生", "年龄", "籍贯", "学历",
    "职务", "职位", "单位", "机构", "企业", "主体", "对象", "统一", "社会",
    "信用", "代码", "工商", "注册号", "税号", "纳税", "执照", "营业",
    "许可", "资格", "证书", "备案", "文号", "案号", "批复", "通知书",
    "确认书", "承诺函", "声明书", "委托书", "决议", "纪要", "报告", "意见",
    "方案", "计划", "清单", "目录", "明细", "汇总", "备注", "说明", "提示",
    "第一", "第二", "第三", "第四", "第五", "第六", "第七", "第八", "第九", "第十",
    "上述", "前述", "本条", "本款", "本项", "本节", "本章", "该等", "全部", "部分",
    "发行人", "联交所", "港交所", "上交所", "深交所", "北交所", "保荐人",
    "主承销商", "申报会计师", "签字律师", "签字会计师", "核心技术人员",
    "一致行动人", "控股股东", "关连人士", "关联方", "招股书", "招股说明书",
    "上市规则", "报告期", "独立董事", "非执行", "公司秘书",
    "张某", "李某", "王某", "刘某", "陈某", "赵某", "杨某", "黄某", "周某",
}

_COMMON_SURNAMES: Set[str] = set(
    "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜"
    "戚谢邹喻柏水窦章云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳酆鲍史唐"
    "费廉岑薛雷贺倪汤滕殷罗毕郝邬安常乐于时傅皮卞齐康伍余元卜顾孟平黄"
    "和穆萧尹姚邵湛汪祁毛禹狄米贝明臧计伏成戴谈宋茅庞熊纪舒屈项祝董梁"
    "杜阮蓝闵席季麻强贾路娄危江童颜郭梅盛林刁钟徐邱骆高夏蔡田樊胡凌霍"
    "虞万支柯昝管卢莫经房裘缪干解应宗丁宣邓郁单杭洪包诸左石崔吉钮龚程"
    "嵇邢滑裴陆荣翁荀羊於惠甄曲家封芮羿储靳汲邴糜松井段富巫乌焦巴弓牧"
    "隗山谷车侯宓蓬全郗班仰秋仲伊宫宁仇栾暴甘钭厉戎祖武符刘景詹束龙叶"
    "幸司韶郜黎蓟薄印宿白怀蒲邰从鄂索咸籍赖卓蔺屠蒙池乔阴郁胥能苍双闻"
    "莘党翟谭贡劳逄姬申扶堵冉宰郦雍却璩桑桂濮牛寿通边扈燕冀郏浦尚农温"
    "别庄晏柴瞿阎充慕连茹习宦艾鱼容向古易慎戈廖庾终暨居衡步都耿满弘匡"
    "国文寇广禄阙东欧殳沃利蔚越夔隆师巩厍聂晁勾敖融冷訾辛阚那简饶空曾"
    "毋沙乜养鞠须丰巢关蒯相查后荆红游竺权逯盖益桓公万俟司马上官欧阳夏"
    "侯诸葛闻人东方赫连皇甫尉迟公羊澹台公冶宗政濮阳淳于单于太叔申屠公"
    "孙仲孙轩辕令狐钟离宇文长孙慕容鲜于闾丘司徒司空亓官司寇"
    # Common Traditional Chinese surnames
    "張陳劉楊黃趙吳鄭孫許鄧謝羅韓蘇葉盧賈鍾韋莊譚賴蕭馬馮蔣沈歐蔡郭林何呂嚴華金魏陶姜戚鄒彭魯藍關溫簡"
)


def is_valid_cn_id_card(code: str) -> bool:
    """Validate 18-digit Mainland China ID card using GB 11643-1999 checksum."""
    code = code.upper()
    if len(code) != 18 or not code[:17].isdigit():
        return False
    total = sum(int(code[i]) * _ID_WEIGHTS[i] for i in range(17))
    expected = _ID_CHECK_CODES[total % 11]
    return code[17] == expected


def _clean_company_match(raw: str, start: int) -> tuple[str, int, int] | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    for sep in ("与", "和", "及"):
        if sep in cleaned:
            tail = cleaned.split(sep)[-1].strip()
            if len(tail) >= 4:
                cleaned = tail
    # Strip trailing legal-clause fragment such as "X公司同意将其持有的Y股份有限公司"
    clause_matches = list(_COMPANY_CLAUSE_SPLIT_RE.finditer(cleaned))
    if clause_matches:
        tail = cleaned[clause_matches[-1].end() :].strip()
        if len(tail) >= 4 and not re.fullmatch(
            r"(?:有限公司|股份有限公司|有限责任公司|合伙企业|有限合伙企业|律师事务所|会计师事务所|集团|商业银行|农村商业银行|研究院)",
            tail,
        ):
            cleaned = tail
    while True:
        new_cleaned = _COMPANY_PREFIX_STRIP.sub("", cleaned)
        if new_cleaned == cleaned:
            break
        cleaned = new_cleaned
    cleaned = cleaned.lstrip(" \t\r\n：:、，,。；;（(“\"'")
    if len(cleaned) < 4:
        return None
    offset = raw.find(cleaned)
    if offset < 0:
        return None
    if cleaned in {
        "有限公司", "股份有限公司", "有限责任公司", "合伙企业",
        "有限合伙企业", "律师事务所", "会计师事务所", "集团",
        "商业银行", "农村商业银行", "研究院",
    }:
        return None
    if re.fullmatch(r"(?:本|该|某|贵|各|我|上述|目标|标|母|子|分|总|关联)?(?:公司|集团|银行|事务所|企业|研究院)", cleaned):
        return None
    return cleaned, start + offset, start + offset + len(cleaned)


def _clean_en_company_match(raw: str, start: int) -> tuple[str, int, int] | None:
    cleaned = raw.strip()
    while True:
        new_cleaned = _EN_PREFIX_STRIP.sub("", cleaned)
        if new_cleaned == cleaned:
            break
        cleaned = new_cleaned
    cleaned = cleaned.strip(" ,;:")
    if len(cleaned) < 6:
        return None
    offset = raw.find(cleaned)
    if offset < 0:
        return None
    return cleaned, start + offset, start + offset + len(cleaned)


def _is_plausible_person_name(name: str, strict_surname: bool = False) -> bool:
    name = name.strip()
    if not (2 <= len(name) <= 4):
        return False
    if name in _LEGAL_PERSON_STOPWORDS:
        return False
    if len(name) >= 3 and name[:2] in {
        "合同", "协议", "甲方", "乙方", "公司", "有限", "股份", "董事", "监事",
        "法律", "银行", "账户", "金额", "地址", "住所", "日期", "法定", "委托",
        "受托", "出让", "受让", "签署", "发行", "上市", "保荐", "独立", "执行",
    }:
        return False
    if not re.fullmatch(r"[\u4e00-\u9fa5·]{2,4}", name):
        return False
    if strict_surname and name[0] not in _COMMON_SURNAMES and name[:2] not in _COMMON_SURNAMES:
        return False
    return True


def _resolve_overlaps(candidates: List[DetectedEntity]) -> List[DetectedEntity]:
    """Resolve overlapping spans by priority DESC, length DESC, start ASC."""
    if not candidates:
        return []
    ordered = sorted(
        candidates,
        key=lambda e: (
            -CATEGORY_PRIORITY.get(e.category, 0),
            -(e.end - e.start),
            e.start,
        ),
    )
    accepted: List[DetectedEntity] = []
    for cand in ordered:
        if any(not (cand.end <= ex.start or cand.start >= ex.end) for ex in accepted):
            continue
        accepted.append(cand)
    accepted.sort(key=lambda e: (e.start, e.end))
    return accepted


def detect_entities(
    text: str,
    options: RedactionOptions | None = None,
    context_hint: str = "",
    extra_aliases: Optional[Dict[str, str]] = None,
) -> List[DetectedEntity]:
    """Detect sensitive entities in text according to RedactionOptions."""
    if not text:
        return []
    opts = options or RedactionOptions()
    enabled: Set[EntityCategory] = set(opts.categories)
    excluded: Set[str] = {v.strip() for v in opts.excluded_values if v and v.strip()}
    use_whitelist = opts.enable_whitelist

    protected_spans: List[tuple[int, int]] = []
    if use_whitelist:
        if _HAS_CJK_RE.search(text):
            if _WHITELIST_CJK_RE is not None:
                for m in _WHITELIST_CJK_RE.finditer(text):
                    protected_spans.append((m.start(), m.end()))
            for m in _JUDICIAL_WHITELIST_RE.finditer(text):
                protected_spans.append((m.start(), m.end()))
        if _WHITELIST_ASCII_RE is not None:
            for m in _WHITELIST_ASCII_RE.finditer(text):
                protected_spans.append((m.start(), m.end()))

    candidates: List[DetectedEntity] = []

    def _allowed(val: str) -> bool:
        if val in excluded:
            return False
        if use_whitelist and is_whitelisted_entity(val):
            return False
        return True

    def _overlaps_protected(s: int, e: int) -> bool:
        return any(not (e <= ps or s >= pe) for ps, pe in protected_spans)

    # 1. Custom terms (cached combined regex)
    if opts.custom_terms and EntityCategory.CUSTOM in enabled:
        terms_key = tuple(sorted({t.strip() for t in opts.custom_terms if t and t.strip() and t.strip() not in excluded}))
        custom_re = _compile_terms_regex(terms_key, ascii_boundary=False)
        if custom_re is not None:
            for m in custom_re.finditer(text):
                candidates.append(
                    DetectedEntity(
                        category=EntityCategory.CUSTOM,
                        value=m.group(0),
                        start=m.start(),
                        end=m.end(),
                        source="custom",
                    )
                )

    # 2. Validated 18-digit Mainland ID card
    if EntityCategory.ID_CARD in enabled:
        for m in _ID_CARD_RE.finditer(text):
            val = m.group(1)
            if val not in excluded and is_valid_cn_id_card(val):
                candidates.append(
                    DetectedEntity(
                        category=EntityCategory.ID_CARD,
                        value=val,
                        start=m.start(1),
                        end=m.end(1),
                        source="regex+checksum",
                    )
                )

    # 3. HKID, Passport, Return Permit
    if EntityCategory.HK_PASSPORT_ID in enabled:
        for m in _HKID_RE.finditer(text):
            val = m.group(1).strip()
            if val not in excluded:
                candidates.append(
                    DetectedEntity(
                        category=EntityCategory.HK_PASSPORT_ID,
                        value=val,
                        start=m.start(1),
                        end=m.end(1),
                        source="regex_hkid",
                    )
                )
        for m in _PASSPORT_CONTEXT_RE.finditer(text):
            val = m.group(1).strip()
            if val not in excluded and any(ch.isdigit() for ch in val):
                candidates.append(
                    DetectedEntity(
                        category=EntityCategory.HK_PASSPORT_ID,
                        value=val,
                        start=m.start(1),
                        end=m.end(1),
                        source="context_passport",
                    )
                )

    # 4. Unified Social Credit Code (USCC)
    if EntityCategory.USCC in enabled:
        for m in _USCC_RE.finditer(text):
            val = m.group(1)
            if val not in excluded:
                candidates.append(
                    DetectedEntity(
                        category=EntityCategory.USCC,
                        value=val,
                        start=m.start(1),
                        end=m.end(1),
                        source="regex",
                    )
                )

    # 5. Court / Arbitration Case Numbers (PRC + HK)
    if EntityCategory.CASE_NUMBER in enabled:
        for pat in (_PRC_CASE_RE, _HK_CASE_RE):
            for m in pat.finditer(text):
                val = m.group(0).strip()
                if val not in excluded:
                    candidates.append(
                        DetectedEntity(
                            category=EntityCategory.CASE_NUMBER,
                            value=val,
                            start=m.start(0),
                            end=m.end(0),
                            source="regex_case",
                        )
                    )

    # 6. IP / Patent / Software Copyright / Real Estate Certificate Numbers
    if EntityCategory.IP_CERT_NO in enabled:
        for pat in (_PATENT_RE, _SOFT_COPYRIGHT_RE, _REAL_ESTATE_CERT_RE):
            for m in pat.finditer(text):
                val = m.group(0).strip()
                if val not in excluded:
                    candidates.append(
                        DetectedEntity(
                            category=EntityCategory.IP_CERT_NO,
                            value=val,
                            start=m.start(0),
                            end=m.end(0),
                            source="regex_cert",
                        )
                    )

    # 6b. Lawyer practice license number
    if EntityCategory.LAWYER_LICENSE in enabled:
        for m in _LAWYER_LICENSE_RE.finditer(text):
            val = m.group(1).strip()
            if val not in excluded:
                candidates.append(
                    DetectedEntity(
                        category=EntityCategory.LAWYER_LICENSE,
                        value=val,
                        start=m.start(1),
                        end=m.end(1),
                        source="context_lawyer_license",
                    )
                )

    # 6c. PRC license plate
    if EntityCategory.LICENSE_PLATE in enabled:
        for m in _LICENSE_PLATE_RE.finditer(text):
            val = m.group(1).strip()
            if val not in excluded:
                candidates.append(
                    DetectedEntity(
                        category=EntityCategory.LICENSE_PLATE,
                        value=val,
                        start=m.start(1),
                        end=m.end(1),
                        source="regex_plate",
                    )
                )

    # 7. Email
    if EntityCategory.EMAIL in enabled:
        for m in _EMAIL_RE.finditer(text):
            val = m.group(1)
            if val not in excluded:
                candidates.append(
                    DetectedEntity(
                        category=EntityCategory.EMAIL,
                        value=val,
                        start=m.start(1),
                        end=m.end(1),
                        source="regex",
                    )
                )

    # 8. Context-aware bank account (inline label OR adjacent table-cell hint)
    if EntityCategory.BANK_ACCOUNT in enabled:
        for m in _BANK_CONTEXT_RE.finditer(text):
            raw = m.group(1).strip()
            digits_only = re.sub(r"[\s-]", "", raw)
            if 12 <= len(digits_only) <= 22 and raw not in excluded:
                candidates.append(
                    DetectedEntity(
                        category=EntityCategory.BANK_ACCOUNT,
                        value=raw,
                        start=m.start(1),
                        end=m.end(1),
                        source="context_regex",
                    )
                )
        if context_hint and _BANK_LABEL_HINT_RE.search(context_hint):
            for m in _STANDALONE_BANK_RE.finditer(text):
                raw = m.group(1).strip()
                digits_only = re.sub(r"[\s-]", "", raw)
                if 12 <= len(digits_only) <= 22 and raw not in excluded:
                    candidates.append(
                        DetectedEntity(
                            category=EntityCategory.BANK_ACCOUNT,
                            value=raw,
                            start=m.start(1),
                            end=m.end(1),
                            source="cell_hint_regex",
                        )
                    )

    # 9. Phone / mobile (+86 / landline / +852)
    if EntityCategory.PHONE in enabled:
        for m in _PHONE_RE.finditer(text):
            val = m.group(1).strip()
            if val not in excluded:
                candidates.append(
                    DetectedEntity(
                        category=EntityCategory.PHONE,
                        value=val,
                        start=m.start(1),
                        end=m.end(1),
                        source="regex",
                    )
                )

    # 10. Amount / shares (optional)
    if EntityCategory.AMOUNT in enabled:
        for m in _AMOUNT_RE.finditer(text):
            val = m.group(0).strip()
            if val not in excluded:
                candidates.append(
                    DetectedEntity(
                        category=EntityCategory.AMOUNT,
                        value=val,
                        start=m.start(0),
                        end=m.end(0),
                        source="regex",
                    )
                )

    # 11. Company / institution names (Chinese + English/offshore)
    if EntityCategory.COMPANY in enabled:
        for m in _COMPANY_SUFFIX_RE.finditer(text):
            cleaned = _clean_company_match(m.group(1), m.start(1))
            if not cleaned:
                continue
            val, s, e = cleaned
            if not _allowed(val):
                continue
            candidates.append(
                DetectedEntity(
                    category=EntityCategory.COMPANY,
                    value=val,
                    start=s,
                    end=e,
                    source="lexicon_regex",
                )
            )
        for m in _EN_COMPANY_RE.finditer(text):
            cleaned = _clean_en_company_match(m.group(1), m.start(1))
            if not cleaned:
                continue
            val, s, e = cleaned
            if not _allowed(val):
                continue
            candidates.append(
                DetectedEntity(
                    category=EntityCategory.COMPANY,
                    value=val,
                    start=s,
                    end=e,
                    source="en_company_regex",
                )
            )

    # 12. Extracted defined aliases (cached combined regex)
    if extra_aliases and EntityCategory.DEFINED_ALIAS in enabled:
        alias_key = tuple(sorted(a for a in extra_aliases.keys() if _allowed(a)))
        alias_re = _compile_terms_regex(alias_key, ascii_boundary=True)
        if alias_re is not None:
            for m in alias_re.finditer(text):
                candidates.append(
                    DetectedEntity(
                        category=EntityCategory.DEFINED_ALIAS,
                        value=m.group(0),
                        start=m.start(0),
                        end=m.end(0),
                        source="defined_alias",
                    )
                )

    # 13. Address (context-anchored)
    if EntityCategory.ADDRESS in enabled:
        for m in _ADDRESS_CONTEXT_RE.finditer(text):
            val = m.group(1).strip()
            if len(val) < 6 or val in excluded:
                continue
            if val.endswith(("有限公司", "律师事务所", "会计师事务所")):
                continue
            candidates.append(
                DetectedEntity(
                    category=EntityCategory.ADDRESS,
                    value=val,
                    start=m.start(1),
                    end=m.end(1),
                    source="context_regex",
                )
            )

    # 14. Person names (Chinese + English IPO role anchors + jieba nr)
    if EntityCategory.PERSON in enabled:
        for m in _PERSON_CONTEXT_RE.finditer(text):
            val = m.group(1).strip()
            if val not in excluded and _is_plausible_person_name(val, strict_surname=False):
                candidates.append(
                    DetectedEntity(
                        category=EntityCategory.PERSON,
                        value=val,
                        start=m.start(1),
                        end=m.end(1),
                        source="context_regex",
                    )
                )

        for pat in (_EN_PERSON_TITLE_RE, _EN_PERSON_ROLE_RE):
            for m in pat.finditer(text):
                val = m.group(1).strip()
                if val in excluded or val.lower() in _EN_PERSON_STOPWORDS:
                    continue
                candidates.append(
                    DetectedEntity(
                        category=EntityCategory.PERSON,
                        value=val,
                        start=m.start(1),
                        end=m.end(1),
                        source="en_person_regex",
                    )
                )

        # Lightweight local NER via lazy-loaded jieba POS tagging on cached CJK chunks only
        if _HAS_CJK_RE.search(text):
            for cm in _CJK_CHUNK_RE.finditer(text):
                base = cm.start()
                for word, rel_s, rel_e in _nr_in_chunk(cm.group(0)):
                    if word not in excluded and _is_plausible_person_name(word, strict_surname=True):
                        candidates.append(
                            DetectedEntity(
                                category=EntityCategory.PERSON,
                                value=word,
                                start=base + rel_s,
                                end=base + rel_e,
                                source="jieba_nr",
                            )
                        )

    return [
        ent
        for ent in _resolve_overlaps(candidates)
        if ent.category == EntityCategory.CUSTOM or not _overlaps_protected(ent.start, ent.end)
    ]
