"""双模 Milvus 存储工厂与混合检索向量知识库测试。

默认全部离线确定性运行（隔离宿主机环境变量，在 tmp_path 下实跑本地 milvus-lite）；
外部 Milvus 在线集成测试标记 @pytest.mark.live 并受 LIVE_TEST_ENABLE_STORAGE=true 双重守卫。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import shutil
import uuid
import warnings
from pathlib import Path

import pytest
from langchain_core.documents import Document

from langchain_learning import (
    BilingualSparseEncoder,
    DeterministicEmbeddings,
    MilvusSearchHit,
    MilvusVectorKnowledgeBase,
    Settings,
    StorageConnectionError,
    get_reranker,
    get_settings,
    open_async_milvus_client,
    open_milvus_client,
    resolve_milvus_backend,
    resolve_milvus_collection_name,
)
from langchain_learning.redaction import REDACTED_SECRET

_MILVUS_ENV_VARS = (
    "DASHSCOPE_API_KEY",
    "RERANK_API_KEY",
    "RERANK_PROVIDER",
    "STORAGE_BACKEND_MODE",
    "STORAGE_LOCAL_DIR",
    "MILVUS_URI",
    "MILVUS_TOKEN",
    "MILVUS_DB_NAME",
    "MILVUS_COLLECTION_PREFIX",
    "LIVE_TEST_ENABLE_STORAGE",
    "REDACT_EXTRA_SECRETS",
)


@pytest.fixture(autouse=True)
def isolated_milvus_env(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """隔离宿主机 Milvus 相关环境变量（对 @pytest.mark.live 用例自动豁免）。"""
    if request.node.get_closest_marker("live") is not None:
        return
    for key in _MILVUS_ENV_VARS:
        monkeypatch.delenv(key, raising=False)


def test_resolve_milvus_backend_respects_env_contract(tmp_path: Path) -> None:
    """验证留空或仅空白 URI 回退本地 milvus-lite，auto+URI 选外部 milvus，local 强制回退。"""
    local_default = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path)
    assert resolve_milvus_backend(local_default) == "milvus_lite"

    blank_uri = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path, MILVUS_URI="   ")
    assert resolve_milvus_backend(blank_uri) == "milvus_lite"

    remote_auto = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="auto",
        STORAGE_LOCAL_DIR=tmp_path,
        MILVUS_URI="http://127.0.0.1:19530",
    )
    assert resolve_milvus_backend(remote_auto) == "milvus"

    remote_forced_local = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="local",
        STORAGE_LOCAL_DIR=tmp_path,
        MILVUS_URI="http://127.0.0.1:19530",
    )
    assert resolve_milvus_backend(remote_forced_local) == "milvus_lite"


def test_resolve_milvus_collection_name_enforces_prefix_and_identifier_rules() -> None:
    """验证集合名强制幂等加前缀并拦截非法标识符字符，防止跨库污染或注入。"""
    cfg = Settings(_env_file=None, MILVUS_COLLECTION_PREFIX="lc_learn_")
    assert (
        resolve_milvus_collection_name("lab08_api_docs", settings=cfg) == "lc_learn_lab08_api_docs"
    )
    # 已携带同前缀时保持幂等，不重复拼接
    assert (
        resolve_milvus_collection_name("lc_learn_lab08_api_docs", settings=cfg)
        == "lc_learn_lab08_api_docs"
    )

    custom_cfg = Settings(_env_file=None, MILVUS_COLLECTION_PREFIX="team_a_")
    assert resolve_milvus_collection_name("runbooks", settings=custom_cfg) == "team_a_runbooks"

    for invalid_name in ("", "   ", "lc_learn_", "bad-dash", "bad space", "drop;table", "lab.08"):
        with pytest.raises(ValueError, match="集合"):
            resolve_milvus_collection_name(invalid_name, settings=cfg)

    # 空前缀与非法前缀都必须被立即拦截，杜绝绕过前缀隔离
    for bad_prefix in ("", "   ", "1bad-"):
        bad_prefix_cfg = Settings(_env_file=None, MILVUS_COLLECTION_PREFIX=bad_prefix)
        with pytest.raises(ValueError, match="前缀"):
            resolve_milvus_collection_name("docs", settings=bad_prefix_cfg)


def test_open_milvus_client_local_lite_lifecycle_and_windows_lock_release(tmp_path: Path) -> None:
    """验证同步本地 milvus-lite 自动建目录落盘、正常读写且退出后彻底释放 Windows 文件锁。"""
    local_dir = tmp_path / "milvus_local"
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=local_dir)

    with open_milvus_client(settings=settings) as client:
        assert isinstance(client.list_collections(), list)

    assert (local_dir / "milvus.db").exists()
    # Windows 下若未显式 release_server，此处删除会立即抛出 PermissionError (WinError 32)
    shutil.rmtree(local_dir)
    assert not local_dir.exists()


async def test_open_async_milvus_client_local_lite_lifecycle_and_lock_release(
    tmp_path: Path,
) -> None:
    """验证异步本地 milvus-lite 支持 db_path 覆盖且退出后彻底释放文件锁。"""
    custom_dir = tmp_path / "async_milvus"
    db_file = custom_dir / "custom.db"
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path)

    async with open_async_milvus_client(settings=settings, db_path=db_file) as client:
        cols = await client.list_collections()
        assert isinstance(cols, list)

    assert db_file.exists()
    shutil.rmtree(custom_dir)
    assert not custom_dir.exists()


def test_local_mode_overrides_configured_milvus_uri(tmp_path: Path) -> None:
    """验证 STORAGE_BACKEND_MODE=local 忽略已配置外部 MILVUS_URI，强制走本地 milvus-lite。"""
    local_dir = tmp_path / "forced_local"
    settings = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="local",
        STORAGE_LOCAL_DIR=local_dir,
        MILVUS_URI="http://203.0.113.9:19530",
        MILVUS_TOKEN="root:mock-secret-should-be-ignored",
    )

    with open_milvus_client(settings=settings) as client:
        assert isinstance(client.list_collections(), list)

    shutil.rmtree(local_dir)


def test_external_milvus_fail_fast_with_redaction_sync(tmp_path: Path) -> None:
    """验证 auto 模式下不可达外部 MILVUS_URI 立即脱敏 Fail-Fast 且严禁泄露凭据或外部 IP。"""
    secret_pw = "mock-milvus-pass-999"
    token = f"root:{secret_pw}"
    external_ip = "203.0.113.9"

    # 1. 回环不可达端口快速拒绝
    unreachable_settings = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="auto",
        STORAGE_LOCAL_DIR=tmp_path,
        MILVUS_URI="http://127.0.0.1:1",
        MILVUS_TOKEN=token,
    )
    with (
        pytest.raises(StorageConnectionError) as exc_info,
        open_milvus_client(settings=unreachable_settings, timeout_seconds=1.5),
    ):
        pass
    msg = str(exc_info.value)
    assert exc_info.value.__cause__ is None
    assert secret_pw not in msg
    assert token not in msg

    # 2. 携带外部非回环 IP 与认证段的异常 URI，验证脱敏滤镜屏蔽 IP 与凭据
    bad_uri = f"http://root:{secret_pw}@{external_ip}:1"
    bad_settings = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="auto",
        STORAGE_LOCAL_DIR=tmp_path,
        MILVUS_URI=bad_uri,
        MILVUS_TOKEN=token,
    )
    with (
        pytest.raises(StorageConnectionError) as bad_exc,
        open_milvus_client(settings=bad_settings, timeout_seconds=1.5),
    ):
        pass
    bad_msg = str(bad_exc.value)
    assert bad_exc.value.__cause__ is None
    assert secret_pw not in bad_msg
    assert external_ip not in bad_msg
    assert REDACTED_SECRET in bad_msg or "<EXTERNAL_IP>" in bad_msg or "<EXTERNAL_HOST>" in bad_msg


async def test_external_milvus_fail_fast_with_redaction_async(tmp_path: Path) -> None:
    """验证异步外部 Milvus 不可达时同样立即经脱敏后抛出 StorageConnectionError。"""
    secret_pw = "mock-async-milvus-888"
    bad_settings = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="auto",
        STORAGE_LOCAL_DIR=tmp_path,
        MILVUS_URI=f"http://root:{secret_pw}@203.0.113.10:1",
        MILVUS_TOKEN=f"root:{secret_pw}",
    )
    with pytest.raises(StorageConnectionError) as exc_info:
        async with open_async_milvus_client(settings=bad_settings, timeout_seconds=1.5):
            pass
    msg = str(exc_info.value)
    assert exc_info.value.__cause__ is None
    assert secret_pw not in msg
    assert "203.0.113.10" not in msg


def test_user_exception_inside_milvus_context_propagates_and_releases_lock(tmp_path: Path) -> None:
    """验证业务异常原样透传不被误包为 StorageConnectionError，且本地文件锁仍被释放。"""
    local_dir = tmp_path / "err_release"
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=local_dir)

    with pytest.raises(KeyError, match="biz-boom"), open_milvus_client(settings=settings):
        raise KeyError("biz-boom")

    shutil.rmtree(local_dir)
    assert not local_dir.exists()


def test_bilingual_sparse_encoder_captures_identifiers_and_chinese_bigrams() -> None:
    """验证双语稀疏编码器对专有错误码、配置键与中文双字词保持确定性与词法保序，并兜底空白输入。"""
    encoder = BilingualSparseEncoder()
    v_target = encoder.encode_text("API v2 限流错误码 ERR_QUOTA_4291 需配合 X-Idempotency-Key 重试")
    v_query = encoder.encode_query("ERR_QUOTA_4291 限流重试")
    v_other = encoder.encode_text("数据库连接池健康检查配置指南")

    assert v_target == encoder.encode_text(
        "API v2 限流错误码 ERR_QUOTA_4291 需配合 X-Idempotency-Key 重试"
    )
    assert all(isinstance(k, int) and k >= 0 and v > 0 for k, v in v_target.items())

    def _dot(a: dict[int, float], b: dict[int, float]) -> float:
        return sum(val * b.get(key, 0.0) for key, val in a.items())

    assert _dot(v_query, v_target) > _dot(v_query, v_other)

    # 跨英文/标点分隔的汉字不应拼接出伪 bigram（例如 "甲,乙" 与 "甲乙" 特征集合不同）
    assert encoder.encode_text("甲,乙") != encoder.encode_text("甲乙")

    # 空白输入兜底非空稀疏向量，防止 Milvus 写入空字典报错
    empty_vec = encoder.encode_text("   \n\t  ")
    assert len(empty_vec) == 1
    assert next(iter(empty_vec.values())) > 0


def test_milvus_vector_knowledge_base_sync_upsert_filter_modes_and_rerank(tmp_path: Path) -> None:
    """验证同步向量知识库：前缀隔离、幂等 upsert、三模式检索、标量过滤与 BaseRetriever+精排衔接。"""
    local_dir = tmp_path / "kb_sync"
    settings = Settings(
        _env_file=None,
        STORAGE_LOCAL_DIR=local_dir,
        MILVUS_COLLECTION_PREFIX="lc_test_",
    )
    embeddings = DeterministicEmbeddings(dimensions=16)

    docs = [
        Document(
            page_content=(
                "API v2 限流错误码 ERR_QUOTA_4291 触发指数退避并需携带 X-Idempotency-Key。"
            ),
            metadata={"chunk_id": "v2-rate-1", "api_version": "v2", "doc_id": "gateway-v2"},
        ),
        Document(
            page_content="API v1 废弃错误码 ERR_QUOTA_4291 采用固定 5 秒重试，已下线。",
            metadata={"chunk_id": "v1-rate-1", "api_version": "v1", "doc_id": "gateway-v1"},
        ),
        Document(
            page_content="API v2 认证鉴权使用短期 OAuth2 Bearer 令牌与签名校验。",
            metadata={"chunk_id": "v2-auth-1", "api_version": "v2", "doc_id": "auth-v2"},
        ),
    ]

    with open_milvus_client(settings=settings) as client:
        kb = MilvusVectorKnowledgeBase(
            client,
            collection_name="api_specs",
            embeddings=embeddings,
            settings=settings,
        )
        assert kb.collection_name == "lc_test_api_specs"

        # 幂等建表与幂等 upsert（重复写入同 chunk_id 应覆写更新而非重复堆积）
        kb.ensure_collection()
        kb.ensure_collection()
        ids_first = kb.upsert_documents(docs)
        assert ids_first == ["v2-rate-1", "v1-rate-1", "v2-auth-1"]

        updated_doc = Document(
            page_content=(
                "API v2 限流错误码 ERR_QUOTA_4291 触发指数退避（最大 3 次）"
                "并携带 X-Idempotency-Key。"
            ),
            metadata={"chunk_id": "v2-rate-1", "api_version": "v2", "doc_id": "gateway-v2"},
        )
        kb.upsert_documents([updated_doc])

        # 三模式检索 + 标量过滤：强制屏蔽 v1 废弃条款
        for mode in ("dense", "sparse", "hybrid"):
            hits = kb.search(
                "ERR_QUOTA_4291 指数退避",
                mode=mode,  # type: ignore[arg-type]
                top_k=5,
                expr='api_version == "v2"',
            )
            # sparse 倒排索引仅返回存在词法重叠的文档（v2-auth-1 零重叠不召回），
            # dense/hybrid 返回全部 2 条 v2
            expected_count = 1 if mode == "sparse" else 2
            assert len(hits) == expected_count
            assert all(isinstance(h, MilvusSearchHit) for h in hits)
            assert all(h.metadata["api_version"] == "v2" for h in hits)
            assert all(h.mode == mode for h in hits)
            assert hits[0].chunk_id == "v2-rate-1"

        hybrid_hits = kb.search(
            "ERR_QUOTA_4291 X-Idempotency-Key",
            mode="hybrid",
            top_k=2,
            expr='api_version == "v2"',
        )
        assert hybrid_hits[0].chunk_id == "v2-rate-1"
        assert "最大 3 次" in hybrid_hits[0].text

        # 非法 candidate_k 必须被立即校验拦截
        with pytest.raises(ValueError, match="candidate_k"):
            kb.search("ERR_QUOTA_4291", mode="hybrid", top_k=2, candidate_k=0)

        # BaseRetriever 适配并直连模型工厂 get_reranker()（离线 auto 降级为本地词法重排）
        retriever = kb.as_retriever(mode="hybrid", top_k=3, expr='api_version == "v2"')
        retrieved_docs = retriever.invoke("ERR_QUOTA_4291 指数退避")
        assert len(retrieved_docs) == 2
        assert retrieved_docs[0].metadata["chunk_id"] == "v2-rate-1"
        assert retrieved_docs[0].metadata["retrieval_mode"] == "hybrid"
        assert isinstance(retrieved_docs[0].metadata["retrieval_score"], float)

        reranker = get_reranker(top_n=1, settings=settings)
        reranked = reranker.compress_documents(
            retrieved_docs,
            "ERR_QUOTA_4291 指数退避",
        )
        assert len(reranked) == 1
        assert reranked[0].metadata["chunk_id"] == "v2-rate-1"
        assert reranked[0].metadata["rerank_backend"] == "local-lexical"

        kb.drop_collection()
        assert not client.has_collection(kb.collection_name)

    shutil.rmtree(local_dir)
    assert not local_dir.exists()


async def test_milvus_vector_knowledge_base_async_roundtrip_and_retriever(tmp_path: Path) -> None:
    """验证异步向量知识库完整闭环（aensure / aupsert / asearch / ainvoke / adrop）。"""
    local_dir = tmp_path / "kb_async"
    settings = Settings(
        _env_file=None,
        STORAGE_LOCAL_DIR=local_dir,
        MILVUS_COLLECTION_PREFIX="lc_async_",
    )
    embeddings = DeterministicEmbeddings(dimensions=16)

    docs = [
        Document(
            page_content="支付网关超时故障须先核对熔断阈值并执行流量切回。",
            metadata={"chunk_id": "rb-pay-1", "category": "incident"},
        ),
        Document(
            page_content="个人信息导出必须经过脱敏审计审批流程。",
            metadata={"chunk_id": "rb-comp-1", "category": "compliance"},
        ),
    ]

    async with open_async_milvus_client(settings=settings) as client:
        kb = MilvusVectorKnowledgeBase(
            client,
            collection_name="runbooks",
            embeddings=embeddings,
            settings=settings,
        )
        await kb.aensure_collection()
        ids = await kb.aupsert_documents(docs)
        assert ids == ["rb-pay-1", "rb-comp-1"]

        for mode in ("dense", "sparse", "hybrid"):
            hits = await kb.asearch(
                "支付网关超时熔断",
                mode=mode,  # type: ignore[arg-type]
                top_k=2,
                expr='category == "incident"',
            )
            assert len(hits) == 1
            assert hits[0].chunk_id == "rb-pay-1"
            assert hits[0].mode == mode

        retriever = kb.as_retriever(mode="hybrid", top_k=2, expr='category == "incident"')
        retrieved = await retriever.ainvoke("支付网关超时熔断")
        assert len(retrieved) == 1
        assert retrieved[0].metadata["chunk_id"] == "rb-pay-1"

        await kb.adrop_collection()
        assert not await client.has_collection(kb.collection_name)

    shutil.rmtree(local_dir)
    assert not local_dir.exists()


def test_langchain_mcp_extra_is_importable_from_shared_dependencies() -> None:
    """验证公共底座包已引入 langchain[mcp]>=1.7.0 与 fastmcp，可稳定导入 MCPAdapter。"""
    import fastmcp
    from langchain_core._api import LangChainBetaWarning

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=LangChainBetaWarning)
        from langchain.mcp import MCPAdapter, MCPToolArtifact

    assert MCPAdapter is not None
    assert MCPToolArtifact is not None
    assert fastmcp.__version__


@pytest.mark.live
async def test_live_external_milvus_hybrid_search_sync_and_async() -> None:
    """真网验证外部 Milvus 同步/异步混合检索与前缀临时集合清理（受双重开关守卫）。"""
    cfg = get_settings()
    if not cfg.live_test_enable_storage or resolve_milvus_backend(cfg) != "milvus":
        pytest.skip("需要同时开启 LIVE_TEST_ENABLE_STORAGE=true 且配置 MILVUS_URI。")

    suffix = f"live_milvus_smoke_{uuid.uuid4().hex[:8]}"
    embeddings = DeterministicEmbeddings(dimensions=16)
    docs = [
        Document(
            page_content="API v2 限流错误码 ERR_QUOTA_4291 触发退避重试。",
            metadata={"chunk_id": "live-v2-1", "api_version": "v2"},
        ),
        Document(
            page_content="API v1 废弃错误码 ERR_QUOTA_4291 已下线。",
            metadata={"chunk_id": "live-v1-1", "api_version": "v1"},
        ),
    ]

    with open_milvus_client(settings=cfg) as client:
        kb = MilvusVectorKnowledgeBase(
            client,
            collection_name=suffix,
            embeddings=embeddings,
            settings=cfg,
        )
        try:
            kb.ensure_collection(drop_old=True)
            kb.upsert_documents(docs)
            sync_hits = kb.search(
                "ERR_QUOTA_4291 退避重试",
                mode="hybrid",
                top_k=2,
                expr='api_version == "v2"',
            )
            assert len(sync_hits) == 1
            assert sync_hits[0].chunk_id == "live-v2-1"

            async with open_async_milvus_client(settings=cfg) as async_client:
                async_kb = MilvusVectorKnowledgeBase(
                    async_client,
                    collection_name=suffix,
                    embeddings=embeddings,
                    settings=cfg,
                )
                async_hits = await async_kb.asearch(
                    "ERR_QUOTA_4291 退避重试",
                    mode="hybrid",
                    top_k=2,
                    expr='api_version == "v2"',
                )
                assert len(async_hits) == 1
                assert async_hits[0].chunk_id == "live-v2-1"
        finally:
            kb.drop_collection()
