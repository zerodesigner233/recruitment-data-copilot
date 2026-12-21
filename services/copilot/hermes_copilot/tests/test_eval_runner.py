"""CP-04 runner 单测：golden 全量跑通（4 个指标+门槛）、失败分类、报告文件、确定性、CLI、截断（合成 25 行）。"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from hermes_copilot.composer import compose_answer
from hermes_copilot.demo_data import build_demo_connection
from hermes_copilot.eval import runner as eval_runner
from hermes_copilot.eval.report import render_markdown
from hermes_copilot.eval.runner import (
    DEFAULT_CASES_DIR,
    compute_suite_metrics,
    evaluate_case,
    load_cases,
    run_eval,
)
from hermes_copilot.executor import ReadOnlyExecutor
from hermes_copilot.tools_sql import build_all_registry, init_schema


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = build_all_registry()
        cls.conn = build_demo_connection()
        cls.executor = ReadOnlyExecutor(cls.conn)

    def make_case(self, **kw) -> dict:
        base = {
            "id": "X001", "suite": "golden_30", "question": "湖南有哪些在报岗位？", "expected_template": "T01",
            "expected_filters": {"region": "湖南"}, "expected_citations_min": 1, "expect_refusal": False,
            "refusal_reason": None, "expected_answerable": True, "notes": "test",
        }
        base.update(kw)
        return base

    def cats(self, case: dict) -> set[str]:
        return {f["category"] for f in evaluate_case(case, self.registry, self.executor)["failures"]}


class GoldenRunTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = run_eval(write=False)

    def test_all_thresholds_pass(self):
        r = self.report
        self.assertTrue(r["all_passed"])
        self.assertEqual(r["total_cases"], 50)
        self.assertEqual(r["total_failures"], 0)
        self.assertEqual(r["failures"], [])
        self.assertEqual(set(r["suites"]), {"golden_30", "golden_20"})
        for suite in ("golden_30", "golden_20"):
            m = r["suites"][suite]
            self.assertTrue(m["passed"], suite)
            self.assertTrue(all(m["checks"].values()), suite)

    def test_four_numbers_and_thresholds(self):
        r = self.report
        m30 = r["suites"]["golden_30"]
        self.assertEqual(m30["n_cases"], 30)
        self.assertGreaterEqual(m30["citation_accuracy"], 0.80)
        self.assertEqual(m30["refusal_accuracy"], 1.0)
        self.assertGreaterEqual(m30["template_hit_rate"], 0.90)
        self.assertLess(m30["p95_offline_ms"], 3000.0)
        self.assertGreater(m30["p95_histogram_ms"], 0.0)
        self.assertEqual(m30["false_refusal_rate"], 0.0)
        self.assertEqual(m30["n_refusal"], 5)
        self.assertEqual(m30["n_clarify"], 2)
        m20 = r["suites"]["golden_20"]
        self.assertEqual(m20["n_cases"], 20)
        self.assertGreaterEqual(m20["citation_accuracy"], 0.85)
        self.assertEqual(m20["refusal_accuracy"], 1.0)
        self.assertEqual(m20["n_refusal"], 8)
        self.assertEqual(r["snapshot"]["mart_rows"], 8)
        self.assertEqual(r["snapshot"]["announcement_chunks"], 2)
        self.assertEqual(r["snapshot"]["data_as_of"], "2026-12-20")

    def test_report_markdown_sections(self):
        md = render_markdown(self.report)
        for kw in ("引用正确率", "拒答正确率", "模板命中率", "P95 离线", "P95 桶上界", "失败案例", "无失败案例", "全部门槛通过", "✅ 通过"):
            self.assertIn(kw, md)
        self.assertIn("golden_30", md)
        self.assertIn("golden_20", md)

    def test_report_files_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            rep = run_eval(out_dir=tmp, generated_at="2026-12-20T00:00:00+00:00")
            jp, mp = Path(tmp) / "latest.json", Path(tmp) / "latest.md"
            self.assertTrue(jp.exists() and mp.exists())
            loaded = json.loads(jp.read_text(encoding="utf-8"))
            self.assertEqual(loaded["suites"], rep["suites"])
            self.assertEqual(loaded["generated_at"], "2026-12-20T00:00:00+00:00")
            self.assertIn("生成时间", mp.read_text(encoding="utf-8"))
            self.assertTrue(loaded["all_passed"])

    def test_determinism_same_snapshot(self):
        r2 = run_eval(write=False)
        for suite in ("golden_30", "golden_20"):
            a = {k: v for k, v in self.report["suites"][suite].items() if not k.startswith("p95")}
            b = {k: v for k, v in r2["suites"][suite].items() if not k.startswith("p95")}
            self.assertEqual(a["citation_accuracy"], b["citation_accuracy"])
            self.assertEqual(a["refusal_accuracy"], b["refusal_accuracy"])
            self.assertEqual(a["template_hit_rate"], b["template_hit_rate"])
            self.assertEqual(a["n_citation_ok"], b["n_citation_ok"])
            self.assertEqual(a["n_refusal_ok"], b["n_refusal_ok"])
        self.assertEqual(r2["failures"], self.report["failures"])

    def test_cli_main_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc = eval_runner.main(["--cases-dir", str(DEFAULT_CASES_DIR), "--out-dir", tmp])
            self.assertEqual(rc, 0)
            self.assertTrue((Path(tmp) / "latest.json").exists())
            self.assertTrue((Path(tmp) / "latest.md").exists())

    def test_cli_main_fails_on_bad_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            cdir = Path(tmp) / "cases"
            cdir.mkdir()
            bad = {
                "id": "B001", "suite": "golden_30", "question": "湖南有哪些在报岗位？", "expected_template": "T02",
                "expected_filters": {"scope": "cs", "region": "湖南"}, "expected_citations_min": 1,
                "expect_refusal": False, "refusal_reason": None, "expected_answerable": True, "notes": "故意写错模板",
            }
            (cdir / "golden_30.jsonl").write_text(json.dumps(bad, ensure_ascii=False) + "\n", encoding="utf-8")
            rc = eval_runner.main(["--cases-dir", str(cdir), "--out-dir", str(Path(tmp) / "rep")])
            self.assertEqual(rc, 1)
            rep = json.loads((Path(tmp) / "rep" / "latest.json").read_text(encoding="utf-8"))
            self.assertFalse(rep["all_passed"])
            self.assertGreater(rep["total_failures"], 0)
            self.assertTrue(any(f["category"] == "路由错" for f in rep["failures"]))

    def test_load_cases_requires_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "golden_30.jsonl").write_text('{"id": "Z1", "question": "x"}\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_cases(tmp)
        cases = load_cases()
        self.assertEqual(len(cases), 50)


class FailureClassificationTest(_Base):
    def test_routing_wrong(self):
        cats = self.cats(self.make_case(expected_template="T02", expected_filters={"scope": "cs", "region": "湖南"}))
        self.assertIn("路由错", cats)

    def test_filters_wrong(self):
        cats = self.cats(self.make_case(expected_filters={"region": "江西"}))
        self.assertIn("口径错", cats)
        self.assertIn("引用缺失", cats)  # 湖南岗位不在江西结果集里

    def test_citation_missing(self):
        cats = self.cats(self.make_case(expected_citations_min=99))
        self.assertIn("引用缺失", cats)

    def test_false_refusal(self):
        case = self.make_case(
            question="西藏有哪些在报岗位？", expected_template="T01", expected_filters={"region": "西藏"},
            expected_citations_min=1, expect_refusal=False, expected_answerable=True,
        )
        cats = self.cats(case)
        self.assertIn("误拒", cats)

    def test_missed_refusal(self):
        case = self.make_case(expect_refusal=True, refusal_reason="NO_EVIDENCE", expected_answerable=False)
        self.assertIn("漏拒", self.cats(case))

    def test_refusal_reason_mismatch(self):
        case = self.make_case(
            question="西藏有哪些在报岗位？", expected_template="T01", expected_filters={"region": "西藏"},
            expected_citations_min=0, expect_refusal=True, refusal_reason="OUT_OF_SCOPE", expected_answerable=False,
        )
        self.assertIn("拒答原因错", self.cats(case))

    def test_clarify_mismatch_and_missing_slots(self):
        c1 = self.make_case(expected_template="CLARIFY", expected_filters={}, expected_citations_min=0, expected_answerable=False)
        self.assertIn("路由错", self.cats(c1))
        c2 = self.make_case(
            question="有哪些岗位？", expected_template="CLARIFY", expected_filters={}, expected_citations_min=0,
            expected_answerable=False, expected_missing_slots=["keyword"],
        )
        self.assertEqual(self.cats(c2), {"口径错"})

    def test_expect_error_passes(self):
        case = self.make_case(
            question="查岗位详情", expected_template="T10", expected_filters={}, expected_citations_min=0,
            expect_error="INVALID_PARAM", expected_answerable=False,
        )
        res = evaluate_case(case, self.registry, self.executor)
        self.assertEqual(res["failures"], [])
        self.assertEqual(res["outcome"]["kind"], "ERROR")
        self.assertEqual(res["outcome"]["error"], "INVALID_PARAM")

    def test_metrics_math_synthetic(self):
        cases = [
            self.make_case(id="S1"),
            self.make_case(id="S2", question="江西有哪些在报岗位？", expected_filters={"region": "江西"}),
            self.make_case(id="S3", expected_citations_min=99),
            self.make_case(id="S4", question="西藏有哪些在报岗位？", expected_filters={"region": "西藏"},
                           expected_citations_min=0, expect_refusal=True, refusal_reason="NO_EVIDENCE", expected_answerable=False),
        ]
        results = [evaluate_case(c, self.registry, self.executor) for c in cases]
        m = compute_suite_metrics(results, "golden_30")
        self.assertEqual(m["n_cases"], 4)
        self.assertEqual(m["n_answerable"], 3)
        self.assertEqual(m["n_refusal"], 1)
        self.assertEqual(m["n_citation_ok"], 2)
        self.assertAlmostEqual(m["citation_accuracy"], round(2 / 3, 4))
        self.assertEqual(m["refusal_accuracy"], 1.0)
        self.assertEqual(m["false_refusal_rate"], 0.0)
        self.assertFalse(m["checks"]["citation_accuracy"])
        self.assertFalse(m["checks"]["no_failure_cases"])
        self.assertFalse(m["passed"])


class TruncationTest(unittest.TestCase):
    """覆盖矩阵第 12 格（截断）：合成 25 行 > T12 max_rows=20。"""

    def test_truncation_with_synthetic_many_rows(self):
        conn = sqlite3.connect(":memory:")
        init_schema(conn)
        rows = []
        for i in range(25):
            rows.append((
                f"{i + 1:016x}", "qgsydw", f"https://ex/m{i}", "湖南", f"测试单位{i}", f"测试岗{i}", 1, 1, 1, 0, 1, 1,
                "2026-11-20", "2026-12-31", 11, 0, "2026-12-01T08:00:00+00:00", "2026-12-20T08:00:00+00:00", "2026-12-20",
            ))
        conn.executemany(
            "INSERT INTO mart_jobs_active (row_id, source, source_url, region, unit, name, headcount, degree_ok, fresh_ok,"
            " major_unlimited, major_cs, match, publish_date, deadline, days_to_deadline, needs_manual_review,"
            " first_seen, last_seen, data_as_of) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        conn.commit()
        registry = build_all_registry()
        executor = ReadOnlyExecutor(conn)
        spec = registry.get("T12")
        res = executor.execute(spec, {"region": "湖南", "degree_ok": -1, "fresh_ok": 1, "major_mode": "any"})
        self.assertEqual(res.total_count, 25)
        self.assertEqual(len(res.rows), 20)
        self.assertTrue(res.truncated)
        ans = compose_answer("湖南应届岗位", res)
        self.assertTrue(ans.truncated)
        self.assertIn("共 25 条符合条件", ans.text)
        self.assertIn("仅展示前 5 条", ans.text)  # 默认 max_preview=5
        self.assertEqual(len(ans.citations), 5)
        ans20 = compose_answer("湖南应届岗位", res, max_preview=20)
        self.assertEqual(len(ans20.citations), 20)
        case = {
            "id": "TR1", "suite": "golden_30", "question": "湖南应届岗位", "expected_template": "T12",
            "expected_filters": {"region": "湖南", "degree_ok": -1, "fresh_ok": 1, "major_mode": "any"},
            "expected_citations_min": 5, "expect_refusal": False, "refusal_reason": None,
            "expected_answerable": True, "notes": "截断",
        }
        out = evaluate_case(case, registry, executor)
        self.assertTrue(out["outcome"]["truncated"])
        self.assertEqual(out["failures"], [])


if __name__ == "__main__":
    unittest.main()
