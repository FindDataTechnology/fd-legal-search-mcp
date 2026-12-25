#!/usr/bin/env python3
"""评测报告卡：把 eval/latest.json（可选对照 baseline.json）与工具面清单
压成一页公开可读的 Markdown，供对外展示/复跑核对。

只读、确定性、不连任何库：只读仓库内的 JSON 文件与 tool-surface.json。
诚实边界：本卡只报告**检索质量**（金集 nDCG@10 / hit@5 / MRR 分域），
不评价 LLM 生成的答案质量，也不把未实跑的指标写进卡里。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _load(path: Path) -> dict[str, Any] | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _golden_stats(path: Path) -> dict[str, Any]:
    entries = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    by_domain: dict[str, int] = {}
    for e in entries:
        by_domain[e["domain"]] = by_domain.get(e["domain"], 0) + 1
    return {"total": len(entries), "by_domain": dict(sorted(by_domain.items()))}


def build_card(
    latest: dict[str, Any],
    baseline: dict[str, Any] | None,
    golden: dict[str, Any],
    surface: dict[str, Any],
) -> str:
    lines: list[str] = []
    lines.append("# 识律法律检索 MCP · 评测报告卡")
    lines.append("")
    lines.append(f"- 生成时间：{latest.get('generated_at', '-')}")
    lines.append(f"- 代码版本：`{latest.get('source_sha') or '-'}`")
    core = latest.get("core") or {}
    lines.append(
        f"- 核心指标（{core.get('metric', 'ndcg@10')} 宏平均）：**{core.get('macro', '-')}**"
    )
    lines.append(
        f"- 金集规模：{golden['total']} 条（"
        + "、".join(f"{d} {n}" for d, n in golden["by_domain"].items())
        + "）"
    )
    tools = surface.get("registry", {}).get("expected_tool_count", "-")
    ann = surface.get("tool_annotations", {})
    readonly = sum(1 for a in ann.values() if a.get("readOnlyHint"))
    lines.append(f"- 工具面：{tools} 个工具（只读标注 {readonly}/{len(ann)}）")
    lines.append("")
    lines.append("## 检索质量（分域）")
    lines.append("")
    lines.append("| 域 | nDCG@10 | hit@5 | MRR | 基线 nDCG@10 | Δ |")
    lines.append("|---|---|---|---|---|---|")
    b_domains = (baseline or {}).get("domains", {})
    for d, v in sorted((latest.get("domains") or {}).items()):
        base = (b_domains.get(d) or {}).get("ndcg10")
        delta = "-"
        if isinstance(base, (int, float)):
            delta = f"{v.get('ndcg10', 0.0) - base:+.4f}"
        base_s = f"{base:.4f}" if isinstance(base, (int, float)) else "-"
        lines.append(
            f"| {d} | {v.get('ndcg10', '-')} | {v.get('hit5', '-')} | {v.get('mrr', '-')} | {base_s} | {delta} |"
        )
    lines.append("")
    lines.append("## 口径与诚实边界")
    lines.append("")
    lines.append("- 二元相关判定：`case` 域按金集期望标题组（`expected_titles`）判相关，`law`/`guide` 按 `expected_stable_id` 判相关；排序深度 10，hit 截断 5。")
    lines.append("- 金集锚定当前库实查（`eval/golden/legal-retrieval.jsonl`）；语料或排序变更后应复跑并用 5% 相对降幅门对照 baseline。")
    lines.append("- 本卡只报检索质量，不评价生成式回答质量；未实跑的指标不写入。")
    lines.append("")
    lines.append("复跑：`set -a && source .env && set +a && python3 eval/run_retrieval_eval.py --baseline eval/baseline.json --out eval/latest.json`")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--latest", default=str(ROOT / "eval" / "latest.json"))
    ap.add_argument("--baseline", default=str(ROOT / "eval" / "baseline.json"))
    ap.add_argument("--out", default=str(ROOT / "eval" / "REPORT_CARD.md"))
    args = ap.parse_args()
    latest = _load(Path(args.latest))
    if latest is None:
        raise SystemExit(f"缺少 {args.latest}：先运行 eval/run_retrieval_eval.py")
    card = build_card(
        latest,
        _load(Path(args.baseline)),
        _golden_stats(ROOT / "eval" / "golden" / "legal-retrieval.jsonl"),
        _load(ROOT / "tool-surface.json") or {},
    )
    Path(args.out).write_text(card, encoding="utf-8")
    print(card)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())