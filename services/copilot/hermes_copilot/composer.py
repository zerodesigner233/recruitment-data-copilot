"""回答组装与拒答策略：模型只做结构化表达，数字与来源全部来自 QueryResult。

规则（A1/A2 共用）：
  - 有结果但没有任何可引用 row_id + source_url → 拒答（NO_CITATION），不编答案；
  - 结果为 0 条 → 拒答模板（NO_EVIDENCE），回显查询条件与放宽建议；
  - 超出模板范围 / 越权 / 自由 SQL 请求 → 拒答（OUT_OF_SCOPE），并给支持示例；
  - 截断时必须明示“展示前 N 条，共 M 条”。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .executor import QueryResult

SUPPORTED_EXAMPLES = [
    "长沙有哪些在报的应届本科可报计算机岗位？",
    "湖南省近 7 天新增了哪些事业单位岗位？",
    "哪些岗位 3 天内截止报名？",
    "“专业不限”和“计算机类不限”口径有什么区别？",
    "株洲市财政局有哪些在招岗位？",
]

REFUSAL_REASONS = ("NO_EVIDENCE", "NO_CITATION", "OUT_OF_SCOPE", "PERMISSION_DENIED")


@dataclass
class Citation:
    row_id: str
    source_url: str


@dataclass
class Answer:
    question: str
    text: str
    template_id: str = ""
    evidence: list[dict] = field(default_factory=list)
    citations: list[Citation] = field(default_factory=list)
    criteria: list[str] = field(default_factory=list)
    refusal: bool = False
    refusal_reason: str | None = None
    filters: dict = field(default_factory=dict)
    data_as_of: str | None = None
    truncated: bool = False
    total_count: int = 0

    def to_dict(self) -> dict:
        return {
            "question": self.question,
            "text": self.text,
            "template_id": self.template_id,
            "evidence": self.evidence,
            "citations": [{"row_id": c.row_id, "source_url": c.source_url} for c in self.citations],
            "criteria": self.criteria,
            "refusal": self.refusal,
            "refusal_reason": self.refusal_reason,
            "filters": self.filters,
            "data_as_of": self.data_as_of,
            "truncated": self.truncated,
            "total_count": self.total_count,
        }


def refuse(question: str, reason: str) -> Answer:
    if reason == "NO_EVIDENCE":
        text = "未查到符合条件的记录。可以放宽地区/学历/应届等条件，或确认岗位是否仍在报名期。"
    elif reason == "NO_CITATION":
        text = "数据结果缺少可回溯的来源，按规则不作答。请检查数据是否带 source_url / row_id。"
    elif reason == "PERMISSION_DENIED":
        text = "当前角色无权执行该操作。"
    else:
        text = "该问题超出受控查询范围，我无法回答。支持的问题示例：" + "；".join(SUPPORTED_EXAMPLES)
    return Answer(question=question, text=text, refusal=True, refusal_reason=reason)


def compose_answer(
    question: str,
    result: QueryResult,
    *,
    criteria: list[str] | tuple[str, ...] = (),
    max_preview: int = 5,
) -> Answer:
    """把 QueryResult 组装成带引用/口径/截断说明的回答；无证据或无引用一律拒答。"""
    criteria_list = [str(c) for c in criteria]
    if result.total_count == 0:
        ans = refuse(question, "NO_EVIDENCE")
        ans.template_id = result.template_id
        ans.filters = result.query_meta.get("filters", {})
        return ans

    citations = [
        Citation(row_id=rid, source_url=url)
        for rid, url in zip(result.row_ids, result.source_urls, strict=False)
        if rid and url
    ]
    if not citations:
        ans = refuse(question, "NO_CITATION")
        ans.template_id = result.template_id
        ans.filters = result.query_meta.get("filters", {})
        return ans

    shown = min(len(result.rows), max_preview)
    filters = result.query_meta.get("filters", {})
    parts = [f"共 {result.total_count} 条符合条件"]
    if result.truncated:
        parts[0] += f"，仅展示前 {shown} 条"
    else:
        parts[0] += f"，展示 {shown} 条"
    text = "；".join(parts) + "。"
    if criteria_list:
        text += " 口径：" + "；".join(criteria_list) + "。"
    if filters:
        text += " 查询条件：" + ", ".join(f"{k}={v}" for k, v in sorted(filters.items())) + "。"
    if result.data_as_of:
        text += f" 数据截至 {result.data_as_of}。"

    return Answer(
        question=question,
        text=text,
        template_id=result.template_id,
        evidence=result.to_evidence()[:shown],
        citations=citations[:shown],
        criteria=criteria_list,
        refusal=False,
        filters=filters,
        data_as_of=result.data_as_of,
        truncated=result.truncated,
        total_count=result.total_count,
    )
