"""Copilot API（CP-03）：`/ask` `/tools` `/eval/run` `/healthz` `/metrics`（本地模板 provider，无外网依赖）。

鉴权（dev 口径，DES-02 权限矩阵）：请求头 `X-Hermes-Role: viewer|user|admin`（`Settings.role_header`）；
缺省/空 → 401 UNAUTHENTICATED；权限或角色门槛不足 → 403 PERMISSION_DENIED（hermes_platform.rbac）。
审计：每个请求写 `api.request`（中间件，100% 覆盖）；每次 /ask 另写 `ask.answered/ask.refused/ask.clarified/ask.error`
（问题摘要、模板、参数、行数、耗时、拒答原因、是否澄清）。
"""
from __future__ import annotations

import math
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from hermes_platform.audit import AuditLog
from hermes_platform.config import Settings
from hermes_platform.errors import HermesError, InvalidParamError, PermissionDeniedError
from hermes_platform.logging import get_request_id, request_context
from hermes_platform.metrics import Registry
from hermes_platform.rbac import Permission, Role, has_permission, parse_role
from starlette.middleware.base import BaseHTTPMiddleware

from ..composer import SUPPORTED_EXAMPLES, compose_answer, refuse
from ..executor import ReadOnlyExecutor
from ..observability import (
    SPAN_COMPOSE,
    SPAN_ROUTE,
    SPAN_SQL_EXEC,
    SPAN_TOOL_CALL,
    SpanTrace,
    copilot_metrics,
    record_error,
    record_refusal,
    record_request,
    render_metrics,
    span,
)
from ..router import route
from ..tools_sql import build_all_registry, validate_params_strict
from .schemas import AskRequest

__version__ = "0.1.0"
ROLE_LEVEL: dict[Role, int] = {Role.VIEWER: 0, Role.USER: 1, Role.ADMIN: 2}


def _role_or_none(request: Request, role_header: str) -> Role | None:
    raw = request.headers.get(role_header)
    if raw is None or not raw.strip():
        return None
    return parse_role(raw)


class _ObsMiddleware(BaseHTTPMiddleware):
    """请求计数 + 延迟 + request_id + 全量 api.request 审计。"""

    async def dispatch(self, request: Request, call_next):
        t0 = time.perf_counter()
        rid = uuid.uuid4().hex[:12]
        request.state.request_id = rid
        with request_context(rid):
            response = await call_next(request)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            app = request.app
            path = request.url.path
            record_request(app.state.metrics, path=path, status=response.status_code, elapsed_ms=elapsed_ms)
            raw_role = (request.headers.get(app.state.role_header) or "").strip().lower()
            role_label = raw_role if raw_role in ("viewer", "user", "admin") else (raw_role or "anonymous")
            app.state.audit.record(
                actor=f"role:{role_label}", role=role_label[:16], action="api.request", resource="copilot",
                resource_id=path, request_id=rid, status_code=response.status_code, elapsed_ms=round(elapsed_ms, 2),
            )
            response.headers.setdefault("x-request-id", rid)
            response.headers.setdefault("x-content-type-options", "nosniff")
            return response


