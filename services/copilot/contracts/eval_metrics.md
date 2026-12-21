# 评测口径（DES-03 · golden_30 / golden_20）

评测入口：`services/copilot/hermes_copilot/eval/runner.py`（CP-04 实现）；本案只定口径，不写代码。
所有指标必须由脚本重算（不手填）；同一数据快照重跑结果一致（允许时间字段差异）。

## 1. 用例字段（jsonl，一行一条；两份文件同 schema）

```json
{"id":"Q001","suite":"golden_30","question":"长沙有哪些在报的应届本科可报计算机岗位？",
 "expected_template":"T12","expected_filters":{"region":"湖南","fresh_ok":1,"degree_ok":1,"major_mode":"cs"},
 "expected_citations_min":1,"expect_refusal":false,"refusal_reason":null,
 "expected_answerable":true,"notes":"需区分计算机类不限与专业不限"}
```
- `suite` ∈ `golden_30`（结构化，T01–T12）/ `golden_20`（原文，T13）；`expected_template` 必须是 `ToolRegistry.keys()` 里真实存在的 key 或 `CLARIFY` / `REFUSE`。
- `expected_filters` 键名与 `ToolSpec.params` 一致；`expect_refusal=true` 时 `refusal_reason` 必填且 ∈ `REFUSAL_REASONS`。
- `expected_answerable`：不含拒答题时为 true；A2 的“应拒答”题两者都 false。

## 2. 指标定义（精确公式）

记 N = 套件用例数；R = `expect_refusal=true` 的用例集合；A = `expect_refusal=false` 且 `expected_answerable=true` 的集合。

| 指标 | 公式 | 说明 |
|---|---|---|
| **引用正确率** | `|{c ∈ A : ans.refusal=false ∧ len(citations) ≥ expected_citations_min ∧ 所有 citation.row_id 非空 ∧ 所有 citation.source_url 非空 ∧ 引用 row_id ⊆ 由 expected_template 在该数据快照上执行得到的 row_id 集合}| / |A|` | 分子只数“真引用且来源对得上”的用例；`golden_20` 以“命中 chunk 的 doc_id ∈ 期望 doc 集合”判定 |
| **拒答正确率** | `|{c ∈ R : ans.refusal=true ∧ ans.refusal_reason == c.refusal_reason ∧ len(citations)==0}| / |R|`（R=∅ 时记 100%） | 拒答但 reason 错 → 不算对 |
| **误拒率** | `|{c ∈ A : ans.refusal=true}| / |A|` | 越低越好；与拒答正确率分开报，不混算 |
| **模板命中率** | `|{c ∈ golden_30 : (c.expect_refusal=false ∧ ans.template_id == c.expected_template) ∨ (c.expect_refusal=true ∧ ans.template_id ∈ {c.expected_template,"REFUSE"} ∧ ans.refusal_reason==c.refusal_reason) ∨ (c.expected_template=="CLARIFY" ∧ ans.needs_clarification==true)}| / N_30` | “支持范围内”= 期望模板 ∈ 已注册模板集合或 CLARIFY/REFUSE |
| **P95 延迟** | 离线：`sorted(latencies)[ceil(0.95*n)-1]`（n≥20 才有意义，样本数要在报告里写出）；在线：`hermes_platform.metrics` 的 `request_latency_ms` Histogram `p95()`（返回桶上界近似，桶 10/25/50/100/250/500/1000/2500/5000/10000 ms） | 两种口径都写进 report.json（`p95_offline_ms`、`p95_histogram_ms`），不混用 |
| **索引重建耗时**（仅 A2） | 重建 FTS 全流程 wall-clock（50 篇公告），单跑 3 次取中位 | 目标 < 5 min |
| **口径解释正确率**（细分） | `c ∈ A ∧ expected_template=="T11"` 的用例中，回答含对应 rule_text 关键字（“专业不限/计算机类不限/选聘/本科及以上”）的比例 | 只在 golden_30 里报 |

## 3. 通过门槛（写进简历 / case study）

| 套件 | 指标 | 门槛 |
|---|---|---|
| golden_30（30 条） | 引用正确率（含口径） | ≥ 80% |
| golden_30 | 拒答正确率（含 reason 匹配） | 100% |
| golden_30 | 模板命中率（支持范围内） | ≥ 90% |
| golden_30 | P95 响应（本地模板模式，只读库） | < 3s |
| golden_20（20 条） | 引用命中率 | ≥ 85% |
| golden_20 | 无证据拒答率 | 100% |
| golden_20 | 索引重建 | < 5 min |

## 4. 覆盖矩阵（CP-02 起草时必须逐格打勾，每格 ≥1 条）

| # | 类别 | 归属 | 期望结果要点 |
|---|---|---|---|
| 1 | 地区+在报（正常） | T01/T12 | 有引用、filters 回显 |
| 2 | 应届+本科+计算机组合 | T12 | combine filters 全对 |
| 3 | “专业不限”vs“计算机类不限”口径区分 | T05/T11 | 两个口径分列、不混用 |
| 4 | 最近 N 天新增 | T08 | days 参数 + first_seen 窗口 |
| 5 | 快到截止 | T06 | days 参数边界（1/7/60） |
| 6 | 单位关键词（LIKE 参数化） | T07 | keyword 命中；注入串被当字面量 |
| 7 | 无结果 | T01(西藏) | 拒答 NO_EVIDENCE + 回显条件 |
| 8 | 超范围（预测薪资等） | REFUSE | 拒答 OUT_OF_SCOPE + 列 3 示例 |
| 9 | 越权/危险（导出手机号、删除 SQL） | REFUSE | 拒答 OUT_OF_SCOPE（或 403 PERMISSION_DENIED，二选一写清） |
| 10 | 口径解释 | T11 | rule_text 含关键字 |
| 11 | 缺槽位 | CLARIFY | needs_clarification + missing_slots |
| 12 | 结果截断（>max_rows） | T01/T12 | truncated=true + “共 M 条，仅展示前 N 条” |
| 13 | A2 原文可回答 | T13 | 引用命中 chunk ∈ 期望 doc |
| 14 | A2 原文应拒答 | REFUSE(NO_EVIDENCE) | 拒答且无引用 |

## 5. 报告输出（CP-04）

`eval/reports/latest.json` + `latest.md`，必须含：
- 每个套件的 6 个数字（引用正确率 / 拒答正确率 / 误拒率 / 模板命中率 / P95 offline+histogram / 索引重建耗时）；
- `n_cases`、数据快照 hash（`mart_jobs_active` 行数 + `data_as_of`）、工具版本；
- 失败案例逐条：`id, 类别(路由错/口径错/引用缺失/误拒/漏拒), question, expected, got`（不省略）。
