"""T01–T12：招聘数据查询模板（CP-01，契约见 services/copilot/contracts/tools.contract.json / ADR-0007）。

- 所有 SQL 只读单条 SELECT，参数命名绑定（`:name`），不含分号/注释，过 check_select_only；
- 每条结果都带 row_id / source_url / data_as_of（缺列会被 composer 判 NO_CITATION）；
- SQL 按 sqlite dev 执行器（ReadOnlyExecutor）书写：日期用 date()/substr，不用 DuckDB 的 :: 语法；
- 生产切 DuckDB 时只需替换执行器连接，模板集合与参数契约不变（T08 的 date('now', …) 在 DuckDB 换 current_date 表达式即可）。
"""
from __future__ import annotations

import sqlite3

from hermes_platform.errors import InvalidParamError

from .tools import ParamSpec, ToolRegistry, ToolSpec

GLOSSARY_SOURCE_URL = "docs/adr/0005-data-model.md#3"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS mart_jobs_active (
    row_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_url TEXT NOT NULL,
    region TEXT NOT NULL,
    unit TEXT NOT NULL,
    name TEXT NOT NULL,
    headcount INTEGER,
    degree_ok INTEGER NOT NULL,
    fresh_ok INTEGER NOT NULL,
    major_unlimited INTEGER NOT NULL,
    major_cs INTEGER NOT NULL,
    match INTEGER NOT NULL,
    publish_date TEXT,
    deadline TEXT,
    days_to_deadline INTEGER,
    needs_manual_review INTEGER NOT NULL DEFAULT 0,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    data_as_of TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mart_data_quality (
    stat_date TEXT NOT NULL,
    source TEXT NOT NULL,
    fetched_count INTEGER NOT NULL,
    parsed_count INTEGER NOT NULL,
    parse_fail_rate REAL NOT NULL,
    missing_rate REAL NOT NULL,
    duplicate_rate REAL NOT NULL,
    dead_letter_open INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS positions (
    dedupe_key TEXT PRIMARY KEY,
    announcement_url TEXT NOT NULL,
    source TEXT NOT NULL,
    region TEXT,
    unit TEXT NOT NULL,
    name TEXT NOT NULL,
    education_raw TEXT,
    major_raw TEXT,
    target_raw TEXT
);
CREATE TABLE IF NOT EXISTS criteria_glossary (
    row_id TEXT PRIMARY KEY,
    topic TEXT NOT NULL UNIQUE,
    rule_text TEXT NOT NULL,
    source_url TEXT NOT NULL,
    data_as_of TEXT NOT NULL
);
"""

# 口径解释文本（与 ADR-0005 / criteria.py 规则逐字一致；T11 查这张静态表，不查业务数据）
CRITERIA_GLOSSARY: tuple[tuple[str, str], ...] = (
    (
        "major_unlimited",
        "专业不限：专业要求写“专业不限/不限专业/专业要求:不限”（或整串只有“不限/无”）才算；"
        "写“计算机类不限/类内不限/工学类不限/电子信息类不限”不算专业不限。",
    ),
    (
        "major_cs",
        "计算机类可报：专业写“计算机类不限/类内不限/工学类不限/电子信息类不限”，"
        "或列出计算机相关专业（计算机、软件工程、软件技术、网络工程、信息安全、网络空间安全、电子信息、"
        "数据科学、人工智能、物联网、数字媒体技术）任一，即算；专业不限的岗位不算 major_cs，用 match 表达。",
    ),
    (
        "fresh",
        "应届可报：文本含“应届/高校毕业生/毕业生/20xx届/20xx—20xx届”；"
        "出现“选聘/选调/遴选/调动/在职在编/在编人员/在编在职”一律不算应届可报。",
    ),
    (
        "degree",
        "本科可报：含“本科及以上/本科或以上/大学本科以上/大专及以上/学历不限”，或出现“本科”字样；"
        "“仅限硕士/仅限博士/硕士及以上/研究生/博士研究生/高层次人才引进（博士，无本科放宽）”不算。",
    ),
    (
        "deadline",
        "报名截止：报名时间区间（至/到/—/–/~/～ 或“报名时间/起止”）取后一个日期；"
        "只有一个日期且含“截止”取该日期；无法解析则 deadline 为空 = 默认在报并标记待人工确认（不等于“快截止”）。",
    ),
)

DEFAULT_DATA_AS_OF = "2026-12-20"
DEFAULT_GLOSSARY_AS_OF = "2026-12-20"


def init_schema(conn: sqlite3.Connection, *, data_as_of: str = DEFAULT_DATA_AS_OF, seed_glossary: bool = True) -> None:
    """建 sqlite dev 表 + 口径词条（测试 / 本地演示用）。"""
    conn.executescript(SCHEMA_SQL)
    if seed_glossary:
        for topic, rule_text in CRITERIA_GLOSSARY:
            conn.execute(
                "INSERT OR REPLACE INTO criteria_glossary (row_id, topic, rule_text, source_url, data_as_of)"
                " VALUES (?,?,?,?,?)",
                (f"criteria:{topic}", topic, rule_text, GLOSSARY_SOURCE_URL, data_as_of),
            )
    conn.commit()


_ORDER_DEADLINE = "ORDER BY (deadline IS NULL), deadline, row_id"


def _t01() -> ToolSpec:
    return ToolSpec(
        template_id="T01",
        name="active_jobs_by_region",
        description="按地区查询在报岗位（region 为空=全国）",
        sql=(
            "SELECT row_id, name, unit, region, headcount, deadline, days_to_deadline, source_url, data_as_of"
            " FROM mart_jobs_active WHERE (:region = '' OR region = :region)"
            f" {_ORDER_DEADLINE}"
        ),
        params=(ParamSpec(name="region", type="str", required=False, default="", max_length=20),),
        max_rows=20,
        criteria_note="在报 = mart_jobs_active（deadline 为空默认在报，needs_manual_review=1）；不返回已过期岗位",
    )


def _t02() -> ToolSpec:
    return ToolSpec(
        template_id="T02",
        name="active_jobs_by_major",
        description="按专业口径查询：scope=cs（计算机类，含“计算机类不限”）/ unlimited（明确“专业不限”）/ any（计算机能报）",
        sql=(
            "SELECT row_id, name, unit, region, major_unlimited, major_cs, match, deadline, source_url, data_as_of"
            " FROM mart_jobs_active WHERE (:region = '' OR region = :region)"
            " AND ((:scope = 'cs' AND major_cs = 1) OR (:scope = 'unlimited' AND major_unlimited = 1)"
            " OR (:scope = 'any' AND match = 1))"
            f" {_ORDER_DEADLINE}"
        ),
        params=(
            ParamSpec(name="scope", type="str", required=True, enum=("cs", "unlimited", "any")),
            ParamSpec(name="region", type="str", required=False, default="", max_length=20),
        ),
        max_rows=20,
        criteria_note="scope=cs 命中 major_cs=1（含“计算机类不限”）；scope=unlimited 仅明确“专业不限”；两者不可混用",
    )


def _t03() -> ToolSpec:
    return ToolSpec(
        template_id="T03",
        name="fresh_grad_jobs",
        description="应届可报岗位（fresh_ok=1 且在报）",
        sql=(
            "SELECT row_id, name, unit, region, degree_ok, fresh_ok, deadline, source_url, data_as_of"
            " FROM mart_jobs_active WHERE fresh_ok = 1 AND (:region = '' OR region = :region)"
            f" {_ORDER_DEADLINE}"
        ),
        params=(ParamSpec(name="region", type="str", required=False, default="", max_length=20),),
        max_rows=20,
        criteria_note="fresh_ok=1 来自 parse_fresh；含 选聘/选调/遴选/调动/在职在编 的公告必为 0",
    )


def _t04() -> ToolSpec:
    return ToolSpec(
        template_id="T04",
        name="bachelor_ok_jobs",
        description="本科可报岗位（degree_ok=1）",
        sql=(
            "SELECT row_id, name, unit, region, degree_ok, deadline, source_url, data_as_of"
            " FROM mart_jobs_active WHERE degree_ok = 1 AND (:region = '' OR region = :region)"
            f" {_ORDER_DEADLINE}"
        ),
        params=(ParamSpec(name="region", type="str", required=False, default="", max_length=20),),
        max_rows=20,
        criteria_note="degree_ok=1 含 本科及以上/大专及以上/学历不限/出现本科；纯硕博/高层次（无本科放宽）=0",
    )


def _t05() -> ToolSpec:
    return ToolSpec(
        template_id="T05",
        name="cs_jobs_unlimited_or_cs",
        description="计算机相关可报：major_cs=1 或 major_unlimited=1（分开展示两个口径列）",
        sql=(
            "SELECT row_id, name, unit, region, major_unlimited, major_cs, match, deadline, source_url, data_as_of"
            " FROM mart_jobs_active WHERE match = 1 AND (:region = '' OR region = :region)"
            " ORDER BY major_unlimited DESC, (deadline IS NULL), deadline, row_id"
        ),
        params=(ParamSpec(name="region", type="str", required=False, default="", max_length=20),),
        max_rows=20,
        criteria_note="回答必须分开展示 major_unlimited 与 major_cs 计数（“专业不限”≠“计算机类不限”）",
    )


def _t06() -> ToolSpec:
    return ToolSpec(
        template_id="T06",
        name="jobs_expiring_soon",
        description="N 天内截止的在报岗位（days_to_deadline 在 [0, days]）",
        sql=(
            "SELECT row_id, name, unit, region, deadline, days_to_deadline, source_url, data_as_of"
            " FROM mart_jobs_active WHERE deadline IS NOT NULL AND days_to_deadline BETWEEN 0 AND :days"
            " ORDER BY deadline, row_id"
        ),
        params=(ParamSpec(name="days", type="int", required=False, default=7, min_value=1, max_value=60),),
        max_rows=20,
        criteria_note="deadline 为 NULL 的岗位不进入“即将截止”（未知不等于快截止）",
    )


def _t07() -> ToolSpec:
    return ToolSpec(
        template_id="T07",
        name="jobs_by_company_or_unit",
        description="按单位/公司关键词查询（参数化 LIKE，长度受限）",
        sql=(
            "SELECT row_id, name, unit, region, deadline, source_url, data_as_of"
            " FROM mart_jobs_active WHERE unit LIKE '%' || :keyword || '%'"
            f" {_ORDER_DEADLINE}"
        ),
        params=(ParamSpec(name="keyword", type="str", required=True, max_length=40),),
        max_rows=20,
        criteria_note="关键词走参数绑定不做拼接；空关键词按 INVALID_PARAM（调用方用 validate_params_strict）",
    )


def _t08() -> ToolSpec:
    return ToolSpec(
        template_id="T08",
        name="daily_new_jobs",
        description="最近 N 天新增岗位（按 first_seen 日期窗口）",
        sql=(
            "SELECT row_id, name, unit, region, date(first_seen) AS first_seen_date, source_url, data_as_of"
            " FROM mart_jobs_active"
            " WHERE date(first_seen) >= date('now', printf('-%d days', :days))"
            " ORDER BY first_seen DESC, row_id"
        ),
        params=(ParamSpec(name="days", type="int", required=False, default=7, min_value=1, max_value=90),),
        max_rows=20,
        criteria_note="以 mart_jobs_active.first_seen 为准（与 mart_jobs_daily.new_count 对账）",
    )


def _t09() -> ToolSpec:
    return ToolSpec(
        template_id="T09",
        name="source_quality_summary",
        description="按来源看解析失败率/缺失率/重复率/死信数（读 mart_data_quality 最新一天）",
        sql=(
            "SELECT 'quality:' || q.source AS row_id, q.source, q.fetched_count, q.parsed_count,"
            " q.parse_fail_rate, q.missing_rate, q.duplicate_rate, q.dead_letter_open,"
            " q.stat_date AS data_as_of,"
            " (SELECT u.source_url FROM mart_jobs_active u WHERE u.source = q.source ORDER BY u.row_id LIMIT 1) AS source_url"
            " FROM mart_data_quality q"
            " WHERE q.stat_date = (SELECT max(stat_date) FROM mart_data_quality)"
            " ORDER BY q.source"
        ),
        params=(),
        max_rows=20,
        criteria_note="source_url 取该来源在 mart_jobs_active 的任一岗位链接（样例引用）；无岗位的来源该列为 NULL → composer 判 NO_CITATION",
    )


def _t10() -> ToolSpec:
    return ToolSpec(
        template_id="T10",
        name="job_detail_by_id",
        description="按 row_id 查岗位明细（引用回链原文列）",
        sql=(
            "SELECT m.row_id, m.name, m.unit, m.region, m.headcount, m.degree_ok, m.fresh_ok,"
            " m.major_unlimited, m.major_cs, m.deadline, m.source_url, m.data_as_of,"
            " p.education_raw, p.major_raw, p.target_raw"
            " FROM mart_jobs_active m LEFT JOIN positions p ON p.dedupe_key = m.row_id"
            " WHERE m.row_id = :row_id"
        ),
        params=(ParamSpec(name="row_id", type="str", required=True, max_length=32),),
        max_rows=5,
        criteria_note="事实表 ↔ 原文列回链（positions.education_raw/major_raw/target_raw）",
    )


def _t11() -> ToolSpec:
    return ToolSpec(
        template_id="T11",
        name="explain_criteria",
        description="口径解释（查 criteria_glossary 静态表，不查业务数据）",
        sql="SELECT row_id, topic, rule_text, source_url, data_as_of FROM criteria_glossary WHERE topic = :topic",
        params=(
            ParamSpec(
                name="topic",
                type="str",
                required=True,
                enum=("major_unlimited", "major_cs", "fresh", "degree", "deadline"),
            ),
        ),
        max_rows=5,
        criteria_note="文本与 criteria.py 规则一致；source_url 为内部文档引用 docs/adr/0005-data-model.md#3",
    )


def _t12() -> ToolSpec:
    return ToolSpec(
        template_id="T12",
        name="count_jobs_by_filters",
        description="地区+学历+专业+应届组合筛选（窗口函数带 total_count，返回前 N 行样例）",
        sql=(
            "SELECT row_id, name, unit, region, degree_ok, fresh_ok, major_unlimited, major_cs, deadline,"
            " source_url, data_as_of, COUNT(*) OVER () AS total_count"
            " FROM mart_jobs_active"
            " WHERE (:region = '' OR region = :region)"
            " AND (:degree_ok = -1 OR degree_ok = :degree_ok)"
            " AND (:fresh_ok = -1 OR fresh_ok = :fresh_ok)"
            " AND (:major_mode = 'any' OR (:major_mode = 'cs' AND major_cs = 1)"
            " OR (:major_mode = 'unlimited' AND major_unlimited = 1))"
            f" {_ORDER_DEADLINE}"
        ),
        params=(
            ParamSpec(name="region", type="str", required=False, default="", max_length=20),
            ParamSpec(name="degree_ok", type="int", required=False, default=-1, enum=(-1, 0, 1)),
            ParamSpec(name="fresh_ok", type="int", required=False, default=-1, enum=(-1, 0, 1)),
            ParamSpec(name="major_mode", type="str", required=False, default="any", enum=("any", "cs", "unlimited")),
        ),
        max_rows=20,
        criteria_note="total_count 来自窗口函数；结果被 limit 截断时 Answer.truncated=true 并写“仅展示前 N 条，共 M 条”",
    )


SQL_TEMPLATES: tuple[ToolSpec, ...] = (
    _t01(), _t02(), _t03(), _t04(), _t05(), _t06(),
    _t07(), _t08(), _t09(), _t10(), _t11(), _t12(),
)


def validate_params_strict(spec: ToolSpec, raw: dict) -> dict:
    """在 ToolSpec.validate_params 之上补“必填文本不能为空白串”（T07 keyword 契约：空串 → INVALID_PARAM）。

    Router / API（CP-03）应在 execute 前调用本函数；执行器本身保持通用（不改 tools.py）。
    """
    out = spec.validate_params(raw)
    for p in spec.params:
        if p.required and p.type == "str" and p.name in out and not str(out[p.name]).strip():
            raise InvalidParamError(f"参数 {p.name} 不能为空", param=p.name)
    return out


def build_sql_registry() -> ToolRegistry:
    reg = ToolRegistry()
    for spec in SQL_TEMPLATES:
        reg.register(spec)
    return reg


def build_all_registry() -> ToolRegistry:
    """12 个 SQL 模板 + A2 FTS 模板（T13），共 13 个；供导出 docs/copilot-tools.json。"""
    from .tools_fts import register_fts_tools

    reg = build_sql_registry()
    register_fts_tools(reg)
    return reg