def _ask_core(
    question: str,
    *,
    registry,
    executor,
    metrics: dict,
    audit: AuditLog,
    role: Role,
    request_id: str = "",
) -> dict:
    t0 = time.perf_counter()
    trace = SpanTrace(request_id=request_id or get_request_id())
    decision = None

    def audit_ask(action: str, **meta) -> None:
        audit.record(
            actor=f"role:{role.value}", role=role.value, action=action, resource="copilot.ask",
            resource_id=trace.request_id[:40], request_id=trace.request_id,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 2), **meta,
        )

    try:
        with span(SPAN_ROUTE, trace=trace) as route_span:
            decision = route(question)
            route_span.set(template_id=decision.template_id)

        if decision.needs_clarification:
            audit_ask("ask.clarified", question=question[:80], missing_slots=list(decision.missing_slots))
            return {
                "question": question, "text": decision.clarify_text, "template_id": None, "template_key": None,
                "evidence": [], "citations": [], "criteria": [], "refusal": False, "refusal_reason": None,
                "filters": {}, "data_as_of": None, "truncated": False, "total_count": 0,
                "needs_clarification": True, "missing_slots": list(decision.missing_slots),
            }

        if decision.template_id is None:
            with span(SPAN_COMPOSE, trace=trace) as compose_span:
                ans = refuse(question, "OUT_OF_SCOPE")
                compose_span.set(refusal_reason="OUT_OF_SCOPE", refusal=True)
            resp = ans.to_dict()
            resp["needs_clarification"] = False
            resp["missing_slots"] = []
            record_refusal(metrics, "OUT_OF_SCOPE")
            audit_ask("ask.refused", question=question[:80], template_id=None, refusal_reason="OUT_OF_SCOPE")
            return resp

        spec = registry.get(decision.template_id)
        template_id = spec.template_id
        with span(SPAN_TOOL_CALL, trace=trace, template_id=template_id) as tool_span:
            params = validate_params_strict(spec, decision.params)
            tool_span.set(param_keys=sorted(params))
            with span(
                SPAN_SQL_EXEC, trace=trace, template_id=template_id,
                latency_histogram=metrics.get("sql_latency_ms"),
            ) as sql_span:
                result = executor.execute(spec, params)
                sql_span.set(row_count=result.total_count, truncated=result.truncated)
            sql_ms = sql_span.duration_ms
            tool_span.set(row_count=result.total_count)
        criteria = []
        if spec.template_id == "T11" and result.rows and result.rows[0].get("rule_text"):
            criteria = [str(result.rows[0]["rule_text"])]
        with span(SPAN_COMPOSE, trace=trace, template_id=template_id) as compose_span:
            ans = compose_answer(question, result, criteria=criteria)
            compose_span.set(
                refusal=ans.refusal, refusal_reason=ans.refusal_reason,
                citation_count=len(ans.citations), truncated=ans.truncated,
            )
        resp = ans.to_dict()
        resp["template_id"] = spec.template_id
        resp["template_key"] = spec.key
        resp["needs_clarification"] = False
        resp["missing_slots"] = []
        if decision.note:
            resp["note"] = decision.note
        if ans.refusal:
            record_refusal(metrics, ans.refusal_reason or "UNKNOWN")
            audit_ask(
                "ask.refused", question=question[:80], template_id=spec.template_id, params=params,
                row_count=result.total_count, refusal_reason=ans.refusal_reason, sql_ms=round(sql_ms, 2),
            )
        else:
            audit_ask(
                "ask.answered", question=question[:80], template_id=spec.template_id, params=params,
                row_count=result.total_count, citations=len(ans.citations), truncated=ans.truncated,
                sql_ms=round(sql_ms, 2),
            )
        return resp
    except InvalidParamError as exc:
        record_error(metrics, exc.code)
        audit_ask(
            "ask.error", question=question[:80],
            template_id=decision.template_id if decision else None,
            error_code=exc.code, message=exc.message[:120],
        )
        raise
    except HermesError as exc:
        record_error(metrics, exc.code)
        audit_ask(
            "ask.error", question=question[:80],
            template_id=decision.template_id if decision else None,
            error_code=exc.code,
        )
        raise
    except Exception as exc:
        code = getattr(exc, "code", None) or "INTERNAL"
        record_error(metrics, code)
        audit_ask(
            "ask.error", question=question[:80],
            template_id=decision.template_id if decision else None,
            error_code=code,
        )
        raise
    finally:
        trace.emit()


