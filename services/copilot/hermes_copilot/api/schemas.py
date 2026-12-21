"""Copilot API 请求/响应模型（CP-03）。"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=200, description="自然语言问题（≤200 字）")


class CitationOut(BaseModel):
    row_id: str
    source_url: str


class AskResponse(BaseModel):
    """POST /ask 的响应形状（文档用；路由直接返回 dict，字段与此一致）。"""

    question: str
    text: str
    template_id: str | None = None
    template_key: str | None = None
    refusal: bool = False
    refusal_reason: str | None = None
    needs_clarification: bool = False
    missing_slots: list[str] = Field(default_factory=list)
    citations: list[CitationOut] = Field(default_factory=list)
    evidence: list[dict] = Field(default_factory=list)
    criteria: list[str] = Field(default_factory=list)
    filters: dict = Field(default_factory=dict)
    data_as_of: str | None = None
    truncated: bool = False
    total_count: int = 0
    note: str | None = None
