"""查询嵌入后端。

law_chunks_v2 用 Qwen/Qwen3-Embedding-0.6B（1024 维）建库，查询必须同模型，
否则相似度静默劣化。两种后端：

- ``api``：外部 SiliconFlow 兼容端点（开发期默认）；
- ``local``：交付包内的本地权重目录（lex-private-distribution-full task 2.1），
  plain chunk text 直入、不附加指令前缀，与归档 flk-incremental-embed D1
  实测的建库口径一致。

本地后端按需导入 sentence-transformers，未安装依赖或缺权重目录时如实失败，
绝不静默回退到云端 API（离线环境回退会掩盖私有化能力缺失）。
"""

from __future__ import annotations

from pathlib import Path

import httpx

from .config import Settings
from .errors import UpstreamUnavailable


class ApiEmbedder:
    def __init__(self, url: str, api_key: str, model: str, dim: int) -> None:
        self._url = url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self.dim = dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        resp = httpx.post(
            f"{self._url}/embeddings",
            headers={"Authorization": f"Bearer {self._api_key}"},
            json={"model": self._model, "input": texts},
            timeout=30,
        )
        resp.raise_for_status()
        data = sorted(resp.json()["data"], key=lambda d: d["index"])
        return [d["embedding"] for d in data]


class LocalEmbedder:
    """交付包内 Qwen3-Embedding-0.6B 权重目录的查询后端。

    ``model_path`` 是权重目录（随 bundle 落客户机房），不做任何网络请求。
    维度在加载时核对：与现役法律库建库维度（默认 1024）不符即拒绝，
    避免向量空间错配导致检索静默劣化。
    """

    def __init__(self, model_path: str, dim: int) -> None:
        self._path = Path(model_path)
        self.dim = dim
        self._model: object | None = None

    def _load(self) -> object:
        if self._model is None:
            if not self._path.is_dir():
                raise UpstreamUnavailable(
                    f"本地 embedding 权重目录不存在：{self._path}；"
                    "请确认交付包已落地 weights/Qwen3-Embedding-0.6B（task 2.1）"
                )
            try:
                from sentence_transformers import SentenceTransformer
            except ImportError as exc:
                raise UpstreamUnavailable(
                    "本地 embedding 需要 sentence-transformers；"
                    "交付包应随包提供该依赖，或切换 FDLEX_EMBED_BACKEND=api（需外网）"
                ) from exc
            model = SentenceTransformer(str(self._path))
            actual = model.get_sentence_embedding_dimension()
            if actual != self.dim:
                raise UpstreamUnavailable(
                    f"本地 embedding 维度 {actual} 与现役法律库 {self.dim} 不符；"
                    "须用 Qwen3-Embedding-0.6B 同模型同口径（flk-incremental-embed D1）"
                )
            self._model = model
        return self._model

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = self._load().encode(list(texts))
        return [[float(value) for value in vector] for vector in vectors]


def get_embedder(settings: Settings) -> ApiEmbedder | LocalEmbedder:
    if settings.embed_backend == "api":
        if not (settings.embed_api_url and settings.embed_api_key):
            raise UpstreamUnavailable("未配置 Embedding API：缺少 FDLEX_EMBED_API_URL / FDLEX_EMBED_API_KEY")
        return ApiEmbedder(
            settings.embed_api_url,
            settings.embed_api_key,
            settings.embed_model,
            settings.embed_dim,
        )
    if settings.embed_backend == "local":
        if not settings.embed_local_path:
            raise UpstreamUnavailable(
                "未配置本地 embedding 权重：缺少 FDLEX_EMBED_LOCAL_PATH（task 2.1）"
            )
        return LocalEmbedder(settings.embed_local_path, settings.embed_dim)
    raise UpstreamUnavailable(
        f"FDLEX_EMBED_BACKEND={settings.embed_backend!r} 不支持（可选 api|local）"
    )
