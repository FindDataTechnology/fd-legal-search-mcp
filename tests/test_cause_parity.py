"""2.2 两侧同夹具契约测试（lex / fd-legal-search-mcp 侧）。

与 business-mcp 侧 ``tests/test_cause_parity.py`` 同夹具、同用例名；夹具取值来自
真库只读复核（``wenshu_db@100.64.0.5:5432`` / ``fdbiz_ro``，2026-12-06）：

- 劳动争议 ref=1、民间借贷纠纷 ref=7：均有大量命中（分别 1,422,261 / 6,653,362 行）。
- 「受贿；贪污；诈骗」ref=5194：字典内合法，但 ``judgments`` 0 行（合法但空，
  负例自证——空结果集既不是 ``invalid_filter``，也不是无过滤全表扫）。

本文件只断言响应形状与案由过滤接线，不改动实现代码；两侧实现若有不一致，
照实记录，不在此顺手统一。
"""
from __future__ import annotations

import pytest
from fastmcp import Client

from fd_legal_search_mcp import tools_case
from fd_legal_search_mcp.server import create_server

# --- 真库只读夹具（2026-12-06，wenshu_db，fdbiz_ro）---

#: 两个有命中的合法案由：txt / 字典 ref_key / 一篇真实样本文书。
CAUSE_FIXTURE = [
    {
        "txt": "劳动争议",
        "ref_key": 1,
        "doc_id": "3d9780bb29c04806a9fcac9c01336617",
        "title": "闫洁与西安新青年控股集团有限公司劳动争议纠纷执行裁定书",
    },
    {
        "txt": "民间借贷纠纷",
        "ref_key": 7,
        "doc_id": "eb23c564a8884f50ae64ad5800343e9b",
        "title": "撤诉裁定【孟祥珍诉朱彦铭、刘秀荣民间借贷纠纷】.doc",
    },
]

#: 字典内合法、judgments 0 行的案由（负例自证）。
CAUSE_EMPTY = {"txt": "受贿；贪污；诈骗", "ref_key": 5194}

#: 字典内不存在的案由（非法值）。
CAUSE_INVALID = "劳动争仪"

#: 案由字典总行数（真库复核）。
CAUSE_DICT_TOTAL = 13903

#: 合法命中信封 / 非法拒绝信封的顶层键集合（与 business-mcp 侧逐字对齐）。
VALID_ENVELOPE_KEYS = {"results", "count", "truncated", "brand"}
INVALID_ENVELOPE_KEYS = {
    "status", "field", "valid_causes", "valid_causes_total", "brand",
}


def _detail_row(fix: dict) -> dict:
    """按白名单字段造一篇详情行（真实样本标题/doc_id）。"""
    return {
        "doc_id": fix["doc_id"],
        "案号": "（2024）京01民初1号",
        "标题": fix["title"],
        "法院": "北京市第一中级人民法院",
        "案由": fix["txt"],
        "省": "北京",
        "市": None,
        "案件类型": "民事案件",
        "文书类型": "判决书",
        "审理程序": "一审",
        "法院级别": "中级法院",
        "判决年份": 2024,
        "判决结果": "部分支持",
        "判决时间": "2024-05-20",
        "发布时间": "2024-06-01",
        "has_body": True,
    }


def _install(monkeypatch, *, ref_rows, sample_rows, total_row, candidates, details):
    """patch get_pool / _fetch_candidates / fetch_all，捕获字典与主查询。"""
    captured: dict = {"fetch_all": [], "candidate_sql": None,
                      "candidate_params": None}

    def fake_fetch_all(pool, sql, params=()):
        captured["fetch_all"].append({"sql": sql, "params": params})
        if "SELECT ref_key FROM dict_texts" in sql:
            return list(ref_rows)
        if "SELECT txt FROM dict_texts" in sql:
            return list(sample_rows)
        if "count(*)" in sql:
            return [total_row]
        return list(details)

    def fake_candidates(pool, sql, params):
        captured["candidate_sql"] = sql
        captured["candidate_params"] = dict(params)
        return list(candidates)

    monkeypatch.setattr(tools_case, "get_pool", lambda env, url: object())
    monkeypatch.setattr(tools_case, "fetch_all", fake_fetch_all)
    monkeypatch.setattr(tools_case, "_fetch_candidates", fake_candidates)
    return captured


