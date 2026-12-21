"""T13 / A2 公告 FTS 模板单测（CP-01）：分段规则、CJK 按字检索、地区过滤、空/注入查询、非法参数。"""
from __future__ import annotations

import sqlite3
import unittest

from hermes_copilot.composer import compose_answer
from hermes_copilot.executor import ReadOnlyExecutor, check_select_only
from hermes_copilot.tools_fts import (
    FTS_SCHEMA_SQL,
    build_fts_registry,
    chunk_text,
    fts_query,
    rebuild_index,
    register_fts_functions,
    space_cjk,
    t13_spec,
)
from hermes_platform.errors import InvalidParamError

D1_TEXT = (
    "根据事业单位公开招聘有关规定，现将2027年株洲市事业单位公开招聘有关事项公告如下。\n"
    "报名时间：2026年11月1日至2026年12月31日。\n"
    "招聘岗位要求专业不限，应届毕业生可报，笔试内容包括公共基础知识与职业能力倾向测验。\n"
    + ("本次招聘坚持公开平等竞争择优原则。" * 30)
    + "\n面试采取结构化面试方式，具体安排另行通知。"
)
D2_TEXT = "江西省科学院2027年高层次人才引进公告：专业要求计算机类不限，年龄不超过三十五周岁。"
D3_TEXT = "湖南省高速公路集团管培生招聘：专业不限，欢迎应届毕业生报考。"

DOCS = [
    {"doc_id": "hn-001", "title": "株洲市事业单位招聘公告", "url": "https://ex/notice/1",
     "region": "湖南", "publish_date": "2026-11-20", "text": D1_TEXT},
    {"doc_id": "jx-003", "title": "江西省高层次人才引进公告", "url": "https://ex/notice/3",
     "region": "江西", "publish_date": "2026-12-05", "text": D2_TEXT},
    {"doc_id": "hn-004", "title": "湖南省高速公路集团招聘", "url": "https://ex/notice/4",
     "region": "湖南", "publish_date": "2026-12-10", "text": D3_TEXT},
]


def make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    register_fts_functions(conn)
    rebuild_index(conn, DOCS)
    return conn


class ChunkAndQueryFuncTest(unittest.TestCase):
    def test_space_cjk_splits_chinese_keeps_ascii(self):
        self.assertEqual(space_cjk("专业不限 2027"), "专 业 不 限 2027")
        self.assertNotIn("专业", space_cjk("专业"))

    def test_fts_query_normalizes_and_quotes(self):
        self.assertEqual(fts_query("专业不限"), '"专 业 不 限"')
        self.assertEqual(fts_query("  专业 不限 "), '"专 业 不 限"')  # NFKC + 去空白
        self.assertEqual(fts_query('" OR 1=1'), '"""OR1=1"')  # 引号转义成 phrase，语法安全
        self.assertEqual(fts_query(""), '""')
        self.assertEqual(fts_query(None), '""')
        self.assertLessEqual(len(fts_query("字" * 200)), 80 + 80 + 2)  # 截断 80 字

    def test_chunk_text_limits_overlap_and_tail_merge(self):
        chunks = chunk_text(D1_TEXT)
        self.assertGreaterEqual(len(chunks), 2)
        for c in chunks:
            self.assertLessEqual(len(c), 600)
        body0 = chunks[0]
        self.assertLessEqual(len(body0), 500)
        self.assertTrue(chunks[1].startswith(body0[-60:]))  # 相邻重叠 60 字

    def test_chunk_text_small_tail_merged_into_previous(self):
        text = "第一段内容比较长，" * 30 + "\n短尾。"  # 尾段 <50 字
        chunks = chunk_text(text)
        self.assertEqual(len(chunks), 1)
        self.assertIn("短尾", chunks[0])

    def test_chunk_text_empty(self):
        self.assertEqual(chunk_text("   \n  "), [])


