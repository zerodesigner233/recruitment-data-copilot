# services/copilot —— A1 结构化问答 + A2 公告原文 RAG-lite（合并为一个服务）

**状态：内核 + CP-01 模板 + CP-03 Router/API + CP-02 评测集（golden_30/20）+ CP-04 离线 runner/报告 已完成**

合并依据：A1 与 A2 的差别只是“检索后端”（结构化 SQL vs FTS 原文），
路由、工具契约、只读执行器、拒答策略、引用格式、审计、评测、trace 全部相同 → 一个服务、一套 `/ask`。

已实现：
- `tools.py`：`ParamSpec` / `ToolSpec` / `ToolRegistry`，参数白名单（`additionalProperties: false`）、Enum、长度/范围校验；
- `executor.py`：`check_select_only`（禁多语句/注释/DML/DDL）+ 命名绑定 + 强制 LIMIT + sqlite 超时中断 + `QueryResult`；
- `composer.py`：`compose_answer`（引用必须 row_id + source_url，否则拒答 NO_CITATION；0 条 → NO_EVIDENCE；截断明示）、`refuse`；
- **`tools_sql.py`（CP-01）**：T01–T12 十二个模板，SQL 对齐 DES-03 契约（`contracts/tools.contract.json`），sqlite 方言
  （`date('now', printf('-%d days', :days))`），每条都输出 `row_id / source_url / data_as_of`；
  `validate_params_strict()` 补“必填文本不能为空串”（T07 keyword）；`init_schema()` 建 sqlite dev 表 + 口径词条（T11 `criteria_glossary`）；
- **`tools_fts.py`（CP-01）**：T13 公告原文检索（FTS5 unicode61 + CJK 按字拆 `space_cjk/fts_query`，查询走 SQL 函数 `fts_query(:q)`，
  `register_fts_functions(conn)` 后直接绑定用户原始 q；`chunk_text` 500 字/硬上限 600/重叠 60/尾段 <50 并入；`rebuild_index` 幂等重建）；
- **`router.py`（CP-03）**：15 条规则表的纯函数路由（口径解释→T11、公告原文→T13、按单位→T07、截止→T06、新增→T08、质量→T09、
  明细→T10、组合筛选→T12、仅专业→T02、应届→T03、学历→T04、仅地区→T01、计算机→T05、无槽位→CLARIFY、其余→OUT_OF_SCOPE），
  槽位提取（省/市表、天数、16 位 hex、引号/停用词核心词、组织名）
- **`api/main.py`（CP-03）**：`create_copilot_app()`（FastAPI）；请求头 `X-Hermes-Role` 鉴权（缺省 401 / 权限不足 403）；
  `/ask`（viewer 起）→ route → validate_params_strict → executor → compose_answer，带 citations/拒答/澄清；
  `/tools`（viewer）导出 13 个工具契约；`/eval/run`（仅 admin，eval:run）跑 5 个示例的 smoke 评测并返回 citation_rate/p95；
  `/healthz`、`/metrics`（admin；requests/refusals/tool_errors/sql_latency/request_latency）；
  中间件对**每个请求**写 `api.request` 审计，每次 /ask 另写 `ask.answered/ask.refused/ask.clarified/ask.error`
- **`demo_data.py`**：dev 内存 sqlite 演示库（r01–r08 + 口径词条 + 2 篇 FTS 公告；first_seen 相对当天，T08 恒有命中）
- 导出：`docs/copilot-tools.json`（`build_all_registry().export_schemas()`，13 个工具）。

测试：`tests/test_tools_sql.py`（每模板 正例 / 空结果→NO_EVIDENCE / 非法参数，T09 缺来源→NO_CITATION，SQL 卫生检查）、
`tests/test_tools_fts.py`（分段、按字匹配、地区过滤、空/注入查询安全、非法参数）。

## 截图

- `docs/evidence/e2e/`：Playwright 浏览器 E2E 截图证据（D2 为 audio_analyzer）
- 对应 case study：`docs/case-studies/a1.md`

## 已知限制

- `/eval/run` 仅 5 示例 smoke，正式 golden 评测用离线 runner（`hermes_copilot.eval.runner`）。
- default provider = 本地模板，无外网 LLM 也能跑；OpenAI 兼容接口仅可选。
- dev 快照：8 条在报 + 2 篇公告；生产数据量下 P95 待 TST-03 基准。
- CP-05 可观测（四段 span + /metrics 五类）已完成（`observability.py`）；CP-06 独立安全审查未做。

## 离线评测（CP-02 用例集 + CP-04 runner）

```
hermes_copilot/eval/
  cases/golden_30.jsonl   30 条结构化（可答 22 · 应拒答 5 · 澄清 2 · 期望 422 1；覆盖矩阵见 cases/README.md）
  cases/golden_20.jsonl   20 条公告原文（可答 12 · 应拒答 8，全部 T13）
  runner.py               离线跑用例 → 指标（引用正确率/拒答正确率/误拒率/模板命中率/P95 离线+桶上界）+ 门槛判定
  report.py               report.json + report.md（失败案例按 路由错/口径错/引用缺失/误拒/漏拒/拒答原因错 分类）
  reports/latest.{json,md} 最新报告（随仓库更新）
```

```bash
# 等价 make eval（Windows 无 make）：
cd services/copilot && PYTHONPATH="../../platform;." D:/python/python.exe -m hermes_copilot.eval.runner
# 最近一次结果（dev 快照：8 条在报 + 2 篇公告）：golden_30 引用 100% / 拒答 100% / 模板 100% / P95≈1ms；golden_20 引用 100% / 拒答 100%；all_passed=True
```

`/eval/run`（API）仍是 5 示例 smoke；正式 golden 评测用上面的 runner。待建：CP-06（独立安全审查）/ TST-03（性能基准）；LLM provider 对比为可选（CP-05 只做可观测接入）。
默认 provider 为本地模板（不依赖外网 LLM）；OpenAI 兼容接口只作为可选 provider。

快速验证：
```bash
PYTHONPATH=platform:services/copilot D:/python/python.exe -c "from hermes_copilot.tools_sql import build_all_registry as b; print(len(b().keys()))"   # 13
```
