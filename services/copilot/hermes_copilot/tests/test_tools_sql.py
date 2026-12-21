"""T01–T12 SQL 模板单测（CP-01）：每模板 正例 / 空结果(NO_EVIDENCE) / 非法参数，外加 NO_CITATION 与 SQL 卫生检查。"""
from __future__ import annotations

import sqlite3
import unittest
from datetime import UTC, datetime, timedelta

from hermes_copilot.composer import compose_answer
from hermes_copilot.executor import ReadOnlyExecutor, check_select_only
from hermes_copilot.tools_sql import (
    CRITERIA_GLOSSARY,
    build_all_registry,
    build_sql_registry,
    init_schema,
    validate_params_strict,
)
from hermes_platform.errors import InvalidParamError

AS_OF = "2026-12-20"


def _iso_days_ago(days: int) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")


MART_ROWS = [
    # row_id, source, source_url, region, unit, name, headcount, degree_ok, fresh_ok, major_unlimited, major_cs, match,
    # publish_date, deadline, days_to_deadline, needs_manual_review, first_seen
    ("r01", "qgsydw", "https://ex/1", "湖南", "株洲市财政局", "综合管理岗", 1, 1, 1, 1, 0, 1, "2026-11-20", "2026-12-31", 11, 0, _iso_days_ago(40)),
    ("r02", "qgsydw", "https://ex/2", "湖南", "株洲市大数据中心", "信息技术岗", 2, 1, 1, 0, 1, 1, "2026-11-20", "2026-12-31", 11, 0, _iso_days_ago(2)),
    ("r03", "qgsydw", "https://ex/3", "湖南", "株洲市发改委", "项目管理岗", 1, 1, 0, 0, 1, 1, "2026-11-20", "2026-12-25", 5, 0, _iso_days_ago(40)),
    ("r04", "qgsydw", "https://ex/4", "湖南", "株洲市卫健委", "财务岗", 1, 0, 0, 0, 0, 0, "2026-11-20", "2027-01-10", 21, 0, _iso_days_ago(40)),
    ("r05", "beisen", "https://ex/5", "江西", "江西省科学院", "技术岗", 1, 1, 0, 0, 1, 1, "2026-12-05", None, None, 1, _iso_days_ago(40)),
    ("r06", "beisen", "https://ex/6", "湖南", "湖南省高速公路集团", "管培生", 2, 1, 1, 1, 0, 1, "2026-12-10", "2026-12-22", 2, 0, _iso_days_ago(20)),
    ("r07", "offline", "https://ex/7", "广东", "广东省某局", "综合岗", 1, 1, 0, 0, 1, 1, "2026-11-05", "2026-12-10", -10, 0, _iso_days_ago(45)),
    ("r08", "qgsydw", "https://ex/8", "湖南", "株洲市农科所", "研究员岗", None, 0, 0, 0, 1, 1, "2026-11-20", "2027-02-01", 43, 0, _iso_days_ago(40)),
]


def make_conn(*, seed_glossary: bool = True) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    init_schema(conn, data_as_of=AS_OF, seed_glossary=seed_glossary)
    now = _iso_days_ago(0)
    conn.executemany(
        "INSERT INTO mart_jobs_active (row_id, source, source_url, region, unit, name, headcount, degree_ok, fresh_ok,"
        " major_unlimited, major_cs, match, publish_date, deadline, days_to_deadline, needs_manual_review,"
        " first_seen, last_seen, data_as_of) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(*r, now, AS_OF) for r in MART_ROWS],
    )
    conn.executemany(
        "INSERT INTO mart_data_quality (stat_date, source, fetched_count, parsed_count, parse_fail_rate, missing_rate,"
        " duplicate_rate, dead_letter_open) VALUES (?,?,?,?,?,?,?,?)",
        [
            (AS_OF, "qgsydw", 12, 11, 0.0833, 0.0833, 0.0, 0),
            (AS_OF, "beisen", 3, 3, 0.0, 0.0, 0.3333, 1),
            ("2026-12-19", "qgsydw", 10, 9, 0.1, 0.1, 0.0, 2),  # 旧快照，不应被 T09 返回
        ],
    )
    conn.execute(
        "INSERT INTO positions (dedupe_key, announcement_url, source, region, unit, name, education_raw, major_raw, target_raw)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        ("r01", "https://ex/1", "qgsydw", "湖南", "株洲市财政局", "综合管理岗", "本科及以上", "专业不限", "应届毕业生"),
    )
    conn.commit()
    return conn


