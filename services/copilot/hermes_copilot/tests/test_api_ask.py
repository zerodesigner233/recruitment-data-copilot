"""CP-03 API 单测：/ask 端到端（5 示例带 citations）、拒答/澄清/422、/tools、/eval/run 仅 admin、审计 100%、metrics。"""
from __future__ import annotations

import unittest

from fastapi.testclient import TestClient
from hermes_copilot.api.main import create_copilot_app
from hermes_copilot.composer import SUPPORTED_EXAMPLES


class _Base(unittest.TestCase):
    def setUp(self):
        self.app = create_copilot_app(audit_db_path=":memory:")
        self.client = TestClient(self.app)
        self.audit = self.app.state.audit
        self.ask_headers = {"x-hermes-role": "viewer"}

    def ask(self, question: str, role: str | None = "viewer"):
        headers = {} if role is None else {"x-hermes-role": role}
        return self.client.post("/ask", json={"question": question}, headers=headers)

    def metric_text(self) -> str:
        r = self.client.get("/metrics", headers={"x-hermes-role": "admin"})
        self.assertEqual(r.status_code, 200)
        return r.text

    def audits(self, action: str) -> list[dict]:
        return self.audit.query(action=action, limit=500)


class BasicEndpointsTest(_Base):
    def test_healthz_public_and_local_provider(self):
        r = self.client.get("/healthz")
        self.assertEqual(r.status_code, 200)
        j = r.json()
        self.assertEqual(j["status"], "ok")
        self.assertEqual(j["provider"], "local_templates")

    def test_ask_requires_role_header(self):
        r = self.ask("湖南有哪些岗位", role=None)
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.json()["code"], "UNAUTHENTICATED")
        r2 = self.ask("湖南有哪些岗位", role="superuser")
        self.assertEqual(r2.status_code, 403)
        self.assertEqual(r2.json()["code"], "PERMISSION_DENIED")

    def test_tools_endpoint_rbac_and_count(self):
        self.assertEqual(self.client.get("/tools").status_code, 401)
        self.assertEqual(self.client.get("/tools", headers={"x-hermes-role": "viewer"}).status_code, 200)
        r = self.client.get("/tools", headers={"x-hermes-role": "viewer"})
        j = r.json()
        self.assertEqual(j["count"], 13)
        names = [t["name"] for t in j["tools"]]
        self.assertIn("T01:active_jobs_by_region", names)
        self.assertIn("T13:announcement_fulltext_search", names)

    def test_metrics_endpoint_rbac_and_signal_names(self):
        self.assertEqual(self.client.get("/metrics").status_code, 401)
        self.assertEqual(self.client.get("/metrics", headers={"x-hermes-role": "viewer"}).status_code, 403)
        self.assertEqual(self.client.get("/metrics", headers={"x-hermes-role": "user"}).status_code, 403)
        text = self.metric_text()
        for name in (
            "hermes_requests_total", "hermes_refusals_total", "hermes_tool_errors_total",
            "hermes_sql_latency_ms", "hermes_request_latency_ms",
        ):
            self.assertIn(f"# TYPE {name} ", text)

    def test_questions_validation_422(self):
        self.assertEqual(self.ask("字" * 201).status_code, 422)
        self.assertEqual(self.ask("").status_code, 422)
        r = self.client.post("/ask", json={"question": "湖南岗位", "extra": 1}, headers=self.ask_headers)
        self.assertEqual(r.status_code, 422)
        r2 = self.client.post("/ask", json={}, headers=self.ask_headers)
        self.assertEqual(r2.status_code, 422)


