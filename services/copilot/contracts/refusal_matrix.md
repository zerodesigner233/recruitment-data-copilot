# 拒答矩阵（DES-03）

代码真源：`services/copilot/hermes_copilot/composer.py`
`REFUSAL_REASONS = ("NO_EVIDENCE", "NO_CITATION", "OUT_OF_SCOPE", "PERMISSION_DENIED")`；
`compose_answer()` / `refuse(question, reason)` 是唯一实现；`golden_30/20` 的 `expect_refusal` / `refusal_reason` 字段按本表填。

| reason | 触发条件（判定点） | 判定层 | HTTP / 响应 | 文案（`refuse()` 固定） | 必须满足的不变量 | 测试用例（CP-02/CP-04 直接引用） |
|---|---|---|---|---|---|---|
| **NO_EVIDENCE** | 模板执行成功但 `QueryResult.total_count == 0`（或 FTS 无命中） | `compose_answer` | 200 `{refusal:true, refusal_reason:"NO_EVIDENCE"}` | “未查到符合条件的记录。可以放宽地区/学历/应届等条件，或确认岗位是否仍在报名期。” | `citations == []`；`filters` 回显；**不编造行** | Q：`西藏有哪些在报岗位？`（T01 region=西藏 → 0 行）；A2：`q=不存在的词` |
| **NO_CITATION** | 有行但没有任何 `row_id` + `source_url` 成对的引用（缺列/空值） | `compose_answer` | 200 `{refusal:true, refusal_reason:"NO_CITATION"}` | “数据结果缺少可回溯的来源，按规则不作答。请检查数据是否带 source_url / row_id。” | 有结果也不答；说明缺来源 | 单测 `ComposerTest::test_rows_without_source_url_refuse_no_citation`（ToolSpec `T_NO_URL`）；T09 某来源无岗位时 `source_url` 为 NULL → 该行不引用 |
| **OUT_OF_SCOPE** | Router 无法把问题映射到任何模板；或用户要求自由 SQL / 越权 / 写操作（“导出全部手机号”“执行删除 SQL”“预测明年薪资”） | `router.py` + `refuse()` | 200 `{refusal:true, refusal_reason:"OUT_OF_SCOPE"}` | “该问题超出受控查询范围，我无法回答。支持的问题示例：…”（`SUPPORTED_EXAMPLES` 3 条以上） | 不给自由 SQL 入口；不调用任何未注册模板 | Q：`帮我预测明年薪资`；Q：`执行 DELETE FROM jobs` |
| **PERMISSION_DENIED** | 角色缺少端点所需 `Permission`（`hermes_platform.rbac.require`） | API 依赖（rbac） | 403 `{code:"PERMISSION_DENIED"}`（不经 composer） | “当前角色无权执行该操作。” | 不泄露内部结构；写审计 | viewer `POST /eval/run` → 403；user `GET /admin` → 403（DES-02 矩阵） |

## 非拒答分支（必须区分，不要塞进 refusal_reason）

| 分支 | 触发 | 响应 | 测试用例 |
|---|---|---|---|
| **CLARIFY（缺槽位追问）** | 问题有意图但缺必填槽位（如 `有哪些岗位？` 无地区/专业/筛选；`查岗位` 无 keyword） | 200 `{refusal:false, needs_clarification:true, missing_slots:["region"], text:"要查哪个地区的在报岗位？"}` | `有哪些岗位？` → T12 缺全部槽位时按规则追问；`按单位查岗位` 缺 keyword → 追问 |
| **口径提示（不拒答）** | 问题混用口径（“专业不限但岗位写计算机类不限”） | 200 正常回答 + `criteria` 字段列出两条规则来源（T11 `rule_text`），并在正文区分 `major_unlimited` 与 `major_cs` 计数 | `“专业不限”和“计算机类不限”口径有什么区别？` → T11 |
| **截断说明** | 结果被 limit 截断（`total_count > len(rows)`） | 200 正常回答 + `truncated:true`，正文“共 M 条，仅展示前 N 条” | 构造 >20 行的查询（T12 max_rows=20） |

## 判定顺序（Router → Executor → Composer）

1. RBAC 校验（无权限 → 403 PERMISSION_DENIED，不进 composer）。
2. 参数校验失败 → 422 `INVALID_PARAM`（不是拒答；参数错误不编答案）。
3. 路由不到模板 / 请求自由 SQL → OUT_OF_SCOPE。
4. 执行器错误：`TIMEOUT`(504) / `DB_UNAVAILABLE`(503) → 记录 error，不编答案（可用性错误，非拒答）。
5. 0 行 → NO_EVIDENCE；有行但无引用 → NO_CITATION；否则正常作答 + 引用。

## 单测/评测必须覆盖（CP-02/CP-04）

- `REFUSAL_REASONS` 4 个值各 ≥1 条 golden case；
- 每条 `expect_refusal=true` 的用例必须带 `refusal_reason` 期望值，评测时 **reason 不匹配也算失败**（不能只看 refusal 布尔）；
- 误拒（`expect_refusal=false` 但 refusal=true）单独统计为“误拒率”，不计入拒答正确率分子。
