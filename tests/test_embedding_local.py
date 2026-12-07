"""本地 embedding 后端切换/回退的离线单测（不触发重依赖与网络）。

覆盖 task 2.1 的「切换 / 回退路径可操作」：backend 分派、维度硬门、
权重目录硬门、plain chunk text（无指令前缀）透传。
真实权重重嵌入一致性与无外网语义检索属 BLOCKED_ENV（需 bundle 权重与离线环境）。
"""

from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace
from pathlib import Path

import pytest

from fd_legal_search_mcp.config import Settings
from fd_legal_search_mcp.embedding import ApiEmbedder, LocalEmbedder, get_embedder
from fd_legal_search_mcp.errors import UpstreamUnavailable


def _settings(**overrides: object) -> Settings:
    payload = dict(
        law_database_url=None,
        wenshu_database_url=None,
        qdrant_url=None,
        qdrant_collection="law_chunks_v2",
        qdrant_api_key=None,
        rustfs_endpoint=None,
        rustfs_bucket="wenshu",
        rustfs_access_key=None,
        rustfs_secret_key=None,
        embed_backend="local",
        embed_api_url=None,
        embed_api_key=None,
        embed_model="Qwen/Qwen3-Embedding-0.6B",
        embed_dim=1024,
        embed_local_path="/tmp/weights",
    )
    payload.update(overrides)
    return Settings(**payload)  # type: ignore[arg-type]


class _RecordingModel:
    def __init__(self, dim: int = 1024) -> None:
        self.dim = dim
        self.calls: list[list[str]] = []

    def get_sentence_embedding_dimension(self) -> int:
        return self.dim

    def encode(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [[float(i), 0.5] for i, _ in enumerate(texts)]


@pytest.fixture
def stub_model(monkeypatch: pytest.MonkeyPatch) -> list[_RecordingModel]:
    created: list[_RecordingModel] = []

    def factory(_path: str) -> _RecordingModel:
        model = _RecordingModel()
        created.append(model)
        return model

    module = ModuleType("sentence_transformers")
    module.SentenceTransformer = factory  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", module)
    return created


def test_backend_dispatch_local_and_api_rollback() -> None:
    local = get_embedder(_settings())
    assert isinstance(local, LocalEmbedder)
    assert local.dim == 1024

    api = get_embedder(
        _settings(embed_backend="api", embed_api_url="https://fake/v1", embed_api_key="k")
    )
    assert isinstance(api, ApiEmbedder)

    with pytest.raises(UpstreamUnavailable, match="不支持"):
        get_embedder(_settings(embed_backend="bogus"))


def test_local_missing_path_fails_closed() -> None:
    with pytest.raises(UpstreamUnavailable, match="FDLEX_EMBED_LOCAL_PATH"):
        get_embedder(_settings(embed_local_path=None))


def test_local_missing_weights_dir_fails_closed(stub_model: list[_RecordingModel]) -> None:
    embedder = get_embedder(_settings(embed_local_path="/tmp/does-not-exist-lex-dist"))
    with pytest.raises(UpstreamUnavailable, match="权重目录不存在"):
        embedder.embed(["第一条"])
    assert stub_model == []


def test_local_dim_mismatch_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def factory(_path: str) -> _RecordingModel:
        return _RecordingModel(dim=768)

    module = ModuleType("sentence_transformers")
    module.SentenceTransformer = factory  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", module)

    embedder = get_embedder(_settings(embed_local_path=str(tmp_path)))
    with pytest.raises(UpstreamUnavailable, match="768.*1024"):
        embedder.embed(["第一条"])


def test_local_embed_passes_plain_text_without_instruction_prefix(
    tmp_path: Path, stub_model: list[_RecordingModel]
) -> None:
    embedder = get_embedder(_settings(embed_local_path=str(tmp_path)))
    texts = ["第二百零六条 借款人应当按照约定的期限返还借款。", "合同条款原文"]
    vectors = embedder.embed(texts)

    assert len(vectors) == 2
    assert vectors[0] == [0.0, 0.5]
    assert stub_model[0].calls == [texts]


def test_config_reads_local_path_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FDLEX_EMBED_LOCAL_PATH", "/bundle/weights/Qwen3-Embedding-0.6B")
    assert Settings.from_env().embed_local_path == "/bundle/weights/Qwen3-Embedding-0.6B"


def test_missing_dependency_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 模拟交付包未随包提供 sentence-transformers：必须如实报错，不回退云端。
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)
    embedder = get_embedder(_settings(embed_local_path=str(tmp_path)))
    with pytest.raises(UpstreamUnavailable, match="sentence-transformers"):
        embedder.embed(["第一条"])
