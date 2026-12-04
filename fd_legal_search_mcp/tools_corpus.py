"""五源法律语料域（law_db.legal_documents，唯一键 (source, source_id)）。

五源：gov-rules / mfa-treaty / ccdi-supervisory / rmfyalk / party-regulation。
`legal_docs_search` / `legal_docs_read` 与 business-mcp 的同名工具**等价**：
查询语义（exact > prefix > contains 排序）、来源封闭词表、字段白名单、
"正文未抓取时如实说明"的返回形状都逐项对齐，避免两套口径分叉。

与 business-mcp 的差别只在**落点**：那边经联邦查询层（`domain.query`），
这边直连本服务已配置的 `FDLEX_LAW_DATABASE_URL`；以及本服务所有结果统一
携带 provenance 三件套（source / stable_id / as_of），这是 lex 侧契约。
"""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

from .config import Settings
from .db import fetch_all, get_pool
from .errors import NotFound, Validation
from .provenance import Provenance, ensure_provenance, with_provenance
from .textmatch import escape_like
from .annotations import annotations_for
from .error_mapping import map_errors
from . import limits

_LAW_DB_ENV = "FDLEX_LAW_DATABASE_URL"

_BRAND = "finddata"

# 上限的唯一真源在 limits.py（mcp-result-contract）
_MAX_LIMIT = limits.MAX_LIST_ITEMS

#: 五源封闭词表，与 legal_documents.source 存储值逐一对应。
#: 非法值直接拒绝（`invalid_filter`），不静默匹配空集。
_SOURCES: tuple[str, ...] = (
    "ccdi-supervisory-regulations",
    "gov-rules-library",
    "mfa-treaty-library",
    "party-regulation-library",
    "rmfyalk-case-library",
)

#: legal_documents.doc_type 的封闭词表。真库 `SELECT DISTINCT doc_type`（2026-12-04）
#: 只有这 7 个值；传自然中文（如「行政法规」）因此被明确拒绝而非静默返回空集。
_DOC_TYPES: tuple[str, ...] = (
    "reference-case",
    "rule",
    "treaty",
    "supervisory-regulation",
    "guiding-case",
    "case",
    "party-regulation",
)

_SOURCE_LABELS_ZH: dict[str, str] = {
    "ccdi-supervisory-regulations": "纪检监察法规库",
    "gov-rules-library": "政府规章库",
    "mfa-treaty-library": "外交部条约库",
    "party-regulation-library": "党内法规库",
    "rmfyalk-case-library": "人民法院案例库",
}

#: 检索命中只带这些字段：不带正文、不带爬虫溯源列、不带 metadata jsonb。
_SEARCH_FIELDS = (
    "id", "title", "source", "doc_type", "status", "authority",
    "language", "published_at", "effective_at", "has_content",
)

#: 单篇读取额外暴露 source_url 与 metadata（去掉爬虫内部 object_keys）。
_READ_FIELDS = (
    "id", "title", "source", "doc_type", "status", "authority",
    "language", "published_at", "effective_at", "source_url", "metadata",
)

_NO_BODY_NOTE = (
    "该文档正文未抓取入库：源站正文为页面异步渲染或附件体积超限所致，"
    "现仅提供元数据。"
)

_SOURCE_TABLE = "law_db.legal_documents"


def _lifecycle_status(raw: Any) -> str:
    """Normalise the stored status column to the closed lifecycle vocabulary.

    Newly crawled rows already hold effective/repealed/pending/unknown; older
    rows still carry source text, so translate it here rather than asserting
    an unrecognised value is effective.
    """
    text = "" if raw is None else str(raw).strip()
    if not text:
        return "unknown"
    if text in ("effective", "repealed", "pending", "unknown"):
        return text
    if any(k in text for k in ("废止", "失效", "撤销", "停止执行", "停止适用", "不再适用")):
        return "repealed"
    if any(k in text for k in ("尚未生效", "待生效", "未生效", "未施行")):
        return "pending"
    if any(k in text for k in ("有效", "现行", "施行", "生效")):
        return "effective"
    return "unknown"


