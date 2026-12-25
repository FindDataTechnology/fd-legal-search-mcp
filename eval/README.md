# 检索质量门（spec: legal-retrieval-quality）

- `golden/legal-retrieval.jsonl` — 金集（24 条：law/case/guide 三域，exact/prefix/partial 难度）。
  期望命中全部锚定当前库实查（`golden/build_golden.py --stage candidates` 产候选，人工筛选定稿）。
- `run_retrieval_eval.py` — 直调工具闭包跑分（nDCG@10/hit@5/MRR 分域分解）。
  `--baseline eval/baseline.json` 对照，5% 相对降幅门（exit 2）。
  **评分口径**：`case` 域按 `expected_titles` 标题组判相关（任何同标题裁判文书即相关）；
  `law` / `guide` 仍按 `expected_stable_ids` 严格判分。容器内无 git 不影响跑分，
  版本标签用 `--source-sha` / `EVAL_SOURCE_SHA` / `GITHUB_SHA`。
- `baseline.json` — 当前语义基线（2026-12-25 标题组口径刷新，宏平均 1.0）。
- `report_card.py` → `REPORT_CARD.md` — 对外一页评测报告卡（分域 nDCG@10/hit@5/MRR + 基线 Δ + 工具面只读数），只读仓库内 JSON，不连库。

## 已证缺陷（金集首功）
wenshu_search 候选阶段「无序 LIMIT 2000」在 contains 命中 >> 2000 时把 exact/prefix 段
完全吞掉（『买卖合同纠纷』exact 48 行全不进窗）。已修：三段分窗候选（exact 50/prefix 500/
contains 2000 合并重排）。修复后 case 域 nDCG@10 0.1→0.52。

## 金集 v2 口径
case 域期望锚「标题组」（同标题 48 行在 3700 万语料里语义可互换，锚特定行会误判）。
评分器自 2026-12-25 起落地该口径：`case` 按返回标题命中 `expected_titles` 判相关，
不再因 PG 任意行序/数据增长误报回归；此前 3 条金集的 `expected_titles` 指向长标题
（如「莫海鸥诉覃政锋民间借贷纠纷民事判决书」）而非 query 对应的精确标题组，已按库内
精确标题行修正。剩余 case 失分=组内行序（PG 任意序 vs 工具排序），非漏检——查询扩展
（D3）经论证无增益，记 deliberate non-do。

## 运行
```sh
set -a && source .env && set +a
python3 eval/run_retrieval_eval.py --baseline eval/baseline.json --out eval/latest.json
# 门失败（exit 2）= 核心指标回退；修代码或论证后更新 baseline
```
容器（无 git / 挂载 eval 脚本）可用：`python /tmp/eval/run_retrieval_eval.py --source-sha <sha>`。
