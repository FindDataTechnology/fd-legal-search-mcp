"""引证核验（authority_verify）离线测试：不触网，数据源一律 monkeypatch。"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import pytest
from fastmcp import Client

from fd_legal_search_mcp import tools_authority as ta
from fd_legal_search_mcp.config import Settings
from fd_legal_search_mcp.server import create_server

_TS = datetime(2026, 9, 9, 8, 4, 29, tzinfo=timezone.utc)

_LAW_CONTENT = (
    "中华人民共和国民法典\n"
    "第一编　总则\n"
    "第一条　为了保护民事主体的合法权益，调整民事关系，维护社会和经济秩序，适应中国特色社会主义发展要求，弘扬社会主义核心价值观，根据宪法，制定本法。\n"
    "第五百七十七条　当事人一方不履行合同义务或者履行合同义务不符合约定的，应当承担继续履行、采取补救措施或者赔偿损失等违约责任。\n"
    "第五百七十八条　当事人一方明确表示或者以自己的行为表明不履行合同义务的，对方可以在履行期限届满前请求其承担违约责任。\n"
)


def _law(**over: Any) -> dict[str, Any]:
    row = {
        "id": 69695, "title": "中华人民共和国民法典", "category": "法律", "type": "法律",
        "status": "有效", "publish": "2020-05-28 00:00:00", "expiry": None, "created_at": _TS,
    }
    row.update(over)
    return row


def _settings(**over: Any) -> Settings:
    base = dict(
        law_database_url="postgresql://fake/law_db",
        wenshu_database_url=None, qdrant_url=None, qdrant_collection="law_chunks_v2",
        qdrant_api_key=None, rustfs_endpoint=None, rustfs_bucket="wenshu",
        rustfs_access_key=None, rustfs_secret_key=None, embed_backend="api",
        embed_api_url=None, embed_api_key=None, embed_model="", embed_dim=1024,
    )
    base.update(over)
    return Settings(**base)


@pytest.fixture
def wired(monkeypatch):
    def install(*, laws: list[dict[str, Any]] | None = None,
                contents: dict[int, str] | None = None,
                guides: list[dict[str, Any]] | None = None):
        laws = laws if laws is not None else [_law()]
        contents = contents if contents is not None else {69695: _LAW_CONTENT}
        guides = guides or []

        def route(sql: str, params: dict[str, Any]):
            if "FROM laws WHERE title ILIKE" in sql:
                needle = str(params["pattern"]).strip("%").lower()
                return [r for r in laws if needle in (r["title"] or "").lower()]
            if "AS located" in sql:
                c = contents.get(params["law_id"])
                if c is None:
                    return [{"located": None}]
                return [{"located": bool(re.search(params["pattern"], c))}]
            if "FROM guide_cases WHERE doc_type = 'case'" in sql:
                return [g for g in guides if g.get("case_no") == params["no"]]
            raise AssertionError(f"假数据源未覆盖的 SQL: {sql[:120]}")

        monkeypatch.setattr(ta, "get_pool", lambda env, url: object())
        monkeypatch.setattr(ta, "fetch_all", lambda pool, sql, params=(): route(sql, params))
        monkeypatch.setattr(ta, "fetch_one", lambda pool, sql, params=(): (route(sql, params) or [None])[0])
        return create_server(_settings())

    return install


# ---------------------------------------------------------------- 纯函数


@pytest.mark.parametrize("n,cn", [(1, "一"), (10, "十"), (12, "十二"), (20, "二十"),
                                  (105, "一百零五"), (577, "五百七十七"), (1001, "一千零一")])
def test_int_to_cn(n, cn):
    assert ta._int_to_cn(n) == cn


@pytest.mark.parametrize("raw,n", [("577", 577), ("五百七十七", 577), ("５７７", 577),
                                   ("五百七十七", 577), ("一千零一", 1001), ("abc", None)])
def test_num_to_int(raw, n):
    assert ta._num_to_int(raw) == n


def test_extract_citations_kinds_order_dedupe():
    text = ("依据《中华人民共和国民法典》第五百七十七条，参照《民法典》第577条；"
            "另见指导案例9号与（2023）京01民终1234号。再次引用《中华人民共和国民法典》第五百七十七条。")
    cites = ta.extract_citations(text)
    statutes = [c for c in cites if c["kind"] == "statute"]
    assert [c["title"] for c in statutes] == ["中华人民共和国民法典", "民法典"]
    assert statutes[0]["article"] == 577 and statutes[1]["article"] == 577
    assert any(c["kind"] == "guide_case" and c["guide_no"] == 9 for c in cites)
    assert any(c["kind"] == "case_no" and c["citation"] == "（2023）京01民终1234号" for c in cites)
    # 顺序：民法典 → 民法典(577) → 指导案例 → 案号
    kinds = [c["kind"] for c in cites]
    assert kinds == ["statute", "statute", "guide_case", "case_no"]


def test_extract_citations_title_only():
    cites = ta.extract_citations("依照《中华人民共和国刑法》的规定")
    assert len(cites) == 1 and cites[0]["article"] is None and cites[0]["title"] == "中华人民共和国刑法"


# ---------------------------------------------------------------- wired 行为


async def test_verify_verdict_matrix(wired):
    server = wired(
        laws=[
            _law(),  # 民法典 有效
            _law(id=2, title="旧条例", status="已废止", publish="1990-01-01", expiry="2001-01-01"),
            _law(id=3, title="修订法", status="已修改", publish="2000-01-01"),
            _law(id=4, title="未生效法", status="尚未生效", publish="2026-01-01"),
        ],
        guides=[
            {"source_id": "1001", "case_no": 9, "doc_type": "case", "title": "指导案例9号：买卖合同案",
             "reference_status": "有效", "reference_note": None,
             "publish_at": "2012-09-26", "listed_at": "2012-09-26"},
            {"source_id": "1002", "case_no": 5, "doc_type": "case", "title": "指导案例5号：已废案",
             "reference_status": "不再参照", "reference_note": "再审改判",
             "publish_at": "2011-03-20", "listed_at": "2011-03-20"},
        ],
    )
    text = ("《中华人民共和国民法典》第五百七十七条；《中华人民共和国民法典》第九百九十九条；"
            "《旧条例》第一条；《修订法》第一条；《未生效法》第一条；《不存在的法》第一条；"
            "指导案例9号；指导案例5号；指导案例99号；（2021）京01民终9号。")
    async with Client(server) as client:
        payload = (await client.call_tool("authority_verify", {"text": text})).data
    by = {c["citation"]: c for c in payload["citations"]}

    ok = by["《中华人民共和国民法典》第五百七十七条"]
    assert ok["verdict"] == "ok" and ok["found"] is True and ok["status"] == "有效"
    assert ok["provenance"] == {"source": "law_db.laws", "stable_id": "69695", "as_of": "2026-09-09"}

    missing_article = by["《中华人民共和国民法典》第九百九十九条"]
    assert missing_article["verdict"] == "warn" and missing_article["found"] is True
    assert "条号" in missing_article["note"]

    assert by["《旧条例》第一条"]["verdict"] == "fail"
    assert by["《修订法》第一条"]["verdict"] == "warn"
    assert by["《未生效法》第一条"]["verdict"] == "warn"
    assert by["《不存在的法》第一条"]["verdict"] == "unverified"
    assert "provenance" not in by["《不存在的法》第一条"]

    g9 = by["指导案例9号"]
    assert g9["verdict"] == "ok" and g9["provenance"]["source"] == "law_db.guide_cases"
    assert g9["provenance"]["stable_id"] == "1001" and g9["provenance"]["as_of"] == "2012-09-26"
    g5 = by["指导案例5号"]
    assert g5["verdict"] == "fail" and "再审改判" in g5["note"]
    assert by["指导案例99号"]["verdict"] == "unverified"

    case_no = by["（2021）京01民终9号"]
    assert case_no["verdict"] == "unverified" and "wenshu_search" in case_no["note"]

    assert payload["summary"] == {"total": 10, "ok": 2, "warn": 3, "fail": 2, "unverified": 3}
    assert payload["truncated"] is False
    assert payload["source"] == "law_db.laws+law_db.guide_cases"
    assert payload["as_of"]


async def test_full_name_abbreviation_resolves(wired):
    server = wired(laws=[_law(), _law(id=7, title="中华人民共和国刑法", status="有效", publish="1997-10-01")],
                   contents={7: "第二百六十四条　盗窃公私财物，数额较大的……"})
    async with Client(server) as client:
        payload = (await client.call_tool("authority_verify", {"text": "《刑法》第二百六十四条"}))
    item = payload.data["citations"][0]
    assert item["verdict"] == "ok"
    assert item["title"] == "中华人民共和国刑法"
    assert item["provenance"]["stable_id"] == "7"


async def test_missing_content_warns_not_ok(wired):
    server = wired(contents={})
    async with Client(server) as client:
        payload = (await client.call_tool("authority_verify", {"text": "《中华人民共和国民法典》第五百七十七条"})).data
    item = payload["citations"][0]
    assert item["verdict"] == "warn"
    assert "正文缺失" in item["note"]


async def test_truncates_over_cap(wired):
    server = wired()
    text = "；".join(f"《中华人民共和国民法典》第五百七十七条" for _ in range(60))
    # 相同引证会被去重；换成互不相同的条号构造 60 条
    text = "；".join(f"《中华人民共和国民法典》第{i}条" for i in range(1, 61))
    async with Client(server) as client:
        payload = (await client.call_tool("authority_verify", {"text": text})).data
    assert payload["truncated"] is True
    assert payload["summary"]["total"] == ta._MAX_CITATIONS


async def test_empty_text_is_invalid_input(wired):
    server = wired()
    async with Client(server) as client:
        r = await client.call_tool("authority_verify", {"text": "   "}, raise_on_error=False)
    assert r.is_error
    assert r.structured_content["error"]["code"] == "invalid_input"


async def test_no_law_db_is_upstream_unavailable():
    server = create_server(_settings(law_database_url=None))
    async with Client(server) as client:
        r = await client.call_tool("authority_verify", {"text": "《民法典》第五百七十七条"}, raise_on_error=False)
    assert r.is_error
    err = r.structured_content["error"]
    assert err["code"] == "upstream_unavailable" and err["upstream"] == "law_db"