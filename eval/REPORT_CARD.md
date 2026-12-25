# 识律法律检索 MCP · 评测报告卡

- 生成时间：2026-12-25T21:35:13.666690+00:00
- 代码版本：`3244b43`
- 核心指标（ndcg@10 宏平均）：**1.0**
- 金集规模：24 条（case 10、guide 4、law 10）
- 工具面：11 个工具（只读标注 11/11）

## 检索质量（分域）

| 域 | nDCG@10 | hit@5 | MRR | 基线 nDCG@10 | Δ |
|---|---|---|---|---|---|
| case | 1.0 | 1.0 | 1.0 | 1.0000 | +0.0000 |
| guide | 1.0 | 1.0 | 1.0 | 1.0000 | +0.0000 |
| law | 1.0 | 1.0 | 1.0 | 1.0000 | +0.0000 |

## 口径与诚实边界

- 二元相关判定：`case` 域按金集期望标题组（`expected_titles`）判相关，`law`/`guide` 按 `expected_stable_id` 判相关；排序深度 10，hit 截断 5。
- 金集锚定当前库实查（`eval/golden/legal-retrieval.jsonl`）；语料或排序变更后应复跑并用 5% 相对降幅门对照 baseline。
- 本卡只报检索质量，不评价生成式回答质量；未实跑的指标不写入。

复跑：`set -a && source .env && set +a && python3 eval/run_retrieval_eval.py --baseline eval/baseline.json --out eval/latest.json`