def _strip_object_keys(metadata: Any) -> Any:
    """去掉爬虫内部的 object_keys 条目。"""
    if isinstance(metadata, dict):
        return {k: v for k, v in metadata.items() if k != "object_keys"}
    return metadata


def _provenance(row: dict[str, Any]) -> Provenance:
    """as_of 用入库时间（loaded_at）——它是这行数据真实成立的口径日期。"""
    as_of = row.get("loaded_at")
    if hasattr(as_of, "isoformat"):
        as_of = as_of.isoformat()
    return Provenance(
        source=_SOURCE_TABLE,
        stable_id=str(row.get("id")),
        as_of=str(as_of) if as_of else "",
    )


def register(mcp: FastMCP, settings: Settings) -> None:

    @mcp.tool(annotations=annotations_for("legal_docs_search"))
    @map_errors
    def legal_docs_search(
        title_query: str,
        source: str | None = None,
        doc_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Search legal-document titles across the five corpora (47,256 篇).

        Ranked exact > prefix > contains in SQL before the window is applied,
        so exact/prefix hits are never lost to the limit. `limit` caps one page
        (max 200); pass `offset` to read further and use `next_offset` while
        `truncated` is true.

        `source` and `doc_type` are closed vocabularies of the five corpus codes
        and the seven document types — an unknown value is rejected with
        `invalid_filter` plus the valid list, never silently matched to nothing.

        Document bodies are never returned here; `has_content` says whether
        `legal_docs_read` can serve one. `lifecycle_status` is a closed
        vocabulary (effective/repealed/pending/unknown); `unknown` means the
        source published no validity and must not be read as effective.
        Every hit carries provenance
        (source=law_db.legal_documents, stable_id=doc_id, as_of=入库时间).
        """
        q = (title_query or "").strip()
        if not q:
            return {"results": [], "count": 0, "truncated": False, "brand": _BRAND}
        src = (source or "").strip() or None
        if src is not None and src not in _SOURCES:
            return {
                "status": "invalid_filter",
                "field": "source",
                "valid_sources": list(_SOURCES),
                "brand": _BRAND,
            }
        dtype = (doc_type or "").strip().lower() or None
        if dtype is not None and dtype not in _DOC_TYPES:
            return {
                "status": "invalid_filter",
                "field": "doc_type",
                "valid_doc_types": list(_DOC_TYPES),
                "brand": _BRAND,
            }
        off = int(offset)
        if off < 0:
            raise Validation(f"validation：offset 不能为负数（实得 {off}）")
        limit = min(max(int(limit), 1), _MAX_LIMIT)
        esc = escape_like(q)
        params: dict[str, Any] = {
            "exact": esc,
            "prefix": f"{esc}%",
            "pattern": f"%{esc}%",
            "lim": limit + 1,
            "off": off,
        }
        sql = (
            "SELECT id, title, source, doc_type, status, authority, language,\n"
            "       published_at::date::text AS published_at,\n"
            "       effective_at::date::text AS effective_at,\n"
            "       (content IS NOT NULL) AS has_content,\n"
            "       loaded_at\n"
            "FROM legal_documents\n"
            "WHERE title ILIKE %(pattern)s\n"
        )
        if src is not None:
            params["src"] = src
            sql += "  AND source = %(src)s\n"
        if dtype is not None:
            params["doc_type"] = dtype
            sql += "  AND doc_type = %(doc_type)s\n"
        sql += (
            "ORDER BY CASE WHEN title ILIKE %(exact)s THEN 0\n"
            "              WHEN title ILIKE %(prefix)s THEN 1\n"
            "              ELSE 2 END, title, id\n"
            "LIMIT %(lim)s OFFSET %(off)s"
        )

        pool = get_pool(_LAW_DB_ENV, settings.law_database_url)
        rows = fetch_all(pool, sql, params)

        truncated = len(rows) > limit
        hits = []
        for row in rows[:limit]:
            item = {k: row.get(k) for k in _SEARCH_FIELDS}
            item["lifecycle_status"] = _lifecycle_status(row.get("status"))
            item["has_content"] = bool(row.get("has_content"))
            item["source_label_zh"] = _SOURCE_LABELS_ZH.get(row.get("source") or "")
            item["brand"] = _BRAND
            hits.append(with_provenance(item, _provenance(row)))
        out = {
            "results": ensure_provenance(hits),
            "count": len(hits),
            "truncated": truncated,
            "brand": _BRAND,
        }
        if truncated:
            out["next_offset"] = off + len(hits)
        return out

    @mcp.tool(annotations=annotations_for("legal_docs_read"))
    @map_errors
    def legal_docs_read(
        doc_id: int,
        offset: int = 0,
        max_chars: int = limits.DEFAULT_BODY_CHARS,
    ) -> dict[str, Any]:
        """Read one legal document by `doc_id`, body included only when fetched.

        Returns full metadata (including `source_url` and the crawler `metadata`
        jsonb minus its internal `object_keys`) plus `content_available`. When
        the body never made it into the corpus the answer carries an honest
        `note` and the `content` key is **absent** — not an empty string.
        Unknown ids return `not_found`.

        正文按窗口返回：单次最多 ``max_chars`` 字符（默认 12000，上限 40000），
        从 ``offset`` 起算。本语料实测有 493 篇正文超过默认窗口、最长 177,139
        字符——不分段会一次吃掉调用方的上下文预算。``total_chars`` 与
        ``next_offset`` 给出续读位置；按字符切分，分段拼接后与原文逐字符一致。
        """
        pool = get_pool(_LAW_DB_ENV, settings.law_database_url)
        rows = fetch_all(
            pool,
            "SELECT id, title, source, doc_type, status, authority, language,\n"
            "       published_at::date::text AS published_at,\n"
            "       effective_at::date::text AS effective_at,\n"
            "       source_url, metadata, loaded_at,\n"
            "       (content IS NOT NULL) AS content_available, content\n"
            "FROM legal_documents\n"
            "WHERE id = %s",
            (int(doc_id),),
        )
        if not rows:
            # 与另两个 read 工具一致：未找到走错误码而不是一个看起来成功的
            # `{"status": "not_found"}` 载荷。同一服务里三个 read 工具对同一件
            # 事给出两种形状，调用方就得写两条分支——而"写两条分支"正是
            # 错误码标准化要消除的成本。
            raise NotFound(
                f"not_found：legal_documents 中不存在 doc_id={doc_id}")
        row = rows[0]
        out: dict[str, Any] = {k: row.get(k) for k in _READ_FIELDS}
        out["lifecycle_status"] = _lifecycle_status(row.get("status"))
        out["source_label_zh"] = _SOURCE_LABELS_ZH.get(row.get("source") or "")
        out["metadata"] = _strip_object_keys(out.get("metadata"))
        out["content_available"] = bool(row.get("content_available"))
        if out["content_available"]:
            body = row.get("content") or ""
            start_at = max(0, int(offset))
            if start_at >= len(body) and body:
                # 越界要点名，不回空串——空串看起来像"文档到此为止"。
                raise NotFound(
                    f"not_found：offset {start_at} 超出正文长度 {len(body)}；"
                    "用 total_chars 内的偏移重试。"
                )
            chunk, end_at, has_more = limits.slice_window(body, start_at, max_chars)
            out["content"] = chunk
            out.update(limits.truncation_fields(
                total=len(body), offset=start_at, returned=len(chunk)))
        else:
            out["note"] = _NO_BODY_NOTE
        out["brand"] = _BRAND
        return with_provenance(out, _provenance(row))