def create_copilot_app(
    *,
    conn=None,
    registry=None,
    audit_db_path: str = ":memory:",
    settings: Settings | None = None,
    role_header: str | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    role_header = role_header or settings.role_header
    if conn is None:
        from ..demo_data import build_demo_connection

        conn = build_demo_connection()
    if registry is None:
        registry = build_all_registry()
    executor = ReadOnlyExecutor(conn, hard_max_rows=settings.sql_max_rows, timeout_s=settings.sql_timeout_s)
    audit = AuditLog(audit_db_path)

    mreg = Registry()
    metrics = copilot_metrics(mreg)

    app = FastAPI(title="hermes copilot", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.role_header = role_header
    app.state.conn = conn
    app.state.registry_tools = registry
    app.state.executor = executor
    app.state.audit = audit
    app.state.metrics = metrics
    app.state.metrics_registry = mreg
    app.add_middleware(_ObsMiddleware)

    def _guard(request: Request, perm: Permission, *, min_role: Role) -> Role:
        role = _role_or_none(request, role_header)
        if role is None:
            raise _Unauthenticated
        if not has_permission(role, perm) or ROLE_LEVEL[role] < ROLE_LEVEL[min_role]:
            raise PermissionDeniedError(f"角色 {role.value} 无权访问 {request.url.path}", role=role.value, permission=perm.value)
        return role

    class _Unauthenticated(Exception):
        pass

    @app.exception_handler(_Unauthenticated)
    async def _unauth(request: Request, exc: _Unauthenticated):
        return JSONResponse({"code": "UNAUTHENTICATED", "message": f"缺少 {role_header} 请求头（viewer/user/admin）"}, status_code=401)

    @app.exception_handler(PermissionDeniedError)
    async def _forbidden(request: Request, exc: PermissionDeniedError):
        return JSONResponse({"code": exc.code, "message": exc.message, "details": exc.details}, status_code=403)

    @app.exception_handler(HermesError)
    async def _hermes_error(request: Request, exc: HermesError):
        return JSONResponse({"code": exc.code, "message": exc.message, "details": exc.details}, status_code=exc.http_status)

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok", "service": "copilot", "version": __version__, "provider": "local_templates"}

    @app.get("/metrics")
    async def metrics_endpoint(request: Request):
        _guard(request, Permission.ADMIN, min_role=Role.ADMIN)
        return PlainTextResponse(render_metrics(mreg), media_type="text/plain; version=0.0.4; charset=utf-8")

    @app.get("/tools")
    async def tools_endpoint(request: Request):
        _guard(request, Permission.QUERY, min_role=Role.VIEWER)
        schemas = registry.export_schemas()
        return {"count": len(schemas), "tools": schemas}

    @app.post("/ask")
    async def ask_endpoint(request: Request, body: AskRequest):
        role = _guard(request, Permission.QUERY, min_role=Role.VIEWER)
        rid = getattr(request.state, "request_id", "")
        resp = _ask_core(
            body.question, registry=registry, executor=executor, metrics=metrics, audit=audit, role=role, request_id=rid
        )
        return JSONResponse(resp, status_code=200)

    def _smoke_eval(role: Role) -> dict:
        latencies: list[float] = []
        cases: list[dict] = []
        answered = refused = cited = 0
        for example in SUPPORTED_EXAMPLES:
            t0 = time.perf_counter()
            resp = _ask_core(
                example, registry=registry, executor=executor, metrics=metrics, audit=audit, role=role, request_id="eval-run"
            )
            ms = (time.perf_counter() - t0) * 1000.0
            latencies.append(ms)
            n_cit = len(resp.get("citations") or [])
            if resp.get("refusal"):
                refused += 1
            else:
                answered += 1
            if n_cit > 0:
                cited += 1
            cases.append({
                "question": example, "template_id": resp.get("template_id"),
                "refusal": bool(resp.get("refusal")), "refusal_reason": resp.get("refusal_reason"),
                "citations": n_cit, "latency_ms": round(ms, 2),
            })
        total = len(cases)
        lat_sorted = sorted(latencies)
        p95 = lat_sorted[max(0, math.ceil(0.95 * total) - 1)] if total else 0.0
        return {
            "suite": "smoke", "provider": "local_templates", "total": total, "answered": answered,
            "refused": refused, "with_citations": cited,
            "citation_rate": round(cited / total, 4) if total else 0.0,
            "p95_ms": round(p95, 2), "cases": cases,
        }

    @app.post("/eval/run")
    async def eval_run(request: Request):
        role = _guard(request, Permission.EVAL_RUN, min_role=Role.ADMIN)
        rid = getattr(request.state, "request_id", "")
        summary = _smoke_eval(role)
        audit.record(
            actor=f"role:{role.value}", role=role.value, action="eval.run", resource="copilot.eval",
            resource_id=rid, request_id=rid, suite=summary["suite"], total=summary["total"],
            with_citations=summary["with_citations"], citation_rate=summary["citation_rate"],
        )
        return JSONResponse(summary, status_code=200)

    return app


app = create_copilot_app()
