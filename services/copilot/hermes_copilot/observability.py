"""CP-05 可观测接入：route→tool_call→sql_exec→compose 四段 span + 标准指标。

- 本地 JSON 结构化日志（hermes_platform.logging / hermes_platform.metrics），无 langfuse 硬依赖；
- 可选 exporter 钩子：任何 `export(record)` 对象或 callable 都能挂（例如包一层 langfuse 客户端）。
"""
from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from hermes_platform.logging import get_logger, get_request_id

SPAN_ROUTE = "route"
SPAN_TOOL_CALL = "tool_call"
SPAN_SQL_EXEC = "sql_exec"
SPAN_COMPOSE = "compose"
SPAN_ORDER = (SPAN_ROUTE, SPAN_TOOL_CALL, SPAN_SQL_EXEC, SPAN_COMPOSE)

_SQL_BUCKETS = (1, 5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000)
_REQUEST_BUCKETS = (10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000)

_log = get_logger("hermes_copilot.observability")
_exporters: list[Any] = []


def copilot_metrics(registry: Any) -> dict[str, Any]:
    """在给定 Registry 上注册 copilot 五类标准指标（名称对齐 hermes_platform.metrics.default_metrics）。"""
    return {
        "requests_total": registry.counter("hermes_requests_total", "HTTP 请求总数", ("path", "status")),
        "refusals_total": registry.counter("hermes_refusals_total", "拒答次数", ("reason",)),
        "tool_errors_total": registry.counter("hermes_tool_errors_total", "工具/执行器错误数", ("code",)),
        "sql_latency_ms": registry.histogram(
            "hermes_sql_latency_ms", "SQL 执行耗时(ms)", buckets=_SQL_BUCKETS
        ),
        "request_latency_ms": registry.histogram(
            "hermes_request_latency_ms", "端到端请求耗时(ms)", buckets=_REQUEST_BUCKETS
        ),
    }


def render_metrics(registry: Any) -> str:
    return registry.render()


def record_request(metrics: dict[str, Any], *, path: str, status: int | str, elapsed_ms: float) -> None:
    metrics["requests_total"].inc(path=path, status=str(status))
    metrics["request_latency_ms"].observe(elapsed_ms)


def record_refusal(metrics: dict[str, Any], reason: str | None) -> None:
    metrics["refusals_total"].inc(reason=reason or "UNKNOWN")


def record_error(metrics: dict[str, Any], code: str | None) -> None:
    metrics["tool_errors_total"].inc(code=code or "UNKNOWN")


class CallableExporter:
    """langfuse 等后端的可选适配壳：只包一个 sink(record)，模块本身不 import langfuse。"""

    def __init__(self, sink: Callable[[dict[str, Any]], None]):
        self._sink = sink

    def export(self, record: dict[str, Any]) -> None:
        self._sink(record)


def register_exporter(exporter: Any) -> None:
    """注册可选导出器：实现 export(record) 或本身是 callable；未注册时只用本地 JSON 日志。"""
    if exporter not in _exporters:
        _exporters.append(exporter)


def unregister_exporter(exporter: Any) -> None:
    if exporter in _exporters:
        _exporters.remove(exporter)


def _export(record: dict[str, Any]) -> None:
    for exporter in list(_exporters):
        try:
            if hasattr(exporter, "export"):
                exporter.export(record)
            else:
                exporter(record)
        except Exception as exc:
            _log.warning(
                "observability.exporter_error",
                extra={"extra_fields": {"error": repr(exc)[:160]}},
            )


def _emit(event: str, payload: dict[str, Any]) -> dict[str, Any]:
    rid = payload.get("request_id") or get_request_id()
    body = {"request_id": rid, **payload}
    _log.log(logging.INFO, event, extra={"extra_fields": body})
    record = {"event": event, **body}
    _export(record)
    return body


@dataclass
class SpanTrace:
    """一次 /ask 请求内各段 span 的耗时汇总（落一条 ask.trace 结构化日志）。"""

    request_id: str = ""
    template_id: str | None = None
    spans: dict[str, float] = field(default_factory=dict)
    error_code: str | None = None
    refusal_reason: str | None = None

    def set_template(self, template_id: str | None) -> None:
        self.template_id = template_id

    def set_span(self, name: str, duration_ms: float) -> None:
        self.spans[name] = round(duration_ms, 3)

    @property
    def total_ms(self) -> float:
        return round(sum(self.spans.values()), 3)

    def payload(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id or get_request_id(),
            "template_id": self.template_id,
            "spans": {k: self.spans[k] for k in SPAN_ORDER if k in self.spans},
            "total_ms": self.total_ms,
            "error_code": self.error_code,
            "refusal_reason": self.refusal_reason,
        }

    def emit(self) -> dict[str, Any]:
        payload = self.payload()
        _emit("ask.trace", payload)
        return payload


@dataclass
class Span:
    name: str
    trace: SpanTrace
    start: float = field(default_factory=time.perf_counter)
    template_id: str | None = None
    fields: dict[str, Any] = field(default_factory=dict)
    status: str = "ok"
    error_code: str | None = None
    duration_ms: float = 0.0

    def set(self, **kw: Any) -> None:
        if "template_id" in kw and kw["template_id"] is not None:
            self.template_id = kw["template_id"]
            self.trace.set_template(kw["template_id"])
        if "refusal_reason" in kw:
            self.trace.refusal_reason = kw["refusal_reason"]
        for k, v in kw.items():
            if k not in ("template_id", "refusal_reason"):
                self.fields[k] = v

    def record_error(self, exc: BaseException) -> None:
        self.status = "error"
        self.error_code = getattr(exc, "code", None) or type(exc).__name__
        self.trace.error_code = self.error_code


@contextlib.contextmanager
def span(
    name: str,
    *,
    trace: SpanTrace | None = None,
    template_id: str | None = None,
    latency_histogram: Any = None,
    **fields: Any,
) -> Iterator[Span]:
    """span 上下文管理器：结束（或异常）时写 span.end JSON 日志、记 trace 耗时、可观测 histogram。"""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("span 名字不能为空")
    trace = trace if trace is not None else SpanTrace(request_id=get_request_id())
    sp = Span(name=name, trace=trace, template_id=template_id, fields=dict(fields))
    if template_id:
        trace.set_template(template_id)
    try:
        yield sp
    except BaseException as exc:
        sp.record_error(exc)
        raise
    finally:
        sp.duration_ms = (time.perf_counter() - sp.start) * 1000.0
        trace.set_span(name, sp.duration_ms)
        if latency_histogram is not None:
            latency_histogram.observe(sp.duration_ms)
        payload: dict[str, Any] = {
            "request_id": trace.request_id or get_request_id(),
            "span": name,
            "duration_ms": round(sp.duration_ms, 3),
            "status": sp.status,
            "template_id": sp.template_id or trace.template_id,
        }
        if sp.error_code:
            payload["error_code"] = sp.error_code
        payload.update(sp.fields)
        _emit("span.end", payload)