class _Base(unittest.TestCase):
    conn: sqlite3.Connection
    executor: ReadOnlyExecutor
    registry = build_sql_registry()

    @classmethod
    def setUpClass(cls):
        cls.conn = make_conn()
        cls.executor = ReadOnlyExecutor(cls.conn)

    def run_t(self, tid: str, params: dict | None = None):
        return self.executor.execute(self.registry.get(tid), params or {})

    def ids(self, res) -> list[str]:
        return [r["row_id"] for r in res.rows]

    def assert_invalid(self, tid: str, params: dict):
        with self.assertRaises(InvalidParamError):
            self.executor.execute(self.registry.get(tid), params)


class RegistryHygieneTest(_Base):
    EXPECTED = {
        "T01": "active_jobs_by_region", "T02": "active_jobs_by_major", "T03": "fresh_grad_jobs",
        "T04": "bachelor_ok_jobs", "T05": "cs_jobs_unlimited_or_cs", "T06": "jobs_expiring_soon",
        "T07": "jobs_by_company_or_unit", "T08": "daily_new_jobs", "T09": "source_quality_summary",
        "T10": "job_detail_by_id", "T11": "explain_criteria", "T12": "count_jobs_by_filters",
    }

    def test_12_templates_registered(self):
        specs = self.registry.all()
        self.assertEqual(len(specs), 12)
        self.assertEqual({s.template_id: s.name for s in specs}, self.EXPECTED)

    def test_sql_hygiene_and_bound_params(self):
        for spec in self.registry.all():
            sql = check_select_only(spec.sql)  # 无分号/无注释/只读
            for col in ("row_id", "source_url", "data_as_of"):
                self.assertIn(col, sql, f"{spec.template_id} 缺输出列 {col}")
            for p in spec.params:
                self.assertIn(f":{p.name}", sql, f"{spec.template_id} 参数 :{p.name} 未绑定")
            # 参数只允许命名绑定（:name），不允许出现在单引号字符串字面量里（即不许把参数值拼进 SQL 文本）
            self.assertNotIn(f"'{p.name}'", sql, f"{spec.template_id} 参数 {p.name} 出现在字符串字面量里")

    def test_build_all_registry_has_13_with_t13(self):
        reg = build_all_registry()
        keys = reg.keys()
        self.assertEqual(len(keys), 13)
        self.assertIn("T13:announcement_fulltext_search", keys)
        schemas = reg.export_schemas()
        self.assertEqual(len(schemas), 13)
        self.assertTrue(all("parameters" in s and "name" in s for s in schemas))

    def test_export_schema_t02_enum(self):
        schema = self.registry.get("T02").json_schema()
        props = schema["parameters"]["properties"]
        self.assertEqual(props["scope"]["enum"], ["cs", "unlimited", "any"])
        self.assertEqual(schema["parameters"]["required"], ["scope"])


class T01Test(_Base):
    def test_positive_region(self):
        res = self.run_t("T01", {"region": "湖南"})
        self.assertEqual(res.total_count, 6)
        self.assertEqual(self.ids(res), ["r06", "r03", "r01", "r02", "r04", "r08"])  # 按 deadline 升序、NULL 最后
        self.assertTrue(all(r["region"] == "湖南" for r in res.rows))
        self.assertEqual(res.data_as_of, AS_OF)

    def test_empty_no_evidence(self):
        res = self.run_t("T01", {"region": "西藏"})
        self.assertEqual(res.total_count, 0)
        ans = compose_answer("西藏有哪些岗位", res)
        self.assertTrue(ans.refusal)
        self.assertEqual(ans.refusal_reason, "NO_EVIDENCE")

    def test_invalid_params(self):
        self.assert_invalid("T01", {"region": "湘" * 21})
        self.assert_invalid("T01", {"unknown_field": 1})

    def test_blank_region_returns_all(self):
        res = self.run_t("T01", {})
        self.assertEqual(res.total_count, 8)


class T02Test(_Base):
    def test_scope_cs(self):
        res = self.run_t("T02", {"scope": "cs", "region": "湖南"})
        self.assertEqual(self.ids(res), ["r03", "r02", "r08"])
        self.assertTrue(all(r["major_cs"] == 1 and r["major_unlimited"] == 0 for r in res.rows))

    def test_scope_unlimited_not_mixed(self):
        res = self.run_t("T02", {"scope": "unlimited", "region": "湖南"})
        self.assertEqual(self.ids(res), ["r06", "r01"])
        self.assertTrue(all(r["major_unlimited"] == 1 and r["major_cs"] == 0 for r in res.rows))

    def test_scope_any_and_empty(self):
        res = self.run_t("T02", {"scope": "any", "region": "湖南"})
        self.assertEqual(res.total_count, 5)
        self.assertEqual(self.run_t("T02", {"scope": "any", "region": "西藏"}).total_count, 0)

    def test_invalid_scope_and_missing_required(self):
        self.assert_invalid("T02", {"scope": "it", "region": "湖南"})
        self.assert_invalid("T02", {"region": "湖南"})


