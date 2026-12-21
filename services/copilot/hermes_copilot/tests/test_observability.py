"""CP-05 可观测单测：四段 span 结构化日志（request_id/耗时/template_id）、/metrics 五类输出、
拒答/错误计数、可选 exporter 隔离、非法输入与越权反例。"""
from __future__ import annotations

import json
import logging
import unittest

from fastapi.testclient import TestClient
from hermes_copilot.api.main import create_copilot_app
from hermes_copilot.composer import SUPPORTED_EXAMPLES
from hermes_copilot.observability import (
    SPAN_COMPOSE,
    SPAN_ORDER,
    SPAN_ROUTE,
    SPAN_SQL_EXEC,
    SPAN_TOOL_CALL,
    CallableExporter,
    SpanTrace,
    register_exporter,
    span,
    unregister_exporter,
)
from hermes_platform.errors import InvalidParamError
from hermes_platform.logging import JsonFormatter, request_context

LOGGER_NAME = "hermes_copilot.observability"


class _JsonCapture(logging.Handler):
    """把 observability logger 的真实 JSON 日志行解析回 dict，供断言。"""

    def __init__(self) -> None:
        super().__init__()
        self.formatter = JsonFormatter()
        self.lines: list[dict] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(json.loads(self.formatter.format(record)))


class SpanUnitTest(unittest.TestCase):
    def setUp(self):
        self.logger = logging.getLogger(LOGGER_NAME)
        self.capture = _JsonCapture()
        self.logger.addHandler(self.capture)

    def tearDown(self):
        self.logger.removeHandler(self.capture)

    def test_four_spans_and_trace_log_have_request_id_template_and_durations(self):
        trace = SpanTrace(request_id="req-unit-1")
        with request_context("req-unit-1"):
            with span(SPAN_ROUTE, trace=trace) as route_span:
                route_span.set(template_id="T12")
            with span(SPAN_TOOL_CALL, trace=trace, template_id="T12"):
                with span(SPAN_SQL_EXEC, trace=trace, template_id="T12"):
                    pass
            with span(SPAN_COMPOSE, trace=trace, template_id="T12"):
                pass
        summary = trace.emit()

        self.assertEqual(list(summary["spans"]), list(SPAN_ORDER))
        self.assertEqual(summary["template_id"], "T12")
        self.assertEqual(summary["request_id"], "req-unit-1")
        self.assertEqual(summary["total_ms"], round(sum(summary["spans"].values()), 3))

        span_lines = [ln for ln in self.capture.lines if ln["event"] == "span.end"]
        self.assertEqual(
            [ln["span"] for ln in span_lines], [SPAN_ROUTE, SPAN_SQL_EXEC, SPAN_TOOL_CALL, SPAN_COMPOSE]
        )
        for line in span_lines:
            self.assertEqual(line["request_id"], "req-unit-1")
            self.assertEqual(line["template_id"], "T12")
            self.assertEqual(line["status"], "ok")
            self.assertGreaterEqual(line["duration_ms"], 0)
            self.assertIn("ts", line)
            self.assertEqual(line["logger"], LOGGER_NAME)

        trace_lines = [line for line in self.capture.lines if line["event"] == "ask.trace"]
        self.assertEqual(len(trace_lines), 1)
        line = trace_lines[0]
        self.assertEqual(line["request_id"], "req-unit-1")
        self.assertEqual(line["template_id"], "T12")
        self.assertEqual(list(line["spans"]), list(SPAN_ORDER))
        for key in SPAN_ORDER:
            self.assertGreaterEqual(line["spans"][key], 0)

    def test_span_error_records_error_code_and_is_not_swallowed(self):
        trace = SpanTrace(request_id="req-unit-err")
        with self.assertRaises(InvalidParamError):
            with span(SPAN_TOOL_CALL, trace=trace, template_id="T10") as sp:
                sp.set(param_keys=["row_id"])
                raise InvalidParamError("row_id 非法")

        self.assertEqual(trace.error_code, "INVALID_PARAM")
        line = [ln for ln in self.capture.lines if ln["event"] == "span.end"][-1]
        self.assertEqual(line["status"], "error")
        self.assertEqual(line["error_code"], "INVALID_PARAM")
        self.assertEqual(line["request_id"], "req-unit-err")
        self.assertEqual(line["param_keys"], ["row_id"])

    def test_non_hermes_exception_falls_back_to_class_name(self):
        trace = SpanTrace(request_id="req-unit-exc")
        with self.assertRaises(ZeroDivisionError):
            with span(SPAN_SQL_EXEC, trace=trace):
                raise ZeroDivisionError("boom")
        line = [ln for ln in self.capture.lines if ln["event"] == "span.end"][-1]
        self.assertEqual(line["error_code"], "ZeroDivisionError")
        self.assertEqual(trace.error_code, "ZeroDivisionError")

    def test_blank_span_name_rejected(self):
        with self.assertRaises(ValueError):
            with span("   "):
                pass
        with self.assertRaises(ValueError):
            with span(""):
                pass

    def test_optional_exporter_hook_and_failure_isolation(self):
        collected: list[dict] = []

        class _BrokenExporter:
            def export(self, record):
                raise RuntimeError("backend down")

        exporter = CallableExporter(collected.append)
        broken = _BrokenExporter()
        register_exporter(exporter)
        register_exporter(broken)
        try:
            trace = SpanTrace(request_id="req-unit-export")
            with span(SPAN_ROUTE, trace=trace):
                pass
            trace.emit()
        finally:
            unregister_exporter(exporter)
            unregister_exporter(broken)

        events = [r["event"] for r in collected]
        self.assertIn("span.end", events)
        self.assertIn("ask.trace", events)
        warnings = [ln for ln in self.capture.lines if ln["event"] == "observability.exporter_error"]
        self.assertGreaterEqual(len(warnings), 1)