class RebuildIndexTest(unittest.TestCase):
    def test_rebuild_counts_and_idempotent(self):
        conn = sqlite3.connect(":memory:")
        register_fts_functions(conn)
        first = rebuild_index(conn, DOCS)
        self.assertEqual(first["docs"], 3)
        chunks_total = conn.execute("SELECT COUNT(*) FROM announcement_chunks").fetchone()[0]
        self.assertEqual(chunks_total, first["chunks"])
        second = rebuild_index(conn, DOCS)
        self.assertEqual(first, second)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM announcement_chunks").fetchone()[0], first["chunks"])
        # chunk_id 形如 doc#001，chunk_no 从 1 开始连续
        rows = conn.execute(
            "SELECT chunk_id, chunk_no FROM announcement_chunks WHERE doc_id='hn-001' ORDER BY chunk_no"
        ).fetchall()
        self.assertEqual(rows[0], ("hn-001#001", 1))
        self.assertEqual([r[1] for r in rows], list(range(1, len(rows) + 1)))

    def test_rebuild_replaces_old_docs(self):
        conn = sqlite3.connect(":memory:")
        register_fts_functions(conn)
        rebuild_index(conn, DOCS)
        res = rebuild_index(conn, DOCS[:1])
        self.assertEqual(res["docs"], 1)
        self.assertEqual(conn.execute("SELECT COUNT(DISTINCT doc_id) FROM announcement_chunks").fetchone()[0], 1)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM announcement_fts").fetchone()[0], res["chunks"])

    def test_schema_has_fts5_table(self):
        self.assertIn("fts5", FTS_SCHEMA_SQL.lower())


class T13Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = make_conn()
        cls.executor = ReadOnlyExecutor(cls.conn)
        cls.registry = build_fts_registry()

    def run_t13(self, params: dict):
        return self.executor.execute(self.registry.get("T13"), params)

    def test_sql_and_contract_columns(self):
        spec = t13_spec()
        sql = check_select_only(spec.sql)
        for col in ("row_id", "source_url", "data_as_of"):
            self.assertIn(col, sql)
        self.assertIn(":q", sql)
        self.assertIn(":region", sql)
        self.assertEqual(spec.max_rows, 8)

    def test_positive_search_cjk_and_columns(self):
        res = self.run_t13({"q": "专业不限"})
        self.assertGreaterEqual(res.total_count, 1)
        self.assertTrue(all("专业不限" in r["snippet"].replace(" ", "") for r in res.rows))
        self.assertTrue(all(r["source_url"].startswith("https://ex/notice/") for r in res.rows))
        self.assertTrue(all(r["row_id"].count("#") == 1 for r in res.rows))
        self.assertEqual(res.data_as_of, "2026-12-10")  # max(publish_date)
        ans = compose_answer("哪些公告说专业不限", res)
        self.assertFalse(ans.refusal)
        self.assertGreaterEqual(len(ans.citations), 1)

    def test_region_filter(self):
        res = self.run_t13({"q": "计算机类不限", "region": "江西"})
        self.assertEqual(res.total_count, 1)
        self.assertEqual(res.rows[0]["source_url"], "https://ex/notice/3")
        self.assertEqual(res.rows[0]["region"], "江西")
        res_hn = self.run_t13({"q": "计算机类不限", "region": "湖南"})
        self.assertEqual(res_hn.total_count, 0)

    def test_no_hit_refuses_no_evidence(self):
        res = self.run_t13({"q": "完全不存在的检索词"})
        self.assertEqual(res.total_count, 0)
        ans = compose_answer("公告里说了什么", res)
        self.assertTrue(ans.refusal)
        self.assertEqual(ans.refusal_reason, "NO_EVIDENCE")
        self.assertEqual(ans.citations, [])

    def test_empty_and_injection_safe(self):
        for q in ("", "   ", '" OR 1=1', "NEAR(A B)", "专业*", "a AND (b"):
            res = self.run_t13({"q": q})
            self.assertIsInstance(res.total_count, int)  # 不抛 FTS 语法错误
            if not q.strip():
                self.assertEqual(res.total_count, 0)

    def test_invalid_params(self):
        with self.assertRaises(InvalidParamError):
            self.run_t13({"q": "字" * 81})
        with self.assertRaises(InvalidParamError):
            self.run_t13({})
        with self.assertRaises(InvalidParamError):
            self.run_t13({"q": "专业不限", "region": "湘" * 21})
        with self.assertRaises(InvalidParamError):
            self.run_t13({"q": "专业不限", "extra": "x"})


if __name__ == "__main__":
    unittest.main()
