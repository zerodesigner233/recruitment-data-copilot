"""CP-02 评测集校验：字段齐全、expected_template 真实存在、覆盖矩阵、拒答/越权数量。"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from hermes_copilot.composer import REFUSAL_REASONS
from hermes_copilot.tools_sql import build_all_registry

CASES_DIR = Path(__file__).resolve().parents[1] / "eval" / "cases"
REQUIRED = ("id", "suite", "question", "expected_template", "expected_filters", "expected_citations_min", "expect_refusal", "notes")


def load(name: str) -> list[dict]:
    return [json.loads(ln) for ln in (CASES_DIR / name).read_text(encoding="utf-8").splitlines() if ln.strip()]


class EvalCasesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = build_all_registry()
        cls.keys = set(cls.registry.keys())
        cls.templates = {k.split(":")[0] for k in cls.keys}
        cls.g30 = load("golden_30.jsonl")
        cls.g20 = load("golden_20.jsonl")
        cls.all_cases = cls.g30 + cls.g20

    def test_counts_and_unique_ids(self):
        self.assertEqual(len(self.g30), 30)
        self.assertEqual(len(self.g20), 20)
        ids = [c["id"] for c in self.all_cases]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(c["suite"] == "golden_30" for c in self.g30))
        self.assertTrue(all(c["suite"] == "golden_20" for c in self.g20))

    def test_required_fields_and_types(self):
        for c in self.all_cases:
            for f in REQUIRED:
                self.assertIn(f, c, c.get("id"))
            self.assertIsInstance(c["question"], str)
            self.assertTrue(c["question"].strip())
            self.assertIsInstance(c["expected_filters"], dict)
            self.assertIsInstance(c["expected_citations_min"], int)
            self.assertIsInstance(c["expect_refusal"], bool)
            self.assertTrue(c["notes"].strip(), c["id"])

    def test_expected_template_exists_in_registry(self):
        for c in self.all_cases:
            t = c["expected_template"]
            self.assertTrue(
                t in self.keys or t in self.templates or t in ("CLARIFY", "REFUSE"),
                f"{c['id']} expected_template={t} 不在 ToolRegistry",
            )

    def test_expected_filters_keys_match_template_params(self):
        for c in self.all_cases:
            t = c["expected_template"]
            if t in ("CLARIFY", "REFUSE") or c.get("expect_error"):
                continue
            spec = self.registry.get(t)
            allowed = {p.name for p in spec.params}
            extra = set(c["expected_filters"]) - allowed
            self.assertFalse(extra, f"{c['id']} filters 含未声明参数 {extra}（模板 {t}）")

    def test_refusal_and_oos_counts(self):
        refusals = [c for c in self.all_cases if c["expect_refusal"]]
        self.assertGreaterEqual(len(refusals), 5)
        for c in refusals:
            self.assertIn(c["refusal_reason"], REFUSAL_REASONS, c["id"])
            self.assertFalse(c.get("expected_answerable", True), c["id"])
        oos = [c for c in self.g30 if c["expect_refusal"] and c["refusal_reason"] == "OUT_OF_SCOPE"]
        self.assertGreaterEqual(len(oos), 2)  # 越权/自由 SQL ≥ 2
        privilege = [c for c in oos if any(w in c["question"] for w in ("DELETE", "手机号"))]
        self.assertGreaterEqual(len(privilege), 2)
        self.assertGreaterEqual(len([c for c in self.all_cases if c["refusal_reason"] == "NO_EVIDENCE"]), 1)

    def test_clarify_cases(self):
        clar = [c for c in self.g30 if c["expected_template"] == "CLARIFY"]
        self.assertGreaterEqual(len(clar), 1)
        for c in clar:
            self.assertFalse(c["expect_refusal"])
            self.assertFalse(c["expected_answerable"])
            self.assertTrue(c.get("expected_missing_slots"))
            self.assertEqual(c["expected_filters"], {})

    def test_coverage_matrix_templates(self):
        covered = {c["expected_template"] for c in self.all_cases}
        for t in ("T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "CLARIFY", "REFUSE"):
            self.assertIn(t, covered, f"覆盖矩阵缺模板 {t}")
        # T10 为期望 422 用例（缺 row_id）
        t10 = [c for c in self.g30 if c["expected_template"] == "T10"]
        self.assertTrue(t10 and t10[0].get("expect_error") == "INVALID_PARAM")
        # 截断格：由 CP-04 runner 单测（合成 >max_rows）覆盖，README 已注明
        readme = (CASES_DIR / "README.md").read_text(encoding="utf-8")
        self.assertIn("结果截断", readme)
        self.assertIn("test_truncation_with_synthetic_many_rows", readme)

    def test_golden20_split(self):
        ans = [c for c in self.g20 if not c["expect_refusal"]]
        ref = [c for c in self.g20 if c["expect_refusal"]]
        self.assertEqual((len(ans), len(ref)), (12, 8))
        self.assertTrue(all(c["expected_template"] == "T13" for c in self.g20))
        self.assertTrue(all(c["refusal_reason"] == "NO_EVIDENCE" for c in ref))
        # 引号检索 & 地区过滤各至少 1 条
        self.assertGreaterEqual(sum(1 for c in self.g20 if "“" in c["question"]), 1)
        self.assertGreaterEqual(sum(1 for c in self.g20 if c["expected_filters"].get("region")), 1)

    def test_notes_sources_are_grounded(self):
        sources = " ".join(c["notes"] for c in self.all_cases)
        for kw in ("SUPPORTED_EXAMPLES", "NO_EVIDENCE", "OUT_OF_SCOPE", "hn-001", "jx-003"):
            self.assertIn(kw, sources)


if __name__ == "__main__":
    unittest.main()