class ApiObservabilityTest(unittest.TestCase):
    def setUp(self):
        self.app = create_copilot_app(audit_db_path=":memory:")
        self.client = TestClient(self.app)
        self.logger = logging.getLogger(LOGGER_NAME)
        self.capture = _JsonCapture()
        self.logger.addHandler(self.capture)

    def tearDown(self):
        self.logger.removeHandler(self.capture)

    def ask(self, question: str, role: str | None = "viewer"):
        headers = {} if role is None else {"x-hermes-role": role}
        return self.client.post("/ask", json={"question": question}, headers=headers)

    def metric_text(self) -> str:
        r = self.client.get("/metrics", headers={"x-hermes-role": "admin"})
        self.assertEqual(r.status_code, 200)
        return r.text

    def test_ask_emits_four_spans_and_metrics_five_families(self):
        r = self.ask(SUPPORTED_EXAMPLES[0])
        self.assertEqual(r.status_code, 200)
        body = r.json()
        rid = r.headers["x-request-id"]

        trace_lines = [ln for ln in self.capture.lines if ln["event"] == "ask.trace"]
        self.assertEqual(len(trace_lines), 1)
        line = trace_lines[0]
        self.assertEqual(line["request_id"], rid)
        self.assertEqual(line["template_id"], body["template_id"])
        self.assertEqual(line["template_id"], "T12")
        self.assertEqual(list(line["spans"]), list(SPAN_ORDER))
        for key in SPAN_ORDER:
            self.assertGreaterEqual(line["spans"][key], 0)
        self.assertIsNone(line["error_code"])
        self.assertIsNone(line["refusal_reason"])

        span_lines = [ln for ln in self.capture.lines if ln["event"] == "span.end"]
        self.assertEqual([ln["span"] for ln in span_lines], [SPAN_ROUTE, SPAN_SQL_EXEC, SPAN_TOOL_CALL, SPAN_COMPOSE])
        for ln in span_lines:
            self.assertEqual(ln["request_id"], rid)
            self.assertEqual(ln["template_id"], "T12")

        text = self.metric_text()
        for name in (
            "hermes_requests_total", "hermes_refusals_total", "hermes_tool_errors_total",
            "hermes_sql_latency_ms", "hermes_request_latency_ms",
        ):
            self.assertIn(f"# TYPE {name} ", text)
        self.assertIn('hermes_requests_total{path="/ask",status="200"} 1.0', text)
        self.assertIn("hermes_sql_latency_ms_count 1", text)

    def test_refusal_reasons_and_tool_error_codes_counted(self):
        r_out = self.ask("帮我预测明年薪资")
        self.assertEqual(r_out.status_code, 200)
        self.assertEqual(r_out.json()["refusal_reason"], "OUT_OF_SCOPE")
        r_empty = self.ask("西藏有哪些在报岗位？")
        self.assertEqual(r_empty.status_code, 200)
        self.assertEqual(r_empty.json()["refusal_reason"], "NO_EVIDENCE")

        r_bad = self.ask("查岗位详情")
        self.assertEqual(r_bad.status_code, 422)
        self.assertEqual(r_bad.json()["code"], "INVALID_PARAM")
        bad_rid = r_bad.headers["x-request-id"]
        bad_trace = [ln for ln in self.capture.lines if ln["event"] == "ask.trace" and ln["request_id"] == bad_rid]
        self.assertEqual(len(bad_trace), 1)
        self.assertEqual(bad_trace[0]["error_code"], "INVALID_PARAM")
        self.assertEqual(list(bad_trace[0]["spans"]), [SPAN_ROUTE, SPAN_TOOL_CALL])

        text = self.metric_text()
        self.assertIn('hermes_refusals_total{reason="OUT_OF_SCOPE"} 1.0', text)
        self.assertIn('hermes_refusals_total{reason="NO_EVIDENCE"} 1.0', text)
        self.assertIn('hermes_tool_errors_total{code="INVALID_PARAM"} 1.0', text)

    def test_clarify_path_still_emits_trace_with_route_span(self):
        r = self.ask("有哪些岗位？")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["needs_clarification"])
        line = [ln for ln in self.capture.lines if ln["event"] == "ask.trace"][-1]
        self.assertEqual(line["request_id"], r.headers["x-request-id"])
        self.assertEqual(list(line["spans"]), [SPAN_ROUTE])
        self.assertIsNone(line["template_id"])

    def test_metrics_rbac_negative_and_unauthorized_not_leaked(self):
        for role in (None, "viewer", "user", "superuser"):
            headers = {} if role is None else {"x-hermes-role": role}
            r = self.client.get("/metrics", headers=headers)
            self.assertIn(r.status_code, (401, 403), role)
            self.assertNotIn("hermes_requests_total", r.text)

        r = self.client.post("/ask", json={"question": "湖南有哪些岗位"}, headers={"x-hermes-role": "superuser"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.capture.lines, [])
        text = self.metric_text()
        self.assertIn('hermes_requests_total{path="/ask",status="403"} 1.0', text)


if __name__ == "__main__":
    unittest.main()
