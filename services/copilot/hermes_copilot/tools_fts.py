"""T13 / A2：公告原文 FTS5 检索模板（CP-01）。

- 表：announcement_chunks（分段元数据）+ announcement_fts（FTS5，unicode61）；
- 中文：索引与查询都把 CJK 字符拆成单字（unicode61 下等效按字匹配）；查询词经 SQL 函数 `fts_query(:q)`
  规范化（NFKC + 去空白 + 截 80 字 + 转义双引号 + 包成 phrase），因此执行器/API 直接绑定用户原始 q 即可；
- 连接必须先 `register_fts_functions(conn)`（sqlite3 create_function），否则 MATCH 会报 no such function；
- 分段规则（ADR-0007 §3）：目标 300–500 中文字符、硬上限 600、相邻重叠 60、<50 的小段并回上一段、保留 chunk_no。
"""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections.abc import Iterable

from .tools import ParamSpec, ToolRegistry, ToolSpec

FTS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS announcement_chunks (
    chunk_id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL,
    title TEXT,
    url TEXT NOT NULL,
    region TEXT,
    publish_date TEXT,
    chunk_no INTEGER NOT NULL,
    content TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS announcement_fts USING fts5(content, chunk_id UNINDEXED, tokenize='unicode61');
"""

TARGET_CHARS = 500
HARD_MAX_CHARS = 600
OVERLAP_CHARS = 60
MIN_CHARS = 50
MAX_QUERY_CHARS = 80

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def space_cjk(text: str) -> str:
    """每个 CJK 字符两侧加空格（unicode61 下把连续中文拆成单字 token）。"""
    out: list[str] = []
    for ch in text:
        if _CJK_RE.match(ch):
            out.append(f" {ch} ")
        else:
            out.append(ch)
    return re.sub(r"[ \t]+", " ", "".join(out)).strip()


def fts_query(raw: str | None) -> str:
    """用户原始检索词 → FTS5 phrase 查询串（NFKC、去空白、截 80 字、转义引号）。空串返回 '""'（不命中任何行）。"""
    q = unicodedata.normalize("NFKC", raw or "").strip()
    q = re.sub(r"\s+", "", q)[:MAX_QUERY_CHARS]
    if not q:
        return '""'
    q = q.replace('"', '""')
    return f'"{space_cjk(q)}"'


def register_fts_functions(conn: sqlite3.Connection) -> None:
    conn.create_function("fts_query", 1, fts_query)


def chunk_text(
    text: str,
    *,
    target: int = TARGET_CHARS,
    hard_max: int = HARD_MAX_CHARS,
    overlap: int = OVERLAP_CHARS,
    min_len: int = MIN_CHARS,
) -> list[str]:
    """按段落打包成 300–500 字（≤600）的 chunk，相邻重叠 60 字，<50 字尾段并回上一段。"""
    cleaned = unicodedata.normalize("NFKC", text or "")
    paras = [p.strip() for p in re.split(r"\n\s*\n|\n", cleaned) if p.strip()]
    units: list[str] = []
    for p in paras:
        if len(p) <= target:
            units.append(p)
        else:
            step = max(1, target - overlap)
            units.extend(p[i : i + target] for i in range(0, len(p), step))
    if not units:
        return []
    chunks: list[str] = []
    cur = ""
    for u in units:
        if cur and len(cur) + 1 + len(u) > target:
            chunks.append(cur)
            cur = u
        else:
            cur = f"{cur}\n{u}" if cur else u
    if cur:
        chunks.append(cur)
    if len(chunks) >= 2 and len(chunks[-1]) < min_len:
        chunks[-2] = chunks[-2] + "\n" + chunks[-1]
        chunks.pop()
    out: list[str] = []
    for i, c in enumerate(chunks):
        if i > 0 and overlap > 0:
            c = chunks[i - 1][-overlap:] + "\n" + c
        out.append(c[:hard_max])
    return out


def rebuild_index(conn: sqlite3.Connection, docs: Iterable[dict], *, init_schema: bool = True) -> dict:
    """全量重建公告分段索引。docs: {doc_id, title, url, region, publish_date, text}。返回 {docs, chunks}。"""
    if init_schema:
        conn.executescript(FTS_SCHEMA_SQL)
    conn.execute("DELETE FROM announcement_fts")
    conn.execute("DELETE FROM announcement_chunks")
    doc_count = chunk_count = 0
    for d in docs:
        doc_count += 1
        url = str(d.get("url") or "")
        for i, c in enumerate(chunk_text(d.get("text") or ""), start=1):
            chunk_id = f"{d['doc_id']}#{i:03d}"
            conn.execute(
                "INSERT OR REPLACE INTO announcement_chunks (chunk_id, doc_id, title, url, region, publish_date, chunk_no, content)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (chunk_id, str(d["doc_id"]), d.get("title") or "", url, d.get("region") or "",
                 d.get("publish_date") or "", i, c),
            )
            conn.execute(
                "INSERT INTO announcement_fts (content, chunk_id) VALUES (?,?)",
                (space_cjk(c), chunk_id),
            )
            chunk_count += 1
    conn.commit()
    return {"docs": doc_count, "chunks": chunk_count}


T13_SQL = (
    "SELECT c.chunk_id AS row_id, c.url AS source_url, c.title, c.region, c.publish_date, c.chunk_no,"
    " snippet(announcement_fts, 0, '[', ']', '…', 24) AS snippet,"
    " (SELECT max(f.publish_date) FROM announcement_chunks f) AS data_as_of"
    " FROM announcement_fts JOIN announcement_chunks c ON c.chunk_id = announcement_fts.chunk_id"
    " WHERE announcement_fts MATCH fts_query(:q) AND (:region = '' OR c.region = :region)"
    " ORDER BY rank"
)


def t13_spec() -> ToolSpec:
    return ToolSpec(
        template_id="T13",
        name="announcement_fulltext_search",
        description="A2：公告原文片段检索（SQLite FTS5，公告分块表 + 元数据过滤）",
        sql=T13_SQL,
        params=(
            ParamSpec(name="q", type="str", required=True, max_length=MAX_QUERY_CHARS),
            ParamSpec(name="region", type="str", required=False, default="", max_length=20),
        ),
        max_rows=8,
        criteria_note="只检索已有公告文本片段；命中片段必须回带 source_url；无命中→NO_EVIDENCE 拒答",
        extras={"fts_schema": "announcement_chunks + announcement_fts(fts5, unicode61, cjk 按字拆)"},
    )


def register_fts_tools(registry: ToolRegistry) -> ToolRegistry:
    registry.register(t13_spec())
    return registry


def build_fts_registry() -> ToolRegistry:
    reg = ToolRegistry()
    register_fts_tools(reg)
    return reg
