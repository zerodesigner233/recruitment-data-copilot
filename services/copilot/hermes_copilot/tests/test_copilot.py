"""受控 Agent 内核单测：工具契约 / 只读执行器 / 回答组装与拒答。"""
from __future__ import annotations

import sqlite3
import unittest

from hermes_copilot.composer import compose_answer, refuse
from hermes_copilot.executor import QueryResult, ReadOnlyExecutor, check_select_only
from hermes_copilot.tools import ParamSpec, ToolRegistry, ToolSpec
from hermes_platform.errors import InvalidParamError, QueryTimeoutError, TemplateNotFoundError


def make_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE jobs (
            row_id TEXT PRIMARY KEY,
            title TEXT,
            region TEXT,
            fresh_ok INTEGER,
            degree_ok INTEGER,
            major_cs INTEGER,
            major_unlimited INTEGER,
            active INTEGER,
            source_url TEXT,
            data_as_of TEXT
        );
        INSERT INTO jobs VALUES
          ('j1','综合管理岗','湖南',1,1,1,0,1,'http://example.gov.cn/a/1','2026-12-20'),
          ('j2','信息技术岗','湖南',1,1,1,0,1,'http://example.gov.cn/a/2','2026-12-20'),
          ('j3','财务岗','江西',0,1,0,1,1,'http://example.gov.cn/a/3','2026-12-20'),
          ('j4','已过期岗','湖南',1,1,1,0,0,'http://example.gov.cn/a/4','2026-12-20');
        """
    )
    return conn


T01 = ToolSpec(
    template_id="T01",
    name="active_jobs_by_region",
    description="按地区查询在报岗位",
    sql=(
        "SELECT row_id, title, region, source_url, data_as_of FROM jobs "
        "WHERE active = 1 AND (:region = '' OR region = :region)"
    ),
    params=(ParamSpec("region", type="str", default="", max_length=20),),
    max_rows=2,
    criteria_note="在报=active=1",
)

T_ENUM = ToolSpec(
    template_id="T09",
    name="source_quality_summary",
    description="按来源看质量",
    sql="SELECT row_id, title, source_url FROM jobs WHERE active = 1",
    params=(ParamSpec("window", type="int", required=True, enum=(7, 30)),),
)

T_NO_URL = ToolSpec(
    template_id="T10",
    name="job_detail_by_id",
    description="明细（故意不带来源列）",
    sql="SELECT row_id, title FROM jobs WHERE active = 1",
)


class ToolRegistryTest(unittest.TestCase):
    def test_register_and_get(self):
        reg = ToolRegistry()
        reg.register(T01)
        self.assertEqual(reg.get("T01"), T01)
        self.assertEqual(reg.get("active_jobs_by_region"), T01)
        self.assertEqual(reg.keys(), ["T01:active_jobs_by_region"])
        with self.assertRaises(TemplateNotFoundError):
            reg.get("T99")
        with self.assertRaises(ValueError):
            reg.register(T01)  # 重复注册要显式 replace=True

    def test_export_schema_forbids_extra(self):
        schema = T01.json_schema()
        self.assertEqual(schema["name"], "T01:active_jobs_by_region")
        self.assertFalse(schema["parameters"]["additionalProperties"])
        self.assertEqual(schema["parameters"]["properties"]["region"]["maxLength"], 20)


class ParamValidationTest(unittest.TestCase):
    def test_unknown_param_rejected(self):
        with self.assertRaises(InvalidParamError) as ctx:
            T01.validate_params({"region": "湖南", "sql": "DROP TABLE jobs"})
        self.assertEqual(ctx.exception.code, "INVALID_PARAM")

    def test_string_too_long_and_wrong_type(self):
        with self.assertRaises(InvalidParamError):
            T01.validate_params({"region": "湖南" * 30})
        with self.assertRaises(InvalidParamError):
            T01.validate_params({"region": 123})

    def test_required_enum_int(self):
        self.assertEqual(T_ENUM.validate_params({"window": "7"}), {"window": 7})
        with self.assertRaises(InvalidParamError):
            T_ENUM.validate_params({})  # 缺必填
        with self.assertRaises(InvalidParamError):
            T_ENUM.validate_params({"window": 99})  # 不在枚举
        with self.assertRaises(InvalidParamError):
            T_ENUM.validate_params({"window": True})  # bool 不算 int

    def test_defaults_applied(self):
        self.assertEqual(T01.validate_params({}), {"region": ""})


class ReadOnlyGuardTest(unittest.TestCase):
    def test_accepts_select_and_with(self):
        check_select_only("SELECT 1")
        check_select_only("  with x as (select 1) select * from x")

    def test_rejects_dml_ddl(self):
        for sql in (
            "DELETE FROM jobs",
            "UPDATE jobs SET active=0",
            "DROP TABLE jobs",
            "INSERT INTO jobs VALUES (1)",
            "CREATE TABLE t(x)",
            "PRAGMA table_info(jobs)",
            "ATTACH DATABASE 'x.db' AS x",
        ):
            with self.assertRaises(InvalidParamError, msg=sql):
                check_select_only(sql)

    def test_rejects_multi_statement_and_comments(self):
        for sql in (
            "SELECT 1; DROP TABLE jobs",
            "SELECT 1; ",
            "SELECT 1 -- comment",
            "SELECT /* x */ 1",
        ):
            with self.assertRaises(InvalidParamError, msg=sql):
                check_select_only(sql)


class ExecutorTest(unittest.TestCase):
    def setUp(self):
        self.executor = ReadOnlyExecutor(make_db(), hard_max_rows=100, timeout_s=2.0)

    def test_query_with_param_binding(self):
        res = self.executor.execute(T01, {"region": "湖南"})
        self.assertEqual(res.total_count, 2)
        self.assertEqual([r["row_id"] for r in res.rows], ["j1", "j2"])
        self.assertEqual(res.row_ids, ["j1", "j2"])
        self.assertEqual(res.source_urls[0], "http://example.gov.cn/a/1")
        self.assertEqual(res.data_as_of, "2026-12-20")
        self.assertEqual(res.query_meta["filters"], {"region": "湖南"})
        self.assertFalse(res.truncated)

    def test_limit_and_truncated_flag(self):
        res = self.executor.execute(T01, {})  # 3 条在报，spec.max_rows=2
        self.assertEqual(res.total_count, 3)
        self.assertEqual(len(res.rows), 2)
        self.assertTrue(res.truncated)

    def test_hard_max_rows_caps_spec(self):
        ex = ReadOnlyExecutor(make_db(), hard_max_rows=1)
        res = ex.execute(T01, {})
        self.assertEqual(len(res.rows), 1)

    def test_injection_string_is_bound_not_executed(self):
        res = self.executor.execute(T01, {"region": "湖南' OR '1'='1"})
        self.assertEqual(res.total_count, 0)
        self.assertEqual(res.rows, [])

    def test_spec_with_write_sql_rejected(self):
        bad = ToolSpec(template_id="T99", name="bad", description="x", sql="DELETE FROM jobs")
        with self.assertRaises(InvalidParamError):
            self.executor.execute(bad, {})

    def test_timeout_interrupts(self):
        ex = ReadOnlyExecutor(make_db(), timeout_s=0.001)
        heavy = ToolSpec(
            template_id="T98",
            name="heavy",
            description="x",
            sql="WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x < 5000000) SELECT COUNT(*) AS n FROM c",
        )
        with self.assertRaises(QueryTimeoutError):
            ex.execute(heavy, {})


class ComposerTest(unittest.TestCase):
    def setUp(self):
        self.executor = ReadOnlyExecutor(make_db())

    def test_answer_has_citations_criteria_and_filters(self):
        res = self.executor.execute(T01, {"region": "湖南"})
        ans = compose_answer("长沙有哪些在报岗位？", res, criteria=["在报=active=1"])
        self.assertFalse(ans.refusal)
        self.assertGreaterEqual(len(ans.citations), 1)
        self.assertEqual(ans.citations[0].source_url, "http://example.gov.cn/a/1")
        self.assertIn("口径", ans.text)
        self.assertIn("region=湖南", ans.text)
        self.assertIn("2026-12-20", ans.text)
        self.assertEqual(ans.template_id, "T01")
        self.assertIn("row_id", ans.to_dict()["citations"][0])

    def test_truncated_answer_says_so(self):
        res = self.executor.execute(T01, {})
        ans = compose_answer("所有在报岗位", res)
        self.assertTrue(ans.truncated)
        self.assertIn("共 3 条", ans.text)
        self.assertIn("仅展示前 2 条", ans.text)

    def test_empty_result_refuses_with_no_evidence(self):
        res = self.executor.execute(T01, {"region": "西藏"})
        ans = compose_answer("西藏有哪些岗位？", res)
        self.assertTrue(ans.refusal)
        self.assertEqual(ans.refusal_reason, "NO_EVIDENCE")
        self.assertEqual(ans.filters, {"region": "西藏"})

    def test_rows_without_source_url_refuse_no_citation(self):
        res = self.executor.execute(T_NO_URL, {})
        ans = compose_answer("查明细", res)
        self.assertTrue(ans.refusal)
        self.assertEqual(ans.refusal_reason, "NO_CITATION")

    def test_refuse_out_of_scope_lists_examples(self):
        ans = refuse("帮我预测明年薪资", "OUT_OF_SCOPE")
        self.assertTrue(ans.refusal)
        self.assertIn("超出受控查询范围", ans.text)
        self.assertIn("专业不限", ans.text)

    def test_query_result_evidence_pairs(self):
        res = QueryResult(template_id="T01", row_ids=["j1", "j2"], source_urls=["u1", "u2"])
        self.assertEqual(res.to_evidence(), [{"row_id": "j1", "source_url": "u1"}, {"row_id": "j2", "source_url": "u2"}])


if __name__ == "__main__":
    unittest.main()
