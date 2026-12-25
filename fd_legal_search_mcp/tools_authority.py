"""引证核验（authority_verify）：把一段文本里的《法规》第X条 / 指导案例N号
逐条对到 law_db.laws 与 law_db.guide_cases 的现行状态。

定位：上游检索型技能（合同审查、文书起草）经常「引用了法条却不知道它还生效吗」。
本工具给出一等公民的核验面：输入一段自然语言文本，抽取引用，回表查状态，
逐条给出 verdict ∈ {ok, warn, fail, unverified} 并附 provenance。

判据（封闭、可复现、不猜）：
- 法规标题在 law_db.laws 命中：按 status 归一（_lifecycle_status）——
  effective→ok；pending/unknown→warn；repealed→fail。
- 引了「第X条」且拿得到 laws.content：条号在正文行首定位不到 → warn
  （条号可能写错或该版本无此条）；正文缺失时只核到法规级并在 note 说明。
- 指导案例N号在 law_db.guide_cases 命中：reference_status 含「不再参照/废止/失效」
  → fail；否则 ok。
- 法规标题没命中 / 普通案号（非指导案例）→ unverified（本库没有可核源，不猜测）。
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from fastmcp import FastMCP

from .annotations import annotations_for
from .config import Settings
from .db import fetch_all, fetch_one, get_pool
from .error_mapping import map_errors
from .errors import Validation
from .provenance import Provenance, with_provenance
from .textmatch import escape_like
from .tools_corpus import _lifecycle_status
from . import limits

_LAW_DB_ENV = "FDLEX_LAW_DATABASE_URL"
_SOURCE_LAWS = "law_db.laws"
_SOURCE_GUIDE = "law_db.guide_cases"
_BRAND = "finddata"

_MAX_TEXT_CHARS = limits.MAX_CITATION_TEXT_CHARS
_MAX_CITATIONS = limits.MAX_CITATIONS

_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}
_FW_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")
_CN_NUMERAL_RUN = "零一二两三四五六七八九十百千万"
_ARTICLE_NUM_RUN = r"[0-9０-９" + _CN_NUMERAL_RUN + r"]+"

_STATUTE_RE = re.compile(
    r"《\s*([^《》]{1,80}?)\s*》"
    r"(?:\s*第\s*(" + _ARTICLE_NUM_RUN + r")\s*条(?:\s*之\s*(" + _ARTICLE_NUM_RUN + r"))?)?"
)
_GUIDE_CASE_RE = re.compile(r"指导案例\s*第?\s*(\d{1,4})\s*号")
#: 普通裁判文书案号：仅识别，不在本工具可核范围（如实 unverified）。
_CASE_NO_RE = re.compile(r"[（(]\s*\d{4}\s*[）)]\s*[\u4e00-\u9fff0-9A-Za-z]{1,14}?号")


def _cn_to_int(s: str) -> int:
    total = section = current = 0
    for ch in s:
        if ch in _CN_DIGITS:
            current = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            if unit == 10000:
                section = (section + current) * unit
                total += section
                section = current = 0
            else:
                section += (current or 1) * unit
                current = 0
    return total + section + current


def _num_to_int(numeral: str) -> int | None:
    s = numeral.translate(_FW_DIGITS)
    if s.isdigit():
        return int(s)
    n = _cn_to_int(s)
    return n if n > 0 else None


def _int_to_cn(n: int) -> str:
    """int -> 中文条号（1..99999），与 laws.content 里的条头写法对齐。"""
    digits = "零一二三四五六七八九"
    if n <= 0:
        return str(n)
    if n < 10:
        return digits[n]
    if n < 20:
        return "十" + (digits[n % 10] if n % 10 else "")
    out: list[str] = []
    zero_pending = False
    for value, name in ((10000, "万"), (1000, "千"), (100, "百"), (10, "十"), (1, "")):
        d, n = divmod(n, value)
        if d:
            if zero_pending and out:
                out.append("零")
            out.append(digits[d] + name)
            zero_pending = False
        elif out and n:
            zero_pending = True
    return "".join(out)


# ---------------------------------------------------------------- 抽取


def extract_citations(text: str) -> list[dict[str, Any]]:
    """从自然语言文本抽取引证，保序去重。"""
    found: list[tuple[int, dict[str, Any]]] = []
    for m in _STATUTE_RE.finditer(text or ""):
        title = (m.group(1) or "").strip()
        if not title:
            continue
        raw_article = m.group(2)
        article = _num_to_int(raw_article) if raw_article else None
        citation = m.group(0).strip()
        item = {
            "citation": citation,
            "kind": "statute",
            "title": title,
            "article": article,
            "article_raw": raw_article,
            "suffix_raw": f"之{m.group(3)}" if m.group(3) else None,
        }
        found.append((m.start(), item))
    for m in _GUIDE_CASE_RE.finditer(text or ""):
        found.append((m.start(), {
            "citation": m.group(0).strip(),
            "kind": "guide_case",
            "title": None,
            "article": None,
            "article_raw": None,
            "suffix_raw": None,
            "guide_no": int(m.group(1)),
        }))
    for m in _CASE_NO_RE.finditer(text or ""):
        found.append((m.start(), {
            "citation": m.group(0).strip(),
            "kind": "case_no",
            "title": None,
            "article": None,
            "article_raw": None,
            "suffix_raw": None,
        }))
    found.sort(key=lambda pair: pair[0])
    out: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for _, item in found:
        key = (item["kind"], item.get("title"), item.get("article"),
               item.get("suffix_raw"), item.get("guide_no"), item["citation"])
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


# ---------------------------------------------------------------- 回表


def _as_of_date(value: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str) and len(value) >= 10:
        return value[:10]
    return str(value or "")


def _publish_num(row: dict[str, Any]) -> int:
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(row.get("publish") or ""))
    return int(m.group(1) + m.group(2) + m.group(3)) if m else 0


def _rank_key(row: dict[str, Any], needle: str) -> tuple[Any, ...]:
    t = (row.get("title") or "").strip().lower()
    if t == needle:
        rank = 0
    elif t == f"中华人民共和国{needle}":
        rank = 1
    elif t.startswith(needle) or t.startswith(f"中华人民共和国{needle}"):
        rank = 2
    else:
        rank = 3
    status_cls = 0 if _lifecycle_status(row.get("status")) == "effective" else 1
    return (rank, status_cls, -_publish_num(row), row.get("id") or 0)


_LAW_CANDIDATES_SQL = (
    "SELECT id, title, category, type, status, publish, expiry, created_at\n"
    "FROM laws WHERE title ILIKE %(pattern)s"
)
# 条号定位：库内正则判定后只回三态布尔（见 _article_located_db），不再整列拉 content。
_LAW_LOCATED_SQL = (
    "SELECT CASE WHEN content IS NULL OR content = '' THEN NULL "
    "WHEN content ~ %(pattern)s THEN true ELSE false END AS located "
    "FROM laws WHERE id = %(law_id)s"
)
_GUIDE_BY_NO_SQL = (
    "SELECT source_id, case_no, doc_type, title, reference_status, reference_note,\n"
    "       publish_at, listed_at\n"
    "FROM guide_cases WHERE doc_type = 'case' AND case_no = %(no)s"
)


def _resolve_law(pool: Any, title: str) -> dict[str, Any] | None:
    rows = fetch_all(pool, _LAW_CANDIDATES_SQL, {"pattern": f"%{escape_like(title)}%"})
    if not rows:
        return None
    return min(rows, key=lambda r: _rank_key(r, title.strip().lower()))


def _article_pattern(article: int, article_raw: str | None) -> str:
    """条头正则：行首「第X条」，X 覆盖阿拉伯数字 / 中文数字 / 原文写法。"""
    cands = {str(article)}
    cn = _int_to_cn(article)
    if cn:
        cands.add(cn)
    if article_raw:
        cands.add(article_raw.translate(_FW_DIGITS))
    alt = "|".join(sorted({re.escape(c) for c in cands if c}))
    return r"(?m)^[ \t　]*第\s*(?:" + alt + r")\s*条"


def _article_located(content: str | None, article: int | None, article_raw: str | None) -> bool | None:
    """正文里能否在行首定位到「第X条」条头；content 缺失返回 None（未知）。"""
    if not content:
        return None
    if article is None:
        return None
    return bool(re.search(_article_pattern(article, article_raw), content))


def _article_located_db(pool: Any, law_id: Any, article: int | None, article_raw: str | None) -> bool | None:
    """条号定位在库内判（三态：true 命中 / false 未命中 / None 正文缺失）。

    laws.content 常达数百 KB（民法典约 13 万字），整列拉回进程再匹配既多传数据，
    又会被跨网链路抖动放大（实测某节点拉 120KB 中文文本耗时 19s+，整列超时）。
    改由 PostgreSQL 正则 `~` 只回一个布尔值，语义与 _article_located 完全一致。
    """
    if article is None:
        return None
    row = fetch_one(pool, _LAW_LOCATED_SQL, {
        "law_id": law_id, "pattern": _article_pattern(article, article_raw)})
    if row is None:
        return None
    return row.get("located")


def _verify_statute(pool: Any, item: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        **item,
        "verdict": "unverified",
        "found": False,
        "status": None,
        "note": "",
    }
    row = _resolve_law(pool, item["title"])
    if row is None:
        out["note"] = f"法规标题「{item['title']}」未在 law_db.laws 命中（可能为简称误写、已改名或不在库内）"
        return out
    life = _lifecycle_status(row.get("status"))
    status_text = row.get("status")
    out["found"] = True
    out["status"] = status_text
    out["law_id"] = row.get("id")
    out["title"] = row.get("title")
    out["publish"] = row.get("publish")
    out["expiry"] = row.get("expiry")
    out["provenance"] = Provenance(
        _SOURCE_LAWS, str(row.get("id")), _as_of_date(row.get("created_at"))
    ).to_dict()

    if life == "repealed":
        out["verdict"] = "fail"
        expiry = f"，失效日期 {row.get('expiry')}" if row.get("expiry") else ""
        out["note"] = f"该法规当前状态为「{status_text or '已废止/失效'}」{expiry}，不得作为现行依据引用"
        return out
    if life == "pending":
        out["verdict"] = "warn"
        out["note"] = f"该法规状态为「{status_text}」，尚未生效"
        return out
    if life == "unknown":
        out["verdict"] = "warn"
        out["note"] = f"该法规状态为「{status_text or '未知'}」，未能确认现行有效"
        return out

    # effective：再核条号（若引了条）
    if item.get("article") is not None:
        located = _article_located_db(pool, row.get("id"), item["article"], item.get("article_raw"))
        if located is False:
            out["verdict"] = "warn"
            out["note"] = (
                f"法规现行有效，但正文中未定位到第{item['article']}条"
                f"{('之' + item['suffix_raw']) if item.get('suffix_raw') else ''}的条头，请核对条号"
            )
            return out
        if located is None:
            out["note"] = "法规现行有效；正文缺失条号未核（仅核到法规级）"
            out["verdict"] = "warn"
            return out
        out["verdict"] = "ok"
        out["note"] = "法规现行有效，条号在正文中定位到"
        return out
    out["verdict"] = "ok"
    out["note"] = "法规现行有效"
    return out


def _verify_guide_case(pool: Any, item: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        **item,
        "verdict": "unverified",
        "found": False,
        "status": None,
        "note": "",
    }
    rows = fetch_all(pool, _GUIDE_BY_NO_SQL, {"no": item["guide_no"]})
    if not rows:
        out["note"] = f"指导案例{item['guide_no']}号未在 law_db.guide_cases 命中"
        return out
    row = rows[0]
    ref = (row.get("reference_status") or "").strip()
    out["found"] = True
    out["status"] = ref or None
    out["source_id"] = row.get("source_id")
    out["title"] = row.get("title")
    out["provenance"] = Provenance(
        _SOURCE_GUIDE, str(row.get("source_id")),
        _as_of_date(row.get("publish_at") or row.get("listed_at")),
    ).to_dict()
    if any(k in ref for k in ("不再参照", "废止", "失效")):
        out["verdict"] = "fail"
        note = (row.get("reference_note") or "").strip()
        out["note"] = f"该指导案例状态为「{ref}」" + (f"：{note}" if note else "")
        return out
    out["verdict"] = "ok"
    out["note"] = f"指导案例现行有效（reference_status={ref or '有效'}）"
    return out


def _verify_all(pool: Any, text: str, *, as_of: str | None = None) -> dict[str, Any]:
    citations = extract_citations(text)
    truncated = len(citations) > _MAX_CITATIONS
    citations = citations[:_MAX_CITATIONS]
    results: list[dict[str, Any]] = []
    for item in citations:
        if item["kind"] == "statute":
            results.append(_verify_statute(pool, item))
        elif item["kind"] == "guide_case":
            results.append(_verify_guide_case(pool, item))
        else:  # case_no
            results.append({
                **item,
                "verdict": "unverified",
                "found": False,
                "status": None,
                "note": "普通裁判文书案号不在本工具可核范围（本工具核 law_db.laws + 指导案例）；"
                        "如需查案请用 wenshu_search",
            })
    summary = {
        "total": len(results),
        "ok": sum(1 for r in results if r["verdict"] == "ok"),
        "warn": sum(1 for r in results if r["verdict"] == "warn"),
        "fail": sum(1 for r in results if r["verdict"] == "fail"),
        "unverified": sum(1 for r in results if r["verdict"] == "unverified"),
    }
    return {
        "as_of": as_of or date.today().isoformat(),
        "summary": summary,
        "citations": results,
        "truncated": truncated,
        "source": f"{_SOURCE_LAWS}+{_SOURCE_GUIDE}",
        "brand": _BRAND,
        "note": (
            "verdict 口径：ok=可确认现行有效（法规且条号定位到）；warn=存在但状态需注意"
            "（已修改/尚未生效/未知/条号未定位）；fail=已废止/失效/不再参照；"
            "unverified=本库无可核源（未命中或普通案号），不代表引用错误，请人工核对。"
        ),
    }


def register(mcp: FastMCP, settings: Settings) -> None:

    @mcp.tool(annotations=annotations_for("authority_verify"))
    @map_errors
    def authority_verify(text: str) -> dict[str, Any]:
        """Verify statutory citations and guiding cases in a passage against law_db.

        输入一段文本（如合同条款、法律意见、答辩状），抽取其中的《法规》第X条、
        指导案例N号、普通案号，逐条回表 law_db.laws / law_db.guide_cases 核验现行状态：
        `verdict` ∈ {ok, warn, fail, unverified}，并附 provenance
        （source=law_db.laws 或 law_db.guide_cases，stable_id，as_of）。
        `warn` 覆盖：已修改/尚未生效/状态未知、法规有效但条号在正文中未定位到；
        `fail` 覆盖：已废止/失效/不再参照；`unverified` 表示本库没有可核源
        （标题未命中、或普通案号——普通案号请用 wenshu_search），不代表引用错误。
        返回 summary（total/ok/warn/fail/unverified）与逐条 citations；去重保序，
        超过 50 条截断并置 truncated=true。只读、封闭语料、不猜测。
        """
        body = (text or "").strip()
        if not body:
            raise Validation("validation：text 为空，引证核验需要非空文本")
        if len(body) > _MAX_TEXT_CHARS:
            body = body[:_MAX_TEXT_CHARS]
        pool = get_pool(_LAW_DB_ENV, settings.law_database_url)
        return _verify_all(pool, body)