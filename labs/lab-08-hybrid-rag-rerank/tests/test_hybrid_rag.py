"""Lab 08 多版本 API 混合检索与二阶段精排离线/真网双层测试。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from langchain_core.embeddings import Embeddings

from lab_08_hybrid_rag_rerank import (
    HybridRAGAnswer,
    HybridRAGResult,
    compare_retrieval_modes,
    index_api_knowledge_base,
    load_and_split_api_docs,
    run_hybrid_rag,
)
from langchain_learning import (
    BilingualSparseEncoder,
    DeterministicEmbeddings,
    LocalLexicalReranker,
    MilvusVectorKnowledgeBase,
    ScriptedToolChatModel,
    Settings,
    get_settings,
    open_milvus_client,
)

_ENV_KEYS = (
    "DASHSCOPE_API_KEY",
    "LLM_API_KEY",
    "OPENAI_API_KEY",
    "EMBEDDING_API_KEY",
    "RERANK_API_KEY",
    "RERANK_PROVIDER",
    "STORAGE_BACKEND_MODE",
    "STORAGE_LOCAL_DIR",
    "MILVUS_URI",
    "MILVUS_TOKEN",
    "MILVUS_COLLECTION_PREFIX",
)


@pytest.fixture(autouse=True)
def isolated_env(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """离线测试隔离宿主机环境变量；@pytest.mark.live 用例自动豁免。"""
    if request.node.get_closest_marker("live") is not None:
        return
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


class _DenseBlindToErrorCodesEmbeddings(Embeddings):
    """刻意对专有错误码不敏感、仅偏向通用词的确定性伪向量，用于确定性实证混合 RRF 召回增益。"""

    dimensions = 8

    def embed_query(self, text: str) -> list[float]:
        # 查询倾向通用网关/可观测/分页语义，故意不突出 ERR_IDEMPOTENCY_4092 冲突条款
        return [1.0, 0.2, 0.1, 0.0, 0.0, 0.0, 0.0, 0.0]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            if "ERR_IDEMPOTENCY_4092" in text:
                # 模拟纯稠密语义下专有错误码条款排名靠后
                vectors.append([0.1, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0])
            elif "游标分页" in text or "可观测" in text or "认证鉴权" in text:
                vectors.append([0.98, 0.2, 0.05, 0.0, 0.0, 0.0, 0.0, 0.0])
            else:
                vectors.append([0.7, 0.2, 0.1, 0.1, 0.0, 0.0, 0.0, 0.0])
        return vectors


def test_index_api_knowledge_base_splits_markdown_with_metadata_and_idempotent_upsert(
    tmp_path: Path,
) -> None:
    """验证两段式 Markdown 切分保留完整结构化元数据，且重复入库保持幂等零重复。"""
    chunks = load_and_split_api_docs()
    assert len(chunks) >= 12
    versions = {c.metadata["api_version"] for c in chunks}
    assert versions == {"v1", "v2"}

    for chunk in chunks:
        for key in ("chunk_id", "doc_id", "api_version", "category", "section", "source"):
            assert chunk.metadata.get(key), f"缺少必要元数据字段: {key}"

    local_dir = tmp_path / "lab08_index"
    settings = Settings(
        _env_file=None,
        STORAGE_LOCAL_DIR=local_dir,
        MILVUS_COLLECTION_PREFIX="lc_lab08_",
    )
    embeddings = DeterministicEmbeddings(dimensions=16)

    with open_milvus_client(settings=settings) as client:
        kb = MilvusVectorKnowledgeBase(
            client,
            collection_name="api_specs",
            embeddings=embeddings,
            settings=settings,
        )
        first_ids = index_api_knowledge_base(kb, drop_old=True)
        second_ids = index_api_knowledge_base(kb, drop_old=False)
        assert first_ids == second_ids
        assert len(first_ids) == len(chunks)

        # 验证重复入库后相同过滤条件不产生重复行
        v1_hits = kb.search("ERR_QUOTA_4291", mode="dense", top_k=50, expr='api_version == "v1"')
        expected_v1 = sum(1 for c in chunks if c.metadata["api_version"] == "v1")
        assert len(v1_hits) == expected_v1

    shutil.rmtree(local_dir)


def test_version_filter_eliminates_v1_deprecated_clauses(tmp_path: Path) -> None:
    """验证 api_version == 'v2' 标量过滤彻底屏蔽 v1 废弃限流条款，无过滤时会暴露 v1 污染。"""
    local_dir = tmp_path / "lab08_filter"
    settings = Settings(
        _env_file=None,
        STORAGE_LOCAL_DIR=local_dir,
        MILVUS_COLLECTION_PREFIX="lc_lab08_",
    )
    embeddings = DeterministicEmbeddings(dimensions=64)
    query = "收到限流错误码 ERR_QUOTA_4291 后客户端应该按什么策略重试？"

    with open_milvus_client(settings=settings) as client:
        kb = MilvusVectorKnowledgeBase(
            client,
            collection_name="version_filter",
            embeddings=embeddings,
            sparse_encoder=BilingualSparseEncoder(identifier_boost=3.5),
            settings=settings,
        )
        index_api_knowledge_base(kb, drop_old=True)

        unfiltered = compare_retrieval_modes(kb, query=query, api_version=None, top_k=8)
        assert any(h.metadata["api_version"] == "v1" for h in unfiltered.hybrid_hits)

        filtered = compare_retrieval_modes(kb, query=query, api_version="v2", top_k=8)
        assert filtered.filter_expr == 'api_version == "v2"'
        assert filtered.hybrid_hits
        assert all(h.metadata["api_version"] == "v2" for h in filtered.dense_hits)
        assert all(h.metadata["api_version"] == "v2" for h in filtered.sparse_hits)
        assert all(h.metadata["api_version"] == "v2" for h in filtered.hybrid_hits)
        assert any("指数退避" in h.text for h in filtered.sparse_hits[:3])
        assert any("指数退避" in h.text for h in filtered.hybrid_hits)

    shutil.rmtree(local_dir)


def test_hybrid_rrf_boosts_error_code_and_reranker_produces_grounded_citations(
    tmp_path: Path,
) -> None:
    """验证混合 RRF 相比纯稠密显著拉升专有错误码召回位次，二阶段精排记录位次跃迁并产出溯源回答。"""
    local_dir = tmp_path / "lab08_compare"
    settings = Settings(
        _env_file=None,
        STORAGE_LOCAL_DIR=local_dir,
        MILVUS_COLLECTION_PREFIX="lc_lab08_",
    )
    query = "如何排查 ERR_IDEMPOTENCY_4092 冲突并规范使用 X-Idempotency-Key？"
    expected_answer = HybridRAGAnswer(
        summary=(
            "API v2 写接口强制携带 X-Idempotency-Key（默认缓存 24 小时并记录 SHA-256 指纹）；"
            "若同键但请求体参数被修改，服务端返回 HTTP 409 与 ERR_IDEMPOTENCY_4092，"
            "需排查网关日志 idempotency_fingerprint_mismatch "
            "[idempotency-spec-v2#ERR_IDEMPOTENCY_4092 冲突错误码与排查]。"
        ),
        citations=[
            "idempotency-spec-v2#ERR_IDEMPOTENCY_4092 冲突错误码与排查",
            "idempotency-spec-v2#X-Idempotency-Key 请求头契约",
        ],
        api_version="v2",
    )
    fake_model = ScriptedToolChatModel.from_messages([], structured_responses=[expected_answer])

    result = run_hybrid_rag(
        query=query,
        api_version="v2",
        coarse_top_k=8,
        rerank_top_n=3,
        settings=settings,
        embeddings=_DenseBlindToErrorCodesEmbeddings(),
        model=fake_model,
        collection_name="compare_demo",
    )

    assert isinstance(result, HybridRAGResult)
    # 确认在纯稠密排名靠后的 ERR_IDEMPOTENCY_4092 条款被混合 RRF 拉回前排
    target_doc_id = "idempotency-spec-v2"
    dense_rank = next(
        (
            idx + 1
            for idx, h in enumerate(result.comparison.dense_hits)
            if "ERR_IDEMPOTENCY_4092" in h.text
        ),
        99,
    )
    hybrid_rank = next(
        (
            idx + 1
            for idx, h in enumerate(result.comparison.hybrid_hits)
            if "ERR_IDEMPOTENCY_4092" in h.text
        ),
        99,
    )
    assert hybrid_rank < dense_rank
    assert hybrid_rank <= 8

    # 确认二阶段精排将混合粗排中靠后的目标条款跃升至首位（rank_delta > 0）且全部保留 v2 元数据
    assert len(result.rerank_shifts) == 3
    assert result.rerank_backend == "local-lexical"
    assert result.rerank_shifts[0].doc_id == target_doc_id
    assert result.rerank_shifts[0].rank_delta > 0
    assert all(shift.coarse_rank >= 1 and shift.rerank_rank >= 1 for shift in result.rerank_shifts)
    assert all(
        shift.rank_delta == shift.coarse_rank - shift.rerank_rank for shift in result.rerank_shifts
    )

    # 确认结构化回答携带 [doc_id#section] 溯源引用
    assert result.answer.api_version == "v2"
    assert any("idempotency-spec-v2#" in c for c in result.answer.citations)
    assert "[idempotency-spec-v2#" in result.answer.summary

    shutil.rmtree(local_dir)


def test_custom_reranker_injection_and_empty_retrieval_short_circuits_llm(
    tmp_path: Path,
) -> None:
    """验证支持显式注入自定义重排器，且无匹配版本命中时安全短路不调用对话模型。"""
    local_dir = tmp_path / "lab08_edge"
    settings = Settings(
        _env_file=None,
        STORAGE_LOCAL_DIR=local_dir,
        MILVUS_COLLECTION_PREFIX="lc_lab08_",
    )
    # 1. 验证显式注入 reranker(top_n=2) 生效
    canned = HybridRAGAnswer(
        summary="采用游标分页 cursor_token [pagination-errors-v2#游标分页契约]。",
        citations=["pagination-errors-v2#游标分页契约"],
        api_version="v2",
    )
    injected_result = run_hybrid_rag(
        query="游标分页 ERR_CURSOR_4007 如何处理？",
        api_version="v2",
        coarse_top_k=6,
        rerank_top_n=3,
        settings=settings,
        embeddings=DeterministicEmbeddings(dimensions=32),
        reranker=LocalLexicalReranker(top_n=2),
        model=ScriptedToolChatModel.from_messages([], structured_responses=[canned]),
        collection_name="edge_demo",
    )
    assert len(injected_result.rerank_shifts) == 2

    # 2. 验证空召回（过滤不存在的 v99）直接安全短路，预设抛异常的模型绝不被调用
    exploding_model = ScriptedToolChatModel.from_messages([RuntimeError("不应调用模型")])
    empty_result = run_hybrid_rag(
        query="不存在版本的规范",
        api_version="v99",
        settings=settings,
        embeddings=DeterministicEmbeddings(dimensions=32),
        model=exploding_model,
        collection_name="edge_demo",
    )
    assert empty_result.rerank_shifts == []
    assert empty_result.rerank_backend == "none"
    assert empty_result.answer.citations == []
    assert "未检索到" in empty_result.answer.summary
    assert len(exploding_model.invocations) == 0

    shutil.rmtree(local_dir)


@pytest.mark.live
def test_live_dashscope_hybrid_rag_rerank_end_to_end(tmp_path: Path) -> None:
    """真网验证阿里云百炼 text-embedding-v4 + gte-rerank-v2 + qwen3.8-flash 混合精排闭环。"""
    base_cfg = get_settings()
    if not base_cfg.resolve_llm_api_key():
        pytest.skip("需要配置 DASHSCOPE_API_KEY 或 LLM_API_KEY 运行真网冒烟测试。")

    local_cfg = base_cfg.model_copy(
        update={
            "storage_backend_mode": "local",
            "storage_local_dir": tmp_path / "live_lab08",
        }
    )
    result = run_hybrid_rag(
        query="API v2 收到限流错误码 ERR_QUOTA_4291 应该怎么重试？写接口要注意什么？",
        api_version="v2",
        coarse_top_k=6,
        rerank_top_n=3,
        settings=local_cfg,
        collection_name="live_lab08_smoke",
    )
    assert result.rerank_shifts
    if base_cfg.resolve_rerank_backend() == "dashscope":
        assert result.rerank_backend.startswith("dashscope:")
    assert all(s.api_version == "v2" for s in result.rerank_shifts)
    assert result.answer.citations
    assert "退避" in result.answer.summary or "Retry-After" in result.answer.summary
    shutil.rmtree(tmp_path / "live_lab08")
