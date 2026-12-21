# recruitment-data-copilot

[![ci](https://github.com/zerodesigner233/recruitment-data-copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/zerodesigner233/recruitment-data-copilot/actions/workflows/ci.yml)

**A1 · 招聘情报 Copilot（受控结构化问答）**

受控工具调用的结构化招聘问答：T01–T12 模板、参数白名单、只读 SQL 执行器（禁多语句/注释/DDL）、引用校验（row_id + source_url）与拒答（NO_EVIDENCE / NO_CITATION / OUT_OF_SCOPE），离线评测 golden_30。

---

- 来源：由 `hermes` 单仓库按项目拆分导出（commit `924da74`，2026-12-21）；共享内核 `platform/hermes_platform`、`requirements/`（SDLC W8 需求）、`design/`（SDLC W9 设计）、`docs/adr/` 已随仓库打包。
- 许可：MIT（根 `LICENSE`）。

## 快速开始

```bash
# 本仓库单测（scripts/run_tests.py，缺省目录自动跳过；Windows 用 D:/python/python.exe，Linux/mac 用 python3）
python scripts/run_tests.py

# 本地起 API（/ask /tools /eval/run，鉴权用 X-Hermes-Role 请求头）
cd services/copilot && PYTHONPATH=../../platform:. python -m uvicorn hermes_copilot.api.main:app --port 8001

# 离线评测 golden_30 / golden_20
cd services/copilot && PYTHONPATH=../../platform:. python -m hermes_copilot.eval.runner
```

## 本仓库要点

A1 与 A2 在 hermes 中合并为同一个服务 `services/copilot`，本仓库包含完整服务以便离线跑通；A1 相关入口：`tools.py` / `tools_sql.py` / `router.py` / `executor.py` / `composer.py`、`eval/cases/golden_30.jsonl`、`contracts/`（tools.contract.json / refusal_matrix.md / eval_metrics.md）。

## 目录

| 路径 | 说明 |
|---|---|
| `platform/hermes_platform/` | 共享内核（config / errors / rbac / audit / logging / metrics / retry / idempotency） |
| `services/` 或 `audio/` `contrib/` | 本项目代码（见上） |
| `requirements/` | SDLC W8 需求分析：价值评估/优先级/画像/合规矩阵/风险登记册/MVP 边界/需求规格 |
| `design/` | SDLC W9 系统设计：基础设施/各项目子系统/OpenAPI/ER+迁移/可观测性 |
| `docs/adr/` | 架构决策 0001–0009 |
| `docs/00-整合总览.md` `docs/01-功能综合对照表.md` `docs/06-全生命周期覆盖与缺口.md` | 架构、原项目落点映射、生命周期核对 |
| `docs/qa/` `docs/case-studies/` | 质量报告、案例 |

## 与其他项目仓库的关系

hermes 为单仓库（1 共享内核 + 6 服务 + 1 Rust workspace）。为单独展示/部署拆成 8 个仓库：`recruitment-data-copilot`、`recruitment-announcement-qa`、`recruitment-data-platform`、`audio-plugin-knowledge-base`、`digital-goods-storefront`、`recruitment-insights-dashboard`、`deepgliss-audio-toolkit`、`audio-feature-analyzer`。A1/A2 共用 `services/copilot`，C1/C2 共用 `services/portal`，因此对应仓库含同一服务的完整副本；`platform/hermes_platform` 在各仓库是同一份副本，改动以主仓库为准再重新导出（`scripts/split_repos.py`）。
