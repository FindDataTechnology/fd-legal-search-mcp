#!/usr/bin/env python3
"""检索评测跑分器：金集逐条调检索函数，产出 nDCG@10 / hit@5 / MRR 分域分解。

- 直调 tools_* 内部函数（不起 MCP 服务，db 池经 get_pool 复用）
- 公式口径对齐 law-bench packs/text-retrieval（二元相关判定）
- 类案（case）域按 README「金集 v2 口径」锚定 **标题组**：同标题的裁判文书
  在 3700 万语料里语义可互换，按某一随机 doc_id 判分会随 PG 行序漂移；法条 /
  指导案例仍按 expected_stable_ids 严格判分。
- --baseline eval/baseline.json：对照并按 5% 相对降幅门（core=nDCG@10 分域）给 exit code
- 结果写 --out（默认 eval/latest.json），供 baseline 演进 diff

容器/CI 内没有 git 也能跑：版本标签用 ``--source-sha`` / ``EVAL_SOURCE_SHA`` /
``GITHUB_SHA``，最后才尝试 git；缺失时留空，不因展示字段让评测失败。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = Path(__file__).resolve().parent / "golden" / "legal-retrieval.jsonl"
REL_DROP_GATE = 0.05  # 5% 相对降幅门（spec：核心指标回归门）


def REL_DROP_KEY() -> str:
    return f"{REL_DROP_GATE:.0%}"

sys.path.insert(0, str(ROOT))


def _dcg(rels: list[int]) -> float:
    return sum(rel / math.log2(i + 2) for i, rel in enumerate(rels))


def _ndcg_at_k_rels(rels: list[int], k: int = 10) -> float:
    rels = rels[:k]
    ideal = sorted(rels, reverse=True)
    d = _dcg(ideal)
    return _dcg(rels) / d if d > 0 else 0.0


def _hit_at_k_rels(rels: list[int], k: int = 5) -> float:
    return 1.0 if any(rels[:k]) else 0.0


def _mrr_rels(rels: list[int]) -> float:
    for i, rel in enumerate(rels):
        if rel:
            return 1.0 / (i + 1)
    return 0.0


def _ndcg_at_k(ranked_ids: list[str], expected: set[str], k: int = 10) -> float:
    return _ndcg_at_k_rels([1 if rid in expected else 0 for rid in ranked_ids], k=k)


def _hit_at_k(ranked_ids: list[str], expected: set[str], k: int = 5) -> float:
    return _hit_at_k_rels([1 if rid in expected else 0 for rid in ranked_ids], k=k)


def _mrr(ranked_ids: list[str], expected: set[str]) -> float:
    return _mrr_rels([1 if rid in expected else 0 for rid in ranked_ids])


def _norm_title(value: object) -> str:
    return " ".join(str(value or "").strip().lower().split())


def relevance(
    *,
    domain: str,
    ranked: list[dict],
    expected_ids: list,
    expected_titles: list | None = None,
) -> list[int]:
    """Binary relevance per returned item.

    ``case`` domain uses the expected title group (v2 contract): any returned
    judgment carrying one of ``expected_titles`` is relevant regardless of its
    doc_id. Other domains keep the strict stable_id membership check.
    """
    ids = {str(x) for x in expected_ids or []}
    titles = {_norm_title(t) for t in (expected_titles or []) if _norm_title(t)}
    rels: list[int] = []
    for item in ranked:
        sid = str(item.get("stable_id"))
        title = _norm_title(item.get("title"))
        if domain == "case" and titles:
            rels.append(1 if title in titles else 0)
        else:
            rels.append(1 if sid in ids else 0)
    return rels


_TOOLS: dict | None = None


def _unwrap(r):
    return r if isinstance(r, dict) else r.structured_content


def _tools() -> dict:
    global _TOOLS
    if _TOOLS is None:
        import asyncio
        from fd_legal_search_mcp.server import create_server

        async def _names(s):
            return {t.name: t.fn for t in await s._list_tools()}

        _TOOLS = asyncio.run(_names(create_server()))
    return _TOOLS


def _result_item(x: dict) -> dict:
    return {
        "stable_id": str((x.get("provenance") or {}).get("stable_id")),
        "title": x.get("title") or x.get("标题") or "",
    }


def _run_case(domain: str, query: str, limit: int) -> list[dict]:
    """直调对应工具面闭包，返回按序的结果（stable_id + 标题）。"""
    tools = _tools()
    if domain == "law":
        d = _unwrap(tools["law_search"](query, limit=limit))
    elif domain == "case":
        d = _unwrap(tools["wenshu_search"](query, limit=limit))
    elif domain == "guide":
        d = _unwrap(tools["guide_cases_search"](query, limit=limit))
    else:
        raise SystemExit(f"unknown domain {domain}")
    return [_result_item(x) for x in d["results"]]


def _source_sha(explicit: str | None) -> str:
    """Resolve the code version under test without requiring git in containers.

    Explicit flag wins; then CI/container env (``EVAL_SOURCE_SHA``/``GITHUB_SHA``);
    then a best-effort ``git rev-parse``. A missing git binary is not an eval
    failure — the container image does not ship git, and losing the whole
    scorecard over a display field would be the tail wagging the dog.
    """
    for candidate in (explicit, os.environ.get("EVAL_SOURCE_SHA"), os.environ.get("GITHUB_SHA")):
        if candidate and candidate.strip():
            return candidate.strip()
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, cwd=str(ROOT),
        ).stdout.strip()
        return out
    except (OSError, FileNotFoundError):
        return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", default="eval/baseline.json")
    ap.add_argument("--out", default="eval/latest.json")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--source-sha", default=None,
                    help="code version label; falls back to EVAL_SOURCE_SHA/GITHUB_SHA/git")
    args = ap.parse_args()

    entries = [json.loads(l) for l in GOLDEN.read_text(encoding="utf-8").splitlines() if l.strip()]
    per_domain: dict[str, dict[str, list[float]]] = {}
    per_case: list[dict] = []
    for e in entries:
        ranked = _run_case(e["domain"], e["query"], args.limit)
        rels = relevance(
            domain=e["domain"],
            ranked=ranked,
            expected_ids=e["expected_stable_ids"],
            expected_titles=e.get("expected_titles"),
        )
        m = per_domain.setdefault(e["domain"], {"ndcg10": [], "hit5": [], "mrr": []})
        score = {
            "ndcg10": _ndcg_at_k_rels(rels),
            "hit5": _hit_at_k_rels(rels),
            "mrr": _mrr_rels(rels),
        }
        for k, v in score.items():
            m[k].append(v)
        per_case.append({"domain": e["domain"], "query": e["query"], **score,
                         "matched": sum(rels)})

    def agg(m: dict[str, list[float]]) -> dict:
        return {k: round(sum(v) / len(v), 4) if v else 0.0 for k, v in m.items()}

    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_sha": _source_sha(args.source_sha),
        "domains": {d: agg(m) for d, m in sorted(per_domain.items())},
    }
    core = {d: v["ndcg10"] for d, v in result["domains"].items()}
    result["core"] = {"metric": "ndcg@10", "per_domain": core,
                      "macro": round(sum(core.values()) / len(core), 4) if core else 0.0}
    Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=1))
    for row in per_case:
        print(f"  {row['domain']}/{row['query']}: ndcg10={row['ndcg10']:.4f} "
              f"hit5={row['hit5']:.2f} matched={row['matched']}", file=sys.stderr)

    bp = Path(args.baseline)
    if bp.exists():
        base = json.loads(bp.read_text())
        regressions = []
        for d, v in result["domains"].items():
            b = base["domains"].get(d, {}).get("ndcg10", 0.0)
            if b > 0 and v["ndcg10"] < b * (1 - REL_DROP_GATE):
                regressions.append(f"{d}: ndcg@10 {b} -> {v['ndcg10']} (>{REL_DROP_KEY()})")
        if regressions:
            print("REGRESSION GATE FAILED:", "; ".join(regressions), file=sys.stderr)
            return 2
        print("regression gate: pass")
    else:
        print("no baseline — first run sets it (cp latest.json baseline.json)")
    return 0


if __name__ == "__main__":
    sys.exit(main())