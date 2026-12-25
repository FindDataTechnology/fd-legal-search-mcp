# fd-legal-search-mcp

<!-- deploy-location -->
> **部署清单不在本仓。** 集群清单已迁至 `fd-infra-deploy/all-services/`，
> Application 定义在 `fd-infra-deploy/argocd/`。
> 原因与判据：`openspec/changes/consolidate-deploy-manifests`（2026-11-20）。


> **Part of the [Lex line (寻数·识律)](https://www.finddatatech.cloud/products/lex) of [FindData](https://www.finddatatech.cloud)** — Legal search MCP — retrieval over the legal corpus, exposed as agent tools.

识律（lex 线）法律检索 MCP：法条检索与条级引用解析、类案检索（裁判文书）、指导案例检索、五源法律语料——逐结果溯源，可私有化部署。

新仓依据 `openspec/changes/lex-platform-v1`（task 1.1）。本服务是 2026-09-19「不新建 server」决定的翻案落地：`wenshu_db` 在库已消解「类案检索无数据源」的前提。

> **数据量口径**：裁判文书按 `fd-lex/collateral/numbers.md` 的 N3/N4 计——**3,700 万（37,001,012）**，行数与篇数同值（`doc_id` 全表唯一，装载链已去重）。本文件早前写的 1,050 万是历史快照，已废止；对外口径一律引 numbers.md。

## 工具面（契约）

| 工具 | 能力 | 数据源 | 实现跟踪 |
|---|---|---|---|
| `law_search` / `law_read` | 法条检索 / 法规详情 | `law_db.laws` | task 7.1（迁自 business-mcp，等价对账） |
| `law_semantic_search` | 法条语义检索 | Qdrant `law_chunks_v2`（364,801 点，1024 维） | task 1.2 |
| `law_reference` | 条级引用解析 | 法规目录（32,296 部） | task 1.2 |
| `wenshu_search` / `wenshu_read` | 类案检索 / 裁判文书正文 | `wenshu_db`（3,700 万篇，见上方口径注）+ RustFS zstd 块 | task 1.3 |
| `guide_cases_search` / `guide_cases_read` | 指导案例检索 / 读取 | `law_db.guide_cases`（278+15） | task 1.4 |
| `legal_docs_search` / `legal_docs_read` | 五源语料检索 / 读取 | `law_db.legal_documents`（47,256 篇） | task 7.1（迁自 business-mcp，等价对账） |
| `authority_verify` | 引证核验（《法规》第X条 / 指导案例 / 案号 → 现行状态 verdict） | `law_db.laws` + `law_db.guide_cases` | 2026-12-25 良律工作台 P1（只读，逐条 provenance） |

全部工具均已在册并接线（2026-10-19 起 10/10 commercial；2026-12-25 增 `authority_verify` 共 11/11）；上游不可用或参数缺失时以结构化错误如实回报（含 upstream/tracking），不返回编造数据；未命中一律如实返回空结果。

## 溯源契约

每个结果携带 `provenance`：`source` / `stable_id` / `as_of`。缺失即 bug，不做降级。
（见 `openspec/changes/lex-platform-v1/specs/lex-mcp-surface/spec.md`）

## 配置

全部走环境变量（见 `.env.example`）。零配置即可启动——握手与工具枚举可用；工具调用时对缺失配置如实回报 `upstream_unavailable` 并指名缺失变量。

## 本地开发

```sh
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest
.venv/bin/fd-legal-search-mcp serve            # http://127.0.0.1:8000
.venv/bin/fd-legal-search-mcp serve --transport stdio
```

## 发布通道

GitHub Actions -> TCR。每次 push 到 `main` 先跑测试，通过后构建并推送镜像，
tag 为 `sha-<短哈希>` + 滚动 `main`。构建发生在**公开**镜像仓（`scs001/fd-legal-search-mcp`）：
私有仓的 Actions 有月度分钟额度，用尽后 job 会在启动阶段直接失败（无 runner、无日志），
公开仓不限时。发布脚本：`scripts/publish-public-mirror.sh`。

## 案卷产物契约（跨仓共用）

检索结果若要作为案卷产物登记（change `lex-matter-spine`），除本仓 `provenance` 三件套外，
还须满足案卷产物契约：`../fd-lex/contracts/lex-artifact.schema.json`（四项必填
`producer` / `refs` / `sha256` / `payload`；检索类另需 `provenance`）。本仓的
`ensure_provenance()` 与该契约的 `provenance` 部分是同一口径，不另立第二套。