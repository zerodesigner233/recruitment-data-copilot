"""hermes_copilot：A1（结构化查询）+ A2（公告原文检索）合并后的受控问答内核。

合并点：同一套 ToolSpec 契约、同一只读执行器、同一套拒答/引用策略、同一个评测入口。
"""

from .composer import REFUSAL_REASONS, SUPPORTED_EXAMPLES, Answer, Citation, compose_answer, refuse
from .executor import QueryResult, ReadOnlyExecutor, check_select_only
from .tools import ParamSpec, ToolRegistry, ToolSpec

__all__ = [
    "Answer",
    "Citation",
    "ParamSpec",
    "QueryResult",
    "REFUSAL_REASONS",
    "ReadOnlyExecutor",
    "SUPPORTED_EXAMPLES",
    "ToolRegistry",
    "ToolSpec",
    "check_select_only",
    "compose_answer",
    "refuse",
]
