"""Copilot dev 演示数据：sqlite 内存库（mart_jobs_active / mart_data_quality / positions / criteria_glossary + FTS 公告）。

用于 `create_copilot_app()` 默认连接与端到端测试（无外网、无 DuckDB 依赖）。
行数据与 services/copilot/hermes_copilot/tests/test_tools_sql.py 同构（r01–r08），
first_seen 相对“当前时刻”生成，保证 T08（近 N 天新增）恒有命中。
"""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from .tools_fts import rebuild_index, register_fts_functions
from .tools_sql import init_schema

DATA_AS_OF = "2026-12-20"

# row_id, source, source_url, region, unit, name, headcount, degree_ok, fresh_ok, major_unlimited, major_cs, match,
# publish_date, deadline, days_to_deadline, needs_manual_review, first_seen_days_ago
_ROWS: tuple[tuple, ...] = (
    ("r01", "qgsydw", "https://ex/1", "湖南", "株洲市财政局", "综合管理岗", 1, 1, 1, 1, 0, 1, "2026-11-20", "2026-12-31", 11, 0, 40),
    ("r02", "qgsydw", "https://ex/2", "湖南", "株洲市大数据中心", "信息技术岗", 2, 1, 1, 0, 1, 1, "2026-11-20", "2026-12-31", 11, 0, 2),
    ("r03", "qgsydw", "https://ex/3", "湖南", "株洲市发改委", "项目管理岗", 1, 1, 0, 0, 1, 1, "2026-11-20", "2026-12-25", 5, 0, 40),
    ("r04", "qgsydw", "https://ex/4", "湖南", "株洲市卫健委", "财务岗", 1, 0, 0, 0, 0, 0, "2026-11-20", "2027-01-10", 21, 0, 40),
    ("r05", "beisen", "https://ex/5", "江西", "江西省科学院", "技术岗", 1, 1, 0, 0, 1, 1, "2026-12-05", None, None, 1, 40),
    ("r06", "beisen", "https://ex/6", "湖南", "湖南省高速公路集团", "管培生", 2, 1, 1, 1, 0, 1, "2026-12-10", "2026-12-22", 2, 0, 20),
    ("r07", "offline", "https://ex/7", "广东", "广东省某局", "综合岗", 1, 1, 0, 0, 1, 1, "2026-11-05", "2026-12-10", -10, 0, 45),
    ("r08", "qgsydw", "https://ex/8", "湖南", "株洲市农科所", "研究员岗", None, 0, 0, 0, 1, 1, "2026-11-20", "2027-02-01", 43, 0, 40),
)

_QUALITY: tuple[tuple, ...] = (
    (DATA_AS_OF, "qgsydw", 12, 11, 0.0833, 0.0833, 0.0, 0),
    (DATA_AS_OF, "beisen", 3, 3, 0.0, 0.0, 0.3333, 1),
    ("2026-12-19", "qgsydw", 10, 9, 0.1, 0.1, 0.0, 2),
)

DEMO_DOCS: tuple[dict, ...] = (
    {
        "doc_id": "hn-001",
        "title": "2027年株洲市事业单位公开招聘公告",
        "url": "https://www.qgsydw.com/notice/2027-hn-001.html",
        "region": "湖南",
        "publish_date": "2026-11-20",
        "text": (
            "根据事业单位公开招聘有关规定，现将2027年株洲市事业单位公开招聘有关事项公告如下。\n"
            "报名时间：2026年11月1日至2026年12月31日。\n"
            "招聘岗位要求专业不限，应届毕业生可报；信息技术岗专业要求计算机类不限，年龄不超过三十五周岁。\n"
            "笔试内容包括公共基础知识与职业能力倾向测验，面试采取结构化面试方式。"
        ),
    },
    {
        "doc_id": "jx-003",
        "title": "2027年江西省高层次人才引进公告",
        "url": "https://www.qgsydw.com/notice/2027-jx-003.html",
        "region": "江西",
        "publish_date": "2026-12-05",
        "text": "江西省科学院2027年高层次人才引进：专业要求计算机类不限；报名截止时间详见公告附件。",
    },
)


def build_demo_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    register_fts_functions(conn)
    init_schema(conn, data_as_of=DATA_AS_OF, seed_glossary=True)
    now = datetime.now(UTC)
    last_seen = now.isoformat(timespec="seconds")
    conn.executemany(
        "INSERT INTO mart_jobs_active (row_id, source, source_url, region, unit, name, headcount, degree_ok, fresh_ok,"
        " major_unlimited, major_cs, match, publish_date, deadline, days_to_deadline, needs_manual_review,"
        " first_seen, last_seen, data_as_of) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(*r[:16], (now - timedelta(days=r[16])).isoformat(timespec="seconds"), last_seen, DATA_AS_OF) for r in _ROWS],
    )
    conn.executemany(
        "INSERT INTO mart_data_quality (stat_date, source, fetched_count, parsed_count, parse_fail_rate, missing_rate,"
        " duplicate_rate, dead_letter_open) VALUES (?,?,?,?,?,?,?,?)",
        list(_QUALITY),
    )
    conn.execute(
        "INSERT INTO positions (dedupe_key, announcement_url, source, region, unit, name, education_raw, major_raw, target_raw)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        ("r01", "https://ex/1", "qgsydw", "湖南", "株洲市财政局", "综合管理岗", "本科及以上", "专业不限", "应届毕业生"),
    )
    conn.commit()
    rebuild_index(conn, DEMO_DOCS)
    return conn