def _is_dict_query(sql: str) -> bool:
    return (
        "SELECT ref_key FROM dict_texts" in sql
        or "SELECT txt FROM dict_texts" in sql
        or "count(*)" in sql
    )


class TestCauseParity:
    async def test_valid_cause_hits(self, monkeypatch):
        """合法案由：命中集合非空，cause_refs 解析进参数，候选 SQL 裁到案由引用列。"""
        for fix in CAUSE_FIXTURE:
            captured = _install(
                monkeypatch,
                ref_rows=[{"ref_key": fix["ref_key"]}],
                sample_rows=[{"txt": "劳动争议"}, {"txt": "买卖合同纠纷"}],
                total_row={"n": CAUSE_DICT_TOTAL},
                candidates=[{"doc_id": fix["doc_id"], "标题": fix["title"]}],
                details=[_detail_row(fix)],
            )
            async with Client(create_server()) as client:
                result = await client.call_tool(
                    "wenshu_search",
                    {"title_query": "纠纷", "cause": fix["txt"]},
                )
            out = result.data

            assert set(out) == VALID_ENVELOPE_KEYS
            assert out["count"] == 1
            assert len(out["results"]) == 1
            row = out["results"][0]
            assert row["doc_id"] == fix["doc_id"]
            assert row["案由"] == fix["txt"]

            assert captured["candidate_params"]["cause_refs"] == [fix["ref_key"]]
            assert 'j."案由引用" = ANY(%(cause_refs)s)' in captured["candidate_sql"]

    async def test_invalid_cause_shape(self, monkeypatch):
        """非法案由：返回 invalid_filter，键集合与 business 侧一致，不触 judgments。"""
        captured = _install(
            monkeypatch,
            ref_rows=[],
            sample_rows=[{"txt": "劳动争议"}, {"txt": "买卖合同纠纷"}],
            total_row={"n": CAUSE_DICT_TOTAL},
            candidates=[],
            details=[],
        )
        async with Client(create_server()) as client:
            result = await client.call_tool(
                "wenshu_search",
                {"title_query": "纠纷", "cause": CAUSE_INVALID},
            )
        out = result.data

        assert out["status"] == "invalid_filter"
        assert out["field"] == "cause"
        assert set(out) == INVALID_ENVELOPE_KEYS
        assert isinstance(out["valid_causes"], list)
        assert out["valid_causes_total"] == CAUSE_DICT_TOTAL
        assert "results" not in out
        # 只查字典（解析 / 样本 / 总数），未发 judgments 候选查询。
        assert all(_is_dict_query(c["sql"]) for c in captured["fetch_all"])

    async def test_valid_but_empty_cause(self, monkeypatch):
        """合法但 0 行案由：空结果集，不是 invalid_filter；查询仍带案由裁剪。"""
        captured = _install(
            monkeypatch,
            ref_rows=[{"ref_key": CAUSE_EMPTY["ref_key"]}],
            sample_rows=[],
            total_row={"n": CAUSE_DICT_TOTAL},
            candidates=[],
            details=[],
        )
        async with Client(create_server()) as client:
            result = await client.call_tool(
                "wenshu_search",
                {"title_query": "纠纷", "cause": CAUSE_EMPTY["txt"]},
            )
        out = result.data

        assert out["results"] == []
        assert out["count"] == 0
        assert out["truncated"] is False
        assert "status" not in out  # 不是 invalid_filter

        assert captured["candidate_params"]["cause_refs"] == [CAUSE_EMPTY["ref_key"]]
        assert 'j."案由引用" = ANY(%(cause_refs)s)' in captured["candidate_sql"]
