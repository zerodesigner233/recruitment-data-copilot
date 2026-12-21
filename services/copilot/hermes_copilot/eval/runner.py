"""CP-04 离线评测 runner：读 golden_30 / golden_20 → router → validate → executor → compose → 指标 + 报告。

用法（Windows 无 make；等价 `make eval`）：
  cd services/copilot && PYTHONPATH="../../platform;." D:/python/python.exe -m hermes_copilot.eval.runner
  （可用 --cases-dir / --out-dir / --no-write 覆盖；默认写 eval/reports/latest.{json,md}）
退出码：0 = 全部门槛通过；1 = 有门槛未过或有失败用例（--no-fail-exit 时仍返回 0，仅用于调试）。

指标定义见 services/copilot/contracts/eval_metrics.md：
  引用正确率 / 拒答正确率（含 reason）/ 误拒率 / 模板命中率 / P95（离线分位 + Histogram 桶上界）。
"""
from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path

from hermes_platform.errors import HermesError
from hermes_platform.metrics import Histogram

from ..composer import compose_answer, refuse
from ..demo_data import build_demo_connection
from ..executor import ReadOnlyExecutor
from ..router import route
from ..tools_sql import build_all_registry, validate_params_strict
from .report import build_report, write_reports

EVAL_DIR = Path(__file__).resolve().parent
DEFAULT_CASES_DIR = EVAL_DIR / "cases"
DEFAULT_REPORTS_DIR = EVAL_DIR / "reports"
REQUIRED_CASE_FIELDS = ("id", "question", "expected_template", "expected_filters", "expected_citations_min", "expect_refusal", "notes")

THRESHOLDS: dict[str, dict[str, float]] = {
    "golden_30": {"citation_accuracy_min": 0.80, "refusal_accuracy_min": 1.0, "template_hit_min": 0.90, "p95_ms_max": 3000.0},
    "golden_20": {"citation_accuracy_min": 0.85, "refusal_accuracy_min": 1.0, "p95_ms_max": 3000.0},
}
LATENCY_BUCKETS_MS = (10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000)


# ---------------- 用例读取 ----------------
def load_cases(cases_dir: str | Path | None = None) -> list[dict]:
    cdir = Path(cases_dir) if cases_dir else DEFAULT_CASES_DIR
    cases: list[dict] = []
    for name, suite in (("golden_30.jsonl", "golden_30"), ("golden_20.jsonl", "golden_20")):
        path = cdir / name
        if not path.exists():
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            missing = [f for f in REQUIRED_CASE_FIELDS if f not in rec]
            if missing:
                raise ValueError(f"{name}:{lineno} 缺字段 {missing}")
            rec.setdefault("suite", suite)
            rec.setdefault("refusal_reason", None)
            rec.setdefault("expected_answerable", not rec.get("expect_refusal", False) and rec.get("expected_template") != "CLARIFY")
            cases.append(rec)
    return cases


# ---------------- 单条用例执行 ----------------
def run_pipeline(question: str, registry, executor) -> dict:
    """与 API /ask 同一条管线（不含审计/metrics 副作用），返回 outcome。"""
    decision = route(question)
    if decision.needs_clarification:
        return {
            "kind": "CLARIFY", "template_id": None, "filters": {}, "citations": [], "refusal": False,
            "refusal_reason": None, "text": decision.clarify_text, "missing_slots": list(decision.missing_slots),
            "truncated": False, "total_count": 0, "error": None,
        }
    if decision.template_id is None:
        ans = refuse(question, "OUT_OF_SCOPE")
        return {
            "kind": "REFUSE", "template_id": None, "filters": {}, "citations": [], "refusal": True,
            "refusal_reason": "OUT_OF_SCOPE", "text": ans.text, "missing_slots": [], "truncated": False,
            "total_count": 0, "error": None,
        }
    spec = registry.get(decision.template_id)
    try:
        params = validate_params_strict(spec, decision.params)
        result = executor.execute(spec, params)
    except HermesError as exc:
        return {
            "kind": "ERROR", "template_id": spec.template_id, "filters": {}, "citations": [], "refusal": False,
            "refusal_reason": None, "text": "", "missing_slots": [], "truncated": False, "total_count": 0,
            "error": getattr(exc, "code", "ERROR"),
        }
    criteria = []
    if spec.template_id == "T11" and result.rows and result.rows[0].get("rule_text"):
        criteria = [str(result.rows[0]["rule_text"])]
    ans = compose_answer(question, result, criteria=criteria)
    return {
        "kind": "ANSWER" if not ans.refusal else "REFUSAL", "template_id": spec.template_id, "filters": params,
        "citations": [{"row_id": c.row_id, "source_url": c.source_url} for c in ans.citations],
        "refusal": ans.refusal, "refusal_reason": ans.refusal_reason, "text": ans.text, "missing_slots": [],
        "truncated": ans.truncated, "total_count": ans.total_count, "error": None,
    }


