"""CP-04 报告生成（report.py）：把评测结果组装成 report.json + report.md（指标、门槛、失败案例逐条、数据快照）。"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

METRIC_LABELS = {
    "citation_accuracy": "引用正确率",
    "refusal_accuracy": "拒答正确率",
    "false_refusal_rate": "误拒率",
    "template_hit_rate": "模板命中率",
    "p95_offline_ms": "P95 延迟（离线分位）",
    "p95_histogram_ms": "P95 延迟（Histogram 桶上界）",
}


def build_report(
    suite_metrics: dict[str, dict],
    results: list[dict],
    snapshot: dict,
    *,
    thresholds: dict | None = None,
    generated_at: str | None = None,
) -> dict:
    thresholds = thresholds or {}
    failures = []
    for r in results:
        for f in r.get("failures", []):
            failures.append({
                "id": r["id"], "suite": r["suite"], "category": f["category"], "detail": f["detail"],
                "question": r["question"], "expected_template": r["expected_template"],
                "expected_filters": r.get("expected_filters", {}),
                "got": {
                    "kind": r["outcome"]["kind"], "template_id": r["outcome"].get("template_id"),
                    "filters": r["outcome"].get("filters", {}),
                    "refusal": r["outcome"].get("refusal"), "refusal_reason": r["outcome"].get("refusal_reason"),
                    "citations": len(r["outcome"].get("citations") or []), "error": r["outcome"].get("error"),
                },
            })
    all_passed = all(s.get("passed", False) for s in suite_metrics.values())
    return {
        "generated_at": generated_at or datetime.now(UTC).isoformat(timespec="seconds"),
        "snapshot": snapshot,
        "thresholds": thresholds,
        "suites": suite_metrics,
        "total_cases": len(results),
        "total_failures": len(failures),
        "all_passed": all_passed,
        "failures": failures,
        "cases": [
            {
                "id": r["id"], "suite": r["suite"], "question": r["question"],
                "expected_template": r["expected_template"], "expected_filters": r.get("expected_filters", {}),
                "expect_refusal": r.get("expect_refusal", False), "refusal_reason": r.get("refusal_reason"),
                "actual": {
                    "kind": r["outcome"]["kind"], "template_id": r["outcome"].get("template_id"),
                    "filters": r["outcome"].get("filters", {}), "refusal": r["outcome"].get("refusal"),
                    "refusal_reason": r["outcome"].get("refusal_reason"),
                    "citations": len(r["outcome"].get("citations") or []), "error": r["outcome"].get("error"),
                },
                "latency_ms": round(r["latency_ms"], 3),
                "failures": r.get("failures", []),
            }
            for r in results
        ],
    }


def render_markdown(report: dict) -> str:
    snap = report.get("snapshot", {})
    lines = [
        "# Copilot 离线评测报告（golden_30 / golden_20）",
        "",
        f"- 生成时间：{report.get('generated_at')}",
        f"- 数据快照：在报岗位 {snap.get('mart_rows')} 行 · 公告分段 {snap.get('announcement_chunks')} 个 · 口径词条 {snap.get('glossary_rows')} 条 · data_as_of={snap.get('data_as_of')}",
        f"- 用例总数：{report.get('total_cases')} · 失败项：{report.get('total_failures')} · 全部门槛通过：**{'是' if report.get('all_passed') else '否'}**",
        "",
        "## 指标与门槛",
        "",
        "| 套件 | 用例 | 引用正确率 | 拒答正确率 | 误拒率 | 模板命中率 | P95 离线(ms) | P95 桶上界(ms) | 门槛 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    th = report.get("thresholds", {})
    for suite, m in report.get("suites", {}).items():
        checks = m.get("checks", {})
        ok = all(checks.values()) if checks else m.get("passed", False)
        lines.append(
            f"| {suite} | {m.get('n_cases')} | {m.get('citation_accuracy', 0):.1%}（门槛 ≥{th.get(suite, {}).get('citation_accuracy_min', 0):.0%}） "
            f"| {m.get('refusal_accuracy', 0):.1%}（门槛 ≥{th.get(suite, {}).get('refusal_accuracy_min', 0):.0%}） "
            f"| {m.get('false_refusal_rate', 0):.1%} | {m.get('template_hit_rate', 0):.1%}（门槛 ≥{th.get(suite, {}).get('template_hit_min', 0):.0%}） "
            f"| {m.get('p95_offline_ms', 0):.2f} | {m.get('p95_histogram_ms', 0):.1f} "
            f"| {'✅ 通过' if ok else '❌ 未过'} |"
        )
    lines += ["", "明细：", ""]
    for suite, m in report.get("suites", {}).items():
        lines.append(
            f"- {suite}：可答 {m.get('n_answerable')} 条 · 应拒答 {m.get('n_refusal')} 条 · 澄清 {m.get('n_clarify')} 条 · "
            f"模板命中 {m.get('template_hits')}/{m.get('n_cases')}"
        )
    lines += ["", "## 失败案例（逐条）", ""]
    fails = report.get("failures", [])
    if not fails:
        lines.append("无失败案例。")
    else:
        lines.append("| 用例 | 套件 | 分类 | 期望 | 实际 | 说明 |")
        lines.append("|---|---|---|---|---|---|")
        for f in fails:
            got = f.get("got", {})
            exp = f"{f.get('expected_template')} {f.get('expected_filters') or ''}"
            act = f"{got.get('kind')}/{got.get('template_id')} filters={got.get('filters')} refusal={got.get('refusal')}({got.get('refusal_reason')}) citations={got.get('citations')}"
            q = str(f.get("question", "")).replace("|", "\\|")
            lines.append(f"| {f.get('id')} | {f.get('suite')} | {f.get('category')} | {exp} | {act} | {q} — {f.get('detail')} |")
    lines += [
        "",
        "## 口径说明",
        "",
        "- 引用正确率（answerable 用例）：未被误拒 且 引用数 ≥ expected_citations_min 且 每条引用有 row_id+source_url 且 row_id ⊆ 期望模板在该快照上的结果集。",
        "- 拒答正确率（expect_refusal 用例）：拒答为真 且 refusal_reason 与期望一致 且 无引用；漏拒/原因错/拒答仍引用 均判错。",
        "- 模板命中率（全部用例）：CLARIFY 期望 needs_clarification；expect_error 期望对应错误码；REFUSE 期望 OUT_OF_SCOPE；其余比对 template_id。",
        "- P95 两种口径都给出：离线分位取 ceil(0.95·n) 个样本；桶上界用 hermes_platform.metrics.Histogram（桶 10..10000ms）。",
        "- 同一数据快照重跑：指标/失败集合应一致（延迟数值允许轻微抖动）。",
        "",
    ]
    return "\n".join(lines)


def write_reports(report: dict, out_dir: str | Path) -> tuple[Path, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    jp = out / "latest.json"
    mp = out / "latest.md"
    jp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    mp.write_text(render_markdown(report), encoding="utf-8")
    return jp, mp