class T03Test(_Base):
    def test_positive(self):
        res = self.run_t("T03", {"region": "湖南"})
        self.assertEqual(self.ids(res), ["r06", "r01", "r02"])
        self.assertTrue(all(r["fresh_ok"] == 1 for r in res.rows))

    def test_empty(self):
        self.assertEqual(self.run_t("T03", {"region": "西藏"}).total_count, 0)

    def test_invalid(self):
        self.assert_invalid("T03", {"region": "x" * 30})


class T04Test(_Base):
    def test_positive(self):
        res = self.run_t("T04", {"region": "湖南"})
        self.assertEqual(self.ids(res), ["r06", "r03", "r01", "r02"])
        self.assertTrue(all(r["degree_ok"] == 1 for r in res.rows))
        self.assertNotIn("r04", self.ids(res))  # 硕士研究生及以上

    def test_empty(self):
        self.assertEqual(self.run_t("T04", {"region": "西藏"}).total_count, 0)

    def test_invalid(self):
        self.assert_invalid("T04", {"reg": "湖南"})


class T05Test(_Base):
    def test_positive_lists_two_criteria_columns(self):
        res = self.run_t("T05", {"region": "湖南"})
        self.assertEqual(res.total_count, 5)
        self.assertEqual(self.ids(res)[:2], ["r06", "r01"])  # major_unlimited DESC 排前
        self.assertNotIn("r04", self.ids(res))
        self.assertEqual(sum(r["major_unlimited"] for r in res.rows), 2)
        self.assertEqual(sum(r["major_cs"] for r in res.rows), 3)

    def test_empty(self):
        self.assertEqual(self.run_t("T05", {"region": "西藏"}).total_count, 0)

    def test_invalid(self):
        self.assert_invalid("T05", {"region": "湘" * 25})


class T06Test(_Base):
    def test_positive_days_7(self):
        res = self.run_t("T06", {"days": 7})
        self.assertEqual(self.ids(res), ["r06", "r03"])
        self.assertTrue(all(0 <= r["days_to_deadline"] <= 7 for r in res.rows))

    def test_boundary_and_empty(self):
        self.assertEqual(self.run_t("T06", {"days": 1}).total_count, 0)  # r06=2 天
        self.assertEqual(self.run_t("T06", {"days": 60}).total_count, 6)  # 不含 deadline NULL 的 r05 与已过期 r07

    def test_invalid_days(self):
        self.assert_invalid("T06", {"days": 0})
        self.assert_invalid("T06", {"days": 61})
        self.assert_invalid("T06", {"days": "abc"})


class T07Test(_Base):
    def test_positive_keyword(self):
        res = self.run_t("T07", {"keyword": "财政"})
        self.assertEqual(self.ids(res), ["r01"])
        self.assertEqual(res.rows[0]["unit"], "株洲市财政局")

    def test_empty(self):
        self.assertEqual(self.run_t("T07", {"keyword": "不存在的单位"}).total_count, 0)

    def test_injection_string_is_literal(self):
        res = self.run_t("T07", {"keyword": "' OR 1=1 --"})
        self.assertEqual(res.total_count, 0)  # 被当字面量，不报错也不放大结果

    def test_invalid_and_strict_blank(self):
        self.assert_invalid("T07", {"keyword": "k" * 41})
        self.assert_invalid("T07", {})
        with self.assertRaises(InvalidParamError):
            validate_params_strict(self.registry.get("T07"), {"keyword": "   "})


class T08Test(_Base):
    def test_positive_days_7(self):
        res = self.run_t("T08", {"days": 7})
        self.assertEqual(self.ids(res), ["r02"])
        self.assertEqual(res.rows[0]["first_seen_date"], _iso_days_ago(2)[:10])

    def test_empty_and_wider_window(self):
        self.assertEqual(self.run_t("T08", {"days": 1}).total_count, 0)
        self.assertEqual(self.ids(self.run_t("T08", {"days": 30})), ["r02", "r06"])

    def test_invalid(self):
        self.assert_invalid("T08", {"days": 0})
        self.assert_invalid("T08", {"days": 91})