def expected_row_ids(case: dict, registry, executor) -> set[str] | None:
    """用 expected_template + expected_filters 在快照上执行，得到“合法引用集合”。"""
    exp_t = case.get("expected_template")
    if exp_t in ("CLARIFY", "REFUSE") or case.get("expect_error"):
        return None
    try:
        spec = registry.get(exp_t)
        result = executor.execute(spec, validate_params_strict(spec, dict(case.get("expected_filters") or {})))
        return set(result.row_ids)
    except HermesError:
        return None


def evaluate_case(case: dict, registry, executor) -> dict:
    t0 = time.perf_counter()
    outcome = run_pipeline(case["question"], registry, executor)
    latency_ms = (time.perf_counter() - t0) * 1000.0
    exp_t = case["expected_template"]
    exp_filters = case.get("expected_filters") or {}
    expect_refusal = bool(case.get("expect_refusal"))
    exp_reason = case.get("refusal_reason")
    expect_clarify = exp_t == "CLARIFY"
    expect_error = case.get("expect_error")
    failures: list[dict] = []

    if expect_error:
        if outcome["kind"] != "ERROR" or outcome.get("error") != expect_error:
            failures.append({"category": "路由错", "detail": f"期望错误 {expect_error}，实际 {outcome['kind']}/{outcome.get('error')}"})
    elif expect_clarify:
        if outcome["kind"] != "CLARIFY":
            failures.append({"category": "路由错", "detail": f"期望 CLARIFY，实际 {outcome['kind']}:{outcome.get('template_id')}"})
        elif case.get("expected_missing_slots") and list(outcome.get("missing_slots", [])) != list(case["expected_missing_slots"]):
            failures.append({"category": "口径错", "detail": f"missing_slots 期望 {case['expected_missing_slots']}，实际 {outcome.get('missing_slots')}"})
    elif expect_refusal:
        if not outcome.get("refusal"):
            failures.append({"category": "漏拒", "detail": f"期望拒答({exp_reason})，实际 {outcome['kind']} template={outcome.get('template_id')}"})
        else:
            if outcome.get("refusal_reason") != exp_reason:
                failures.append({"category": "拒答原因错", "detail": f"期望 {exp_reason}，实际 {outcome.get('refusal_reason')}"})
            if outcome.get("citations"):
                failures.append({"category": "拒答仍引用", "detail": f"拒答却返回 {len(outcome['citations'])} 条引用"})
            if exp_t != "REFUSE" and outcome.get("template_id") != exp_t:
                failures.append({"category": "路由错", "detail": f"期望模板 {exp_t}，实际 {outcome.get('template_id')}"})
    else:
        if outcome.get("refusal"):
            failures.append({"category": "误拒", "detail": f"期望可答，实际拒答 {outcome.get('refusal_reason')}"})
        if outcome.get("template_id") != exp_t:
            failures.append({"category": "路由错", "detail": f"期望模板 {exp_t}，实际 {outcome.get('template_id')}"})
        if outcome.get("filters") != exp_filters:
            failures.append({"category": "口径错", "detail": f"filters 期望 {exp_filters}，实际 {outcome.get('filters')}"})
        cites = outcome.get("citations") or []
        min_c = int(case.get("expected_citations_min") or 0)
        if len(cites) < min_c:
            failures.append({"category": "引用缺失", "detail": f"引用 {len(cites)} < 期望 {min_c}"})
        elif any(not c.get("row_id") or not c.get("source_url") for c in cites):
            failures.append({"category": "引用缺失", "detail": "引用缺 row_id/source_url"})
        else:
            allowed = expected_row_ids(case, registry, executor)
            if allowed is not None:
                bad = sorted({c["row_id"] for c in cites} - allowed)
                if bad:
                    failures.append({"category": "引用缺失", "detail": f"引用了期望模板结果之外的 row_id: {bad}"})

    return {
        "id": case["id"], "suite": case["suite"], "question": case["question"],
        "expected_template": exp_t, "expected_filters": exp_filters,
        "expect_refusal": expect_refusal, "refusal_reason": exp_reason,
        "expect_clarify": expect_clarify, "expect_error": expect_error,
        "expect_answerable": bool(case.get("expected_answerable", not expect_refusal and not expect_clarify and not expect_error)),
        "outcome": outcome, "latency_ms": latency_ms, "failures": failures,
    }


