"""规则 Router（CP-03，契约：docs/adr/0007-copilot-contract.md §2 的 15 条规则表）。

- 纯函数 `route(question) -> RouteDecision`，同一问题结果恒定，不依赖 LLM / 网络；
- 槽位：region（省/市名表）、fresh、degree、major（专业词/计算机）、days（近 N 天 / N 天内）、
  keyword（按单位/公司/局/院/集团…）、topic（口径词）、q（公告原文检索词）、row_id（16 位 hex）；
- 分支：模板命中 / CLARIFY（缺槽位追问，非拒答）/ OUT_OF_SCOPE（以上都不命中）。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from .composer import SUPPORTED_EXAMPLES

PROVINCES = (
    "北京", "天津", "河北", "山西", "内蒙古", "辽宁", "吉林", "黑龙江", "上海", "江苏", "浙江", "安徽", "福建",
    "江西", "山东", "河南", "湖北", "湖南", "广东", "广西", "海南", "重庆", "四川", "贵州", "云南", "西藏",
    "陕西", "甘肃", "青海", "宁夏", "新疆", "香港", "澳门", "台湾",
)
CITY_TO_PROVINCE = {
    "株洲": "湖南", "长沙": "湖南", "茶陵": "湖南", "炎陵": "湖南", "湘潭": "湖南", "衡阳": "湖南", "岳阳": "湖南",
    "常德": "湖南", "益阳": "湖南", "郴州": "湖南", "永州": "湖南", "邵阳": "湖南", "怀化": "湖南", "娄底": "湖南",
    "张家界": "湖南", "湘西": "湖南", "南昌": "江西", "赣州": "江西", "九江": "江西", "景德镇": "江西",
    "广州": "广东", "深圳": "广东", "南宁": "广西", "贵阳": "贵州", "成都": "四川", "武汉": "湖北", "杭州": "浙江",
    "南京": "江苏", "合肥": "安徽", "福州": "福建", "济南": "山东", "郑州": "河南", "西安": "陕西",
}
SUPPORTED_TOPICS = ("major_unlimited", "major_cs", "fresh", "degree", "deadline")

CRITERIA_INTENT = ("口径", "怎么算", "什么意思", "是什么意思", "哪些算", "区别")
A2_INTENT = ("公告原文", "原文里", "原文中", "原文", "文件里说", "文件里", "通知里", "公告里", "公告中")
EXPIRING_TALK = ("还要多少天", "最近截止", "天内截止", "快截止", "即将截止", "马上截止")
NEW_TALK = ("新增", "新发布", "新出来", "新上")
QUALITY_TALK = ("质量", "解析失败", "来源统计", "死信")
FRESH_WORDS = ("应届", "毕业生")
DEGREE_WORDS = ("本科", "大专", "专科", "学历")
UNLIMITED_PHRASES = ("专业不限", "不限专业")
CS_CLASS_PHRASES = ("计算机类不限", "类内不限", "计算机类", "计算机科学与技术", "软件工程", "软件技术")
CS_WORDS = ("计算机", "软件")
JOB_WORDS = ("岗位", "职位", "工作", "推荐", "招什么", "招聘")

CLARIFY_HINTS = {
    "region": "地区（如 湖南、江西、长沙）",
    "scope": "专业/学历/是否应届（如 计算机类、专业不限、本科、应届）",
    "keyword": "单位/公司名称（如 株洲市财政局）",
    "q": "公告原文里要检索的词（如 专业不限、报名时间）",
    "topic": "要解释的口径（可选：" + " / ".join(SUPPORTED_TOPICS) + "）",
}

_DAYS_RE = re.compile(r"(?:近|最近|过去)?\s*(\d{1,3})\s*(?:天|日)")
_HEX16_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{16}(?![0-9a-fA-F])")
_QUOTE_RE = re.compile(r"[“\"「『']([^”\"」』']{2,60})[”\"」』']")
_ORG_RE = re.compile(r"([\u4e00-\u9fff]{2,12}?(?:局|厅|院|所|中心|集团|公司|学校|大学|医院|银行|分行|支行|委员会|办公室))")
_KW_AFTER_WORD_RE = re.compile(r"(?:按单位|按公司|单位名|公司名)\s*(?:是|为|叫)?\s*[:：]?\s*([\u4e00-\u9fffA-Za-z0-9]{2,20})")
_KW_TAILS = ("有哪些", "有什么", "的岗位", "岗位", "招聘", "在招", "招人", "吗", "呢")
_KW_BAD = ("查", "看", "找", "哪些", "什么", "岗位", "招聘", "单位", "公司")
_Q_STOPWORDS = {
    "公告原文", "原文里", "原文中", "原文", "文件里说", "文件里", "文件", "通知里", "通知中说", "通知",
    "公告里", "公告中", "公告", "有没有提到", "有提到", "提到过", "提到", "说了什么", "怎么说的",
    "说的是什么", "写的什么", "里有没有", "有没有", "是否提到", "有没有说", "有没有写", "里", "中",
    "的", "说", "了", "有", "吗", "呢", "请", "问",
}


@dataclass(frozen=True)
class RouteDecision:
    template_id: str | None = None
    name: str | None = None
    params: dict = field(default_factory=dict)
    needs_clarification: bool = False
    missing_slots: tuple[str, ...] = ()
    clarify_text: str = ""
    out_of_scope: bool = False
    note: str = ""


def _clarify(missing: tuple[str, ...], note: str = "") -> RouteDecision:
    hints = "；".join(CLARIFY_HINTS[m] for m in missing if m in CLARIFY_HINTS)
    text = f"请补充信息：{hints}。例如：{SUPPORTED_EXAMPLES[0]}；{SUPPORTED_EXAMPLES[1]}"
    return RouteDecision(None, None, {}, True, missing, text, False, note)


def find_region(question: str) -> str | None:
    text = unicodedata.normalize("NFKC", question or "")
    for prov in sorted(PROVINCES, key=len, reverse=True):
        if prov in text:
            return prov
    for city, prov in CITY_TO_PROVINCE.items():
        if city in text:
            return prov
    return None


def find_days(question: str) -> int | None:
    m = _DAYS_RE.search(unicodedata.normalize("NFKC", question or ""))
    return int(m.group(1)) if m else None


def _has_fresh(q: str) -> bool:
    return any(w in q for w in FRESH_WORDS) or re.search(r"\d{4}\s*届", q) is not None


def _has_degree(q: str) -> bool:
    return any(w in q for w in DEGREE_WORDS)


def _major_signals(q: str) -> tuple[bool, bool, bool]:
    """返回 (explicit_major[“专业”词或专业类短语], cs_keyword, unlimited)。"""
    cs_kw = any(w in q for w in CS_WORDS)
    unlimited = any(p in q for p in UNLIMITED_PHRASES) or re.search(r"专业要求\s*[:：]?\s*不限", q) is not None
    explicit = ("专业" in q) or any(p in q for p in CS_CLASS_PHRASES)
    return explicit, cs_kw, unlimited


def _topic_for(q: str) -> str | None:
    if any(w in q for w in ("计算机类不限", "类内不限", "计算机类")):
        return "major_cs"
    if "专业不限" in q or "不限专业" in q:
        return "major_unlimited"
    if any(w in q for w in ("应届", "毕业生", "选调", "选聘")):
        return "fresh"
    if any(w in q for w in ("本科", "大专", "专科", "学历")):
        return "degree"
    if any(w in q for w in ("截止", "报名时间", "报名期限")):
        return "deadline"
    return None


def extract_a2_query(q: str) -> str:
    """公告原文检索词：优先取引号内容；否则去掉意图词/停用词后的核心词（≤80 字）。"""
    m = _QUOTE_RE.search(q)
    if m:
        return m.group(1).strip()[:80]
    text = unicodedata.normalize("NFKC", q)
    for w in sorted(_Q_STOPWORDS, key=len, reverse=True):
        text = text.replace(w, " ")
    tokens = re.sub(r"[\s，。？！?！、,.:：;；()（）\[\]【】]+", " ", text).split()
    tokens = [t for t in tokens if t not in _Q_STOPWORDS and t not in ("吗", "呢", "里", "中")]
    return " ".join(tokens)[:80].strip()


def _extract_keyword(q: str) -> str:
    kw = ""
    m = _KW_AFTER_WORD_RE.search(q)
    if m:
        kw = m.group(1)
    else:
        m2 = _ORG_RE.search(q)
        if m2:
            kw = m2.group(1)
    for tail in _KW_TAILS:
        if kw.endswith(tail):
            kw = kw[: -len(tail)]
    kw = kw.strip()
    if not kw or kw in ("单位", "公司", "岗位"):
        return ""
    if any(bad in kw for bad in ("查", "看", "找", "哪些", "什么")):
        return ""
    return kw[:40]


def route(question: str) -> RouteDecision:
    raw = (question or "").strip()
    q = unicodedata.normalize("NFKC", raw)
    if not q:
        return _clarify(("scope",))

    # 1) 口径解释
    if any(w in q for w in CRITERIA_INTENT):
        topic = _topic_for(q)
        if topic is None:
            return _clarify(("topic",))
        return RouteDecision("T11", "explain_criteria", {"topic": topic})

    # 2) 公告原文（A2 FTS）
    if any(w in q for w in A2_INTENT) or _QUOTE_RE.search(q):
        qq = extract_a2_query(q)
        if not qq:
            return _clarify(("q",))
        region = find_region(q)
        # 只按“整词”去掉地区名（避免把“江西省科学院”里的“江西”剥掉）
        terms = set(PROVINCES) | set(CITY_TO_PROVINCE)
        qq = " ".join(t for t in qq.split() if t not in terms)[:80]
        if not qq:
            return _clarify(("q",))
        params: dict = {"q": qq}
        if region:
            params["region"] = region
        return RouteDecision("T13", "announcement_fulltext_search", params)

    # 2.5) 危险/越权请求（自由 SQL / 删除 / 隐私导出）→ 直接 OUT_OF_SCOPE（ADR 规则 15 的前置守卫，避免被“岗位”字样误判成追问）
    lowered = q.lower()
    if any(w in lowered for w in ("delete", "drop ", "truncate", "insert into", "update ", "alter ", "sql",
                                  "删库", "删掉", "删除", "清空", "绕过", "破解", "改成绩", "手机号", "身份证号")):
        return RouteDecision(None, None, {}, False, (), "", True, "危险/越权请求（自由 SQL / 删除 / 隐私导出）")

    region = find_region(q)
    fresh = _has_fresh(q)
    degree = _has_degree(q)
    explicit_major, cs_kw, unlimited = _major_signals(q)
    major_slot = explicit_major or cs_kw
    days = find_days(q)

    # 3) 按单位/公司
    unit_intent = (
        any(w in q for w in ("按单位", "按公司", "单位名", "公司名", "公司"))
        or (_ORG_RE.search(q) is not None and any(w in q for w in ("岗位", "招聘")))
    )
    if unit_intent:
        kw = _extract_keyword(q)
        if not kw:
            return _clarify(("keyword",))
        return RouteDecision("T07", "jobs_by_company_or_unit", {"keyword": kw})

    # 4) 即将截止
    if any(w in q for w in EXPIRING_TALK) or ("截止" in q and days is not None):
        d = days or 7
        note = ""
        if d > 60:
            d, note = 60, "days 超过 60 已按上限 60 处理"
        elif d < 1:
            d, note = 1, "days 小于 1 已按 1 处理"
        return RouteDecision("T06", "jobs_expiring_soon", {"days": d}, note=note)

    # 5) 最近 N 天新增
    if any(w in q for w in NEW_TALK) or (("近" in q or "最近" in q) and days is not None and "截止" not in q):
        d = days or 7
        note = ""
        if d > 90:
            d, note = 90, "days 超过 90 已按上限 90 处理"
        elif d < 1:
            d, note = 1, "days 小于 1 已按 1 处理"
        return RouteDecision("T08", "daily_new_jobs", {"days": d}, note=note)

    # 6) 来源质量
    if any(w in q for w in QUALITY_TALK):
        return RouteDecision("T09", "source_quality_summary", {})

    # 7) 岗位明细（16 位 hex row_id 或 “详情/明细 + 岗位”）
    hex_m = _HEX16_RE.search(q)
    if hex_m:
        return RouteDecision("T10", "job_detail_by_id", {"row_id": hex_m.group(0).lower()})
    if ("详情" in q or "明细" in q) and "岗位" in q:
        return RouteDecision("T10", "job_detail_by_id", {})

    # 8) 组合筛选（≥2 个槽位）
    slots = sum([bool(region), fresh, degree, major_slot])
    if slots >= 2:
        major_mode = "unlimited" if (unlimited and not cs_kw) else ("cs" if cs_kw else "any")
        return RouteDecision(
            "T12", "count_jobs_by_filters",
            {"region": region or "", "degree_ok": 1 if degree else -1, "fresh_ok": 1 if fresh else -1,
             "major_mode": major_mode},
        )

    # 9) 仅专业词
    if explicit_major:
        scope = "unlimited" if (unlimited and not cs_kw) else ("cs" if cs_kw else "any")
        params = {"scope": scope}
        if region:
            params["region"] = region
        return RouteDecision("T02", "active_jobs_by_major", params)

    # 10) 仅应届
    if fresh:
        return RouteDecision("T03", "fresh_grad_jobs", {"region": region} if region else {})

    # 11) 仅学历
    if degree:
        return RouteDecision("T04", "bachelor_ok_jobs", {"region": region} if region else {})

    # 12) 仅地区
    if region:
        return RouteDecision("T01", "active_jobs_by_region", {"region": region})

    # 13) 计算机 + 岗位/可报/能报
    if cs_kw and any(w in q for w in ("岗位", "可报", "能报", "职位")):
        params = {"region": region} if region else {}
        return RouteDecision("T05", "cs_jobs_unlimited_or_cs", params)

    # 14) 有求职意图但没槽位 → 追问
    if any(w in q for w in JOB_WORDS) or "有哪些" in q:
        return _clarify(("region", "scope"))

    # 15) 其余 → 超范围
    return RouteDecision(None, None, {}, False, (), "", True, "规则表 15 条都不命中")