class T09Test(_Base):
    def test_positive_latest_snapshot_only(self):
        res = self.run_t("T09", {})
        self.assertEqual(self.ids(res), ["quality:beisen", "quality:qgsydw"])
        self.assertTrue(all(r["data_as_of"] == AS_OF for r in res.rows))  # 不返回 12-19 旧快照
        self.assertTrue(all(r["source_url"] for r in res.rows))
        self.assertEqual({r["source"]: r["dead_letter_open"] for r in res.rows}, {"beisen": 1, "qgsydw": 0})

    def test_empty_db_no_evidence(self):
        conn = sqlite3.connect(":memory:")
        init_schema(conn)
        res = ReadOnlyExecutor(conn).execute(self.registry.get("T09"), {})
        self.assertEqual(res.total_count, 0)
        self.assertEqual(compose_answer("质量如何", res).refusal_reason, "NO_EVIDENCE")

    def test_null_source_url_yields_no_citation(self):
        conn = sqlite3.connect(":memory:")
        init_schema(conn)
        conn.execute(
            "INSERT INTO mart_data_quality (stat_date, source, fetched_count, parsed_count, parse_fail_rate,"
            " missing_rate, duplicate_rate, dead_letter_open) VALUES (?,?,?,?,?,?,?,?)",
            (AS_OF, "guopin", 5, 4, 0.2, 0.2, 0.0, 0),
        )
        conn.commit()
        res = ReadOnlyExecutor(conn).execute(self.registry.get("T09"), {})
        self.assertEqual(res.total_count, 1)
        self.assertEqual(res.source_urls, [""])  # 该来源在 mart_jobs_active 无岗位 → 无引用
        ans = compose_answer("guopin 质量如何", res)
        self.assertTrue(ans.refusal)
        self.assertEqual(ans.refusal_reason, "NO_CITATION")

    def test_invalid_param(self):
        self.assert_invalid("T09", {"source": "qgsydw"})


class T10Test(_Base):
    def test_positive_detail_with_raw_columns(self):
        res = self.run_t("T10", {"row_id": "r01"})
        self.assertEqual(res.total_count, 1)
        row = res.rows[0]
        self.assertEqual(row["education_raw"], "本科及以上")
        self.assertEqual(row["major_raw"], "专业不限")
        self.assertEqual(row["target_raw"], "应届毕业生")
        self.assertEqual(row["source_url"], "https://ex/1")

    def test_empty_unknown_id(self):
        res = self.run_t("T10", {"row_id": "deadbeefdeadbeef"})
        self.assertEqual(res.total_count, 0)
        self.assertEqual(compose_answer("详情", res).refusal_reason, "NO_EVIDENCE")

    def test_invalid(self):
        self.assert_invalid("T10", {"row_id": "x" * 33})
        self.assert_invalid("T10", {})


class T11Test(_Base):
    def test_all_topics_present(self):
        self.assertEqual(len(CRITERIA_GLOSSARY), 5)
        for topic, _text in CRITERIA_GLOSSARY:
            res = self.run_t("T11", {"topic": topic})
            self.assertEqual(res.total_count, 1, topic)
            self.assertEqual(res.rows[0]["row_id"], f"criteria:{topic}")
            self.assertEqual(res.rows[0]["source_url"], "docs/adr/0005-data-model.md#3")

    def test_rule_text_contains_keywords(self):
        txt = self.run_t("T11", {"topic": "major_cs"}).rows[0]["rule_text"]
        self.assertIn("计算机类不限", txt)
        self.assertIn("专业不限", txt)
        self.assertIn("专业不限", self.run_t("T11", {"topic": "major_unlimited"}).rows[0]["rule_text"])

    def test_empty_glossary_no_evidence(self):
        conn = sqlite3.connect(":memory:")
        init_schema(conn, seed_glossary=False)
        res = ReadOnlyExecutor(conn).execute(self.registry.get("T11"), {"topic": "fresh"})
        self.assertEqual(res.total_count, 0)
        self.assertEqual(compose_answer("口径", res).refusal_reason, "NO_EVIDENCE")

    def test_invalid_topic(self):
        self.assert_invalid("T11", {"topic": "other"})
        self.assert_invalid("T11", {})


class T12Test(_Base):
    def test_combo_filters(self):
        res = self.run_t("T12", {"region": "湖南", "fresh_ok": 1})
        self.assertEqual(self.ids(res), ["r06", "r01", "r02"])
        self.assertTrue(all(r["fresh_ok"] == 1 for r in res.rows))

    def test_major_mode_and_degree(self):
        res_cs = self.run_t("T12", {"region": "湖南", "fresh_ok": 1, "degree_ok": 1, "major_mode": "cs"})
        self.assertEqual(self.ids(res_cs), ["r02"])
        res_deg0 = self.run_t("T12", {"region": "湖南", "degree_ok": 0})
        self.assertEqual(self.ids(res_deg0), ["r04", "r08"])

    def test_total_count_window_column(self):
        res = self.run_t("T12", {"region": "湖南", "major_mode": "any"})
        self.assertEqual(res.total_count, 6)
        self.assertTrue(all(r["total_count"] == 6 for r in res.rows))

    def test_empty(self):
        self.assertEqual(self.run_t("T12", {"region": "西藏", "fresh_ok": 1}).total_count, 0)

    def test_invalid_enums(self):
        self.assert_invalid("T12", {"major_mode": "xx"})
        self.assert_invalid("T12", {"degree_ok": 2})
        self.assert_invalid("T12", {"fresh_ok": "yes"})


if __name__ == "__main__":
    unittest.main()