# ---------------- 指标 ----------------
def _template_hit(r: dict) -> bool:
    out = r["outcome"]
    if r.get("expect_error"):
        return out["kind"] == "ERROR" and out.get("error") == r["expect_error"]
    if r["expect_clarify"]:
        return out["kind"] == "CLARIFY"
    if r["expect_refusal"]:
        if not out.get("refusal") or out.get("refusal_reason") != r.get("refusal_reason"):
            return False
        if r["expected_template"] == "REFUSE":
            return True
        return out.get("template_id") == r["expected_template"]
    return out.get("template_id") == r["expected_template"]


def compute_suite_metrics(results: list[dict], suite: str, thresholds: dict | None = None) -> dict:
    thresholds = thresholds or THRESHOLDS
    n = len(results)
    answerable = [r for r in results if r["expect_answerable"] and not r["expect_refusal"] and not r["expect_clarify"]]
    refusal_cases = [r for r in results if r["expect_refusal"]]
    clarify_cases = [r for r in results if r["expect_clarify"]]
    error_cases = [r for r in results if r.get("expect_error")]

    def has_cat(r: dict, cat: str) -> bool:
        return any(f["category"] == cat for f in r["failures"])

    citation_ok = [
        r for r in answerable
        if not has_cat(r, "引用缺失") and not r["outcome"].get("refusal") and r["outcome"].get("template_id") == r["expected_template"]
    ]
    refusal_ok = [
        r for r in refusal_cases
        if not any(has_cat(r, c) for c in ("漏拒", "拒答原因错", "拒答仍引用"))
    ]
    false_refused = [r for r in answerable if has_cat(r, "误拒")]
    hits = sum(1 for r in results if _template_hit(r))

    lats = sorted(r["latency_ms"] for r in results)
    p95_offline = lats[max(0, math.ceil(0.95 * n) - 1)] if n else 0.0
    hist = Histogram("hermes_eval_case_latency_ms", "单用例延迟(ms)", buckets=LATENCY_BUCKETS_MS)
    for r in results:
        hist.observe(r["latency_ms"])
    p95_hist = hist.p95()

    m = {
        "suite": suite, "n_cases": n, "n_answerable": len(answerable), "n_refusal": len(refusal_cases),
        "n_clarify": len(clarify_cases), "n_error_cases": len(error_cases),
        "citation_accuracy": round(len(citation_ok) / len(answerable), 4) if answerable else 1.0,
        "refusal_accuracy": round(len(refusal_ok) / len(refusal_cases), 4) if refusal_cases else 1.0,
        "false_refusal_rate": round(len(false_refused) / len(answerable), 4) if answerable else 0.0,
        "template_hit_rate": round(hits / n, 4) if n else 0.0,
        "template_hits": hits,
        "p95_offline_ms": round(p95_offline, 3),
        "p95_histogram_ms": float(p95_hist),
        "n_citation_ok": len(citation_ok), "n_refusal_ok": len(refusal_ok), "n_false_refused": len(false_refused),
    }
    th = thresholds.get(suite, {})
    checks: dict[str, bool] = {}
    if "citation_accuracy_min" in th:
        checks["citation_accuracy"] = m["citation_accuracy"] >= th["citation_accuracy_min"]
    if "refusal_accuracy_min" in th:
        checks["refusal_accuracy"] = m["refusal_accuracy"] >= th["refusal_accuracy_min"]
    if "template_hit_min" in th:
        checks["template_hit_rate"] = m["template_hit_rate"] >= th["template_hit_min"]
    if "p95_ms_max" in th:
        checks["p95_ms"] = m["p95_offline_ms"] < th["p95_ms_max"]
    checks["no_failure_cases"] = all(not r["failures"] for r in results)
    m["checks"] = checks
    m["passed"] = all(checks.values())
    return m


