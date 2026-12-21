"""只读 SQL 执行器（受控 Agent 的安全边界）。

铁律（对齐 A1/A2 计划）：
  - 只允许单条 SELECT / WITH；出现分号、注释、DML/DDL 关键字直接拒绝；
  - 参数一律命名绑定，不做字符串拼接；
  - 强制 LIMIT（spec.max_rows 与全局 hard_max_rows 取最小）；
  - 超时通过 sqlite progress handler 中断（DuckDB 侧由连接级 interrupt 实现）。
"""
from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from hermes_platform.errors import InvalidParamError, QueryTimeoutError

from .tools import ToolSpec

_FORBIDDEN_KEYWORDS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|ATTACH|DETACH|PRAGMA|VACUUM|REINDEX|TRUNCATE|GRANT|REVOKE|EXEC|EXECUTE)\b",
    re.IGNORECASE,
)
_STARTS_WITH_SELECT = re.compile(r"(?is)^\s*(SELECT|WITH)\b")


def check_select_only(sql: str) -> str:
    """校验 SQL 是单条只读查询，返回去尾空白后的 SQL。"""
    s = (sql or "").strip()
    if not _STARTS_WITH_SELECT.match(s):
        raise InvalidParamError("只允许 SELECT / WITH 只读查询")
    if ";" in s:
        raise InvalidParamError("禁止多语句（SQL 中不允许分号）")
    if "--" in s or "/*" in s or "*/" in s:
        raise InvalidParamError("禁止 SQL 注释")
    m = _FORBIDDEN_KEYWORDS.search(s)
    if m:
        raise InvalidParamError(f"禁止关键字: {m.group(1).upper()}", keyword=m.group(1).upper())
    return s


@dataclass
class QueryResult:
    template_id: str
    rows: list[dict] = field(default_factory=list)
    total_count: int = 0
    truncated: bool = False
    row_ids: list[str] = field(default_factory=list)
    source_urls: list[str] = field(default_factory=list)
    data_as_of: str | None = None
    query_meta: dict = field(default_factory=dict)

    def to_evidence(self) -> list[dict]:
        return [
            {"row_id": rid, "source_url": url}
            for rid, url in zip(self.row_ids, self.source_urls, strict=False)
        ]


class ReadOnlyExecutor:
    """sqlite3 版执行器：本地 dev/单测与演示直接用；生产切 DuckDB 只读连接。"""

    def __init__(self, conn: sqlite3.Connection, *, hard_max_rows: int = 100, timeout_s: float = 2.0):
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self.hard_max_rows = int(hard_max_rows)
        self.timeout_s = float(timeout_s)

    def _run(self, sql: str, params: dict[str, Any]) -> list[sqlite3.Row]:
        deadline = time.monotonic() + self.timeout_s
        self.conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 1000)
        try:
            return self.conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError as exc:
            if "interrupted" in str(exc).lower():
                raise QueryTimeoutError(f"查询超过 {self.timeout_s}s 被中断") from exc
            raise
        finally:
            self.conn.set_progress_handler(None, 0)

    def execute(self, spec: ToolSpec, raw_params: dict[str, Any] | None = None) -> QueryResult:
        params = spec.validate_params(raw_params or {})
        base_sql = check_select_only(spec.sql)
        limit = max(1, min(spec.max_rows, self.hard_max_rows))

        total_rows = self._run(f"SELECT COUNT(*) AS c FROM ({base_sql}) AS _hermes_sub", params)
        total_count = int(total_rows[0]["c"]) if total_rows else 0

        limited_sql = f"{base_sql}\nLIMIT {limit}"
        rows = self._run(limited_sql, params)
        dict_rows = [dict(r) for r in rows]

        row_ids = [str(r[spec.id_field]) for r in dict_rows if r.get(spec.id_field) is not None]
        source_urls = [str(r.get(spec.source_url_field) or "") for r in dict_rows]
        data_as_of = None
        if dict_rows and dict_rows[0].get(spec.data_as_of_field):
            data_as_of = str(dict_rows[0][spec.data_as_of_field])

        return QueryResult(
            template_id=spec.template_id,
            rows=dict_rows[:limit],
            total_count=total_count,
            truncated=total_count > len(dict_rows),
            row_ids=row_ids[:limit],
            source_urls=source_urls[:limit],
            data_as_of=data_as_of,
            query_meta={
                "template_id": spec.template_id,
                "template_key": spec.key,
                "filters": params,
                "limit": limit,
                "executed_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "criteria_note": spec.criteria_note,
            },
        )