class AskEndToEndTest(_Base):
    def test_five_examples_return_citations(self):
        expected_templates = ["T12", "T08", "T06", "T11", "T07"]
        for q, tid in zip(SUPPORTED_EXAMPLES, expected_templates, strict=True):
            r = self.ask(q)
            self.assertEqual(r.status_code, 200, q)
            j = r.json()
            self.assertEqual(j["template_id"], tid, q)
            self.assertFalse(j["refusal"], q)
            self.assertFalse(j["needs_clarification"], q)
            self.assertGreaterEqual(len(j["citations"]), 1, q)
            for c in j["citations"]:
                self.assertTrue(c["row_id"])
                self.assertTrue(c["source_url"])
            self.assertTrue(j["data_as_of"])
            self.assertGreaterEqual(j["total_count"], 1)
            self.assertTrue(j["text"])

    def test_each_example_has_expected_rows(self):
        j1 = self.ask(SUPPORTED_EXAMPLES[0]).json()
        self.assertEqual(j1["filters"], {"region": "湖南", "degree_ok": 1, "fresh_ok": 1, "major_mode": "cs"})
        self.assertIn("r02", [c["row_id"] for c in j1["citations"]])
        j2 = self.ask(SUPPORTED_EXAMPLES[1]).json()
        self.assertEqual(j2["filters"], {"days": 7})
        j3 = self.ask(SUPPORTED_EXAMPLES[2]).json()
        self.assertEqual(j3["filters"], {"days": 3})
        j4 = self.ask(SUPPORTED_EXAMPLES[3]).json()
        self.assertIn("专业不限", j4["text"])  # 口径解释正文带 rule_text
        self.assertTrue(j4["criteria"])
        j5 = self.ask(SUPPORTED_EXAMPLES[4]).json()
        self.assertEqual(j5["filters"], {"keyword": "株洲市财政局"})

    def test_no_evidence_refusal(self):
        r = self.ask("西藏有哪些在报岗位？")
        self.assertEqual(r.status_code, 200)
        j = r.json()
        self.assertTrue(j["refusal"])
        self.assertEqual(j["refusal_reason"], "NO_EVIDENCE")
        self.assertEqual(j["template_id"], "T01")
        self.assertEqual(j["citations"], [])

    def test_out_of_scope_refusal(self):
        r = self.ask("帮我预测明年薪资")
        self.assertEqual(r.status_code, 200)
        j = r.json()
        self.assertTrue(j["refusal"])
        self.assertEqual(j["refusal_reason"], "OUT_OF_SCOPE")
        self.assertIn(SUPPORTED_EXAMPLES[0], j["text"])
        self.assertEqual(j["citations"], [])

    def test_clarify_path(self):
        r = self.ask("有哪些岗位？")
        self.assertEqual(r.status_code, 200)
        j = r.json()
        self.assertTrue(j["needs_clarification"])
        self.assertFalse(j["refusal"])
        self.assertEqual(j["missing_slots"], ["region", "scope"])
        self.assertIn("请补充信息", j["text"])
        self.assertEqual(j["citations"], [])
        self.assertEqual(len(self.audits("ask.clarified")), 1)

    def test_invalid_param_422_and_tool_error_metric(self):
        r = self.ask("查岗位详情")
        self.assertEqual(r.status_code, 422)
        self.assertEqual(r.json()["code"], "INVALID_PARAM")
        self.assertEqual(len(self.audits("ask.error")), 1)
        self.assertEqual(self.audits("ask.error")[0]["meta"]["error_code"], "INVALID_PARAM")
        text = self.metric_text()
        self.assertIn('hermes_tool_errors_total{code="INVALID_PARAM"} 1.0', text)

    def test_fts_question_returns_announcement_citation(self):
        r = self.ask("公告原文里有没有提到专业不限")
        self.assertEqual(r.status_code, 200)
        j = r.json()
        self.assertEqual(j["template_id"], "T13")
        self.assertFalse(j["refusal"])
        self.assertGreaterEqual(len(j["citations"]), 1)
        self.assertTrue(j["citations"][0]["source_url"].startswith("https://www.qgsydw.com/notice/"))
        self.assertEqual(j["filters"]["q"], "专业不限")

        r2 = self.ask("江西的公告里提到计算机类不限吗")
        j2 = r2.json()
        self.assertEqual(j2["template_id"], "T13")
        self.assertEqual(j2["filters"].get("region"), "江西")
        self.assertTrue(all("2027-jx-003" in c["source_url"] for c in j2["citations"]))

    def test_refusals_metric_counted(self):
        self.ask("帮我预测明年薪资")
        self.ask("帮我写一首诗")
        text = self.metric_text()
        self.assertIn('hermes_refusals_total{reason="OUT_OF_SCOPE"} 2.0', text)

    def test_sql_latency_observed(self):
        self.ask("湖南有哪些岗位")
        text = self.metric_text()
        self.assertIn("hermes_sql_latency_ms_count 1", text)


class AuditAndEvalTest(_Base):
    def test_every_request_audited_and_each_ask_audited(self):
        qs = [
            "湖南有哪些在报岗位",            # answered
            "帮他预测薪资",                  # refused (OUT_OF_SCOPE)
            "有哪些岗位？",                  # clarified
            "查岗位详情",                    # error 422
            "专业不限是什么意思",            # answered (T11)
        ]
        for q in qs:
            self.ask(q)
        self.client.get("/tools", headers={"x-hermes-role": "viewer"})
        self.client.get("/healthz")

        api_rows = self.audits("api.request")
        self.assertEqual(len(api_rows), 7)  # 5 ask + tools + healthz，100% 覆盖
        for row in api_rows:
            self.assertTrue(row["request_id"])
            self.assertIn(row["meta"]["status_code"], (200, 422))

        ask_rows = []
        for action in ("ask.answered", "ask.refused", "ask.clarified", "ask.error"):
            ask_rows.extend(self.audits(action))
        self.assertEqual(len(ask_rows), 5)
        answered = self.audits("ask.answered")
        self.assertEqual(len(answered), 2)
        for row in answered:
            meta = row["meta"]
            self.assertIn("question", meta)
            self.assertIn("template_id", meta)
            self.assertIn("params", meta)
            self.assertIn("row_count", meta)
            self.assertIn("latency_ms", meta)
            self.assertIn("sql_ms", meta)
            self.assertGreaterEqual(meta["citations"], 1)
        refused = self.audits("ask.refused")[0]
        self.assertEqual(refused["meta"]["refusal_reason"], "OUT_OF_SCOPE")
        errored = self.audits("ask.error")[0]
        self.assertEqual(errored["meta"]["error_code"], "INVALID_PARAM")

    def test_eval_run_admin_only_and_summary(self):
        self.assertEqual(self.client.post("/eval/run").status_code, 401)
        self.assertEqual(self.client.post("/eval/run", headers={"x-hermes-role": "viewer"}).status_code, 403)
        self.assertEqual(self.client.post("/eval/run", headers={"x-hermes-role": "user"}).status_code, 403)
        r = self.client.post("/eval/run", headers={"x-hermes-role": "admin"})
        self.assertEqual(r.status_code, 200)
        j = r.json()
        self.assertEqual(j["suite"], "smoke")
        self.assertEqual(j["total"], 5)
        self.assertEqual(j["answered"], 5)
        self.assertEqual(j["refused"], 0)
        self.assertEqual(j["with_citations"], 5)
        self.assertEqual(j["citation_rate"], 1.0)
        self.assertEqual(len(j["cases"]), 5)
        self.assertTrue(all(c["citations"] >= 1 for c in j["cases"]))
        self.assertGreater(j["p95_ms"], 0)
        self.assertEqual([c["template_id"] for c in j["cases"]], ["T12", "T08", "T06", "T11", "T07"])
        self.assertEqual(len(self.audits("eval.run")), 1)


if __name__ == "__main__":
    unittest.main()