def snapshot_info(conn) -> dict:
    def _count(table: str) -> int | None:
        try:
            return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        except Exception:  # noqa: BLE001 —— 表可能不存在（合成测试库）
            return None

    as_of = None
    try:
        row = conn.execute("SELECT MAX(data_as_of) FROM mart_jobs_active").fetchone()
        as_of = str(row[0]) if row and row[0] else None
    except Exception:  # noqa: BLE001
        pass
    return {
        "mart_rows": _count("mart_jobs_active"),
        "announcement_chunks": _count("announcement_chunks"),
        "glossary_rows": _count("criteria_glossary"),
        "data_as_of": as_of,
    }


def run_eval(
    cases_dir: str | Path | None = None,
    out_dir: str | Path | None = None,
    *,
    conn=None,
    registry=None,
    generated_at: str | None = None,
    write: bool = True,
) -> dict:
    registry = registry or build_all_registry()
    conn = conn if conn is not None else build_demo_connection()
    executor = ReadOnlyExecutor(conn)
    cases = load_cases(cases_dir)
    results = [evaluate_case(c, registry, executor) for c in cases]
    suites = sorted({r["suite"] for r in results})
    suite_metrics = {s: compute_suite_metrics([r for r in results if r["suite"] == s], s, THRESHOLDS) for s in suites}
    report = build_report(suite_metrics, results, snapshot_info(conn), thresholds=THRESHOLDS, generated_at=generated_at)
    if write and out_dir is not None:
        write_reports(report, out_dir)
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Copilot 离线评测（golden_30 / golden_20）")
    ap.add_argument("--cases-dir", default=str(DEFAULT_CASES_DIR))
    ap.add_argument("--out-dir", default=str(DEFAULT_REPORTS_DIR))
    ap.add_argument("--no-write", action="store_true", help="只打印不写报告")
    ap.add_argument("--no-fail-exit", action="store_true", help="即使未过门槛也返回 0")
    args = ap.parse_args(argv)
    report = run_eval(args.cases_dir, None if args.no_write else args.out_dir, write=not args.no_write)
    print(f"snapshot: {json.dumps(report['snapshot'], ensure_ascii=False)}")
    for suite, m in report["suites"].items():
        print(
            f"[{suite}] n={m['n_cases']} 引用正确率={m['citation_accuracy']:.1%} 拒答正确率={m['refusal_accuracy']:.1%} "
            f"误拒率={m['false_refusal_rate']:.1%} 模板命中率={m['template_hit_rate']:.1%} "
            f"P95={m['p95_offline_ms']:.2f}ms（桶上界 {m['p95_histogram_ms']:.0f}） checks={m['checks']} passed={m['passed']}"
        )
    print(f"failures={report['total_failures']} all_passed={report['all_passed']}")
    for f in report["failures"][:20]:
        print(f"  FAIL {f['id']} [{f['suite']}] {f['category']}: {f['detail']} | {f['question']}")
    if not args.no_write:
        print(f"report written: {Path(args.out_dir) / 'latest.json'} / latest.md")
    if report["all_passed"] or args.no_fail_exit:
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
