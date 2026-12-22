"""模型工厂、自封装重排器与离线测试替身的单元测试。

@author Ateng
@since 2026-12-18
"""

from __future__ import annotations

import pytest
from langchain_core.documents import Document
from langchain_core.messages import AIMessage
from langchain_openai import ChatOpenAI, OpenAIEmbeddings

from langchain_learning.config import Settings
from langchain_learning.models import (
    DashScopeV2Reranker,
    LocalLexicalReranker,
    get_chat_model,
    get_embeddings,
    get_reranker,
)
from langchain_learning.testing import DeterministicEmbeddings, ScriptedToolChatModel

_ENV_KEYS = (
    "DASHSCOPE_API_KEY",
    "LLM_API_KEY",
    "OPENAI_API_KEY",
    "LLM_BASE_URL",
    "LLM_FAST_MODEL",
    "LLM_SMART_MODEL",
    "LLM_VENDOR_HINT",
    "EMBEDDING_BASE_URL",
    "EMBEDDING_API_KEY",
    "RERANK_PROVIDER",
    "RERANK_API_KEY",
)


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """隔离宿主机环境变量确保离线单测 100% 确定一致。"""
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_chat_model_dashscope_tiers_and_thinking_isolation() -> None:
    """验证百炼端点正确切换 fast/smart 档位并仅对百炼注入 enable_thinking。"""
    ds_settings = Settings(_env_file=None, DASHSCOPE_API_KEY="mock-ds-token")
    fast_model = get_chat_model("fast", thinking=False, settings=ds_settings)
    smart_model = get_chat_model("smart", thinking=True, settings=ds_settings)

    assert isinstance(fast_model, ChatOpenAI)
    assert isinstance(smart_model, ChatOpenAI)
    assert fast_model.model_name == "qwen3.8-flash"
    assert fast_model.extra_body == {"enable_thinking": False}
    assert smart_model.model_name == "qwen4-max"
    assert smart_model.extra_body == {"enable_thinking": True}

    # 非百炼端点在默认 thinking=False 时严禁注入非标 enable_thinking 字段
    compat_settings = Settings(
        _env_file=None,
        LLM_API_KEY="mock-openai-token",
        LLM_BASE_URL="https://api.example.com/v1",
    )
    compat_model = get_chat_model("fast", settings=compat_settings)
    assert isinstance(compat_model, ChatOpenAI)
    assert not compat_model.extra_body


def test_chat_model_missing_key_fails_fast_except_ollama() -> None:
    """验证云端端点缺密钥立即 Fail-Fast，而本地 Ollama 允许免密启动。"""
    empty = Settings(_env_file=None)
    with pytest.raises(ValueError, match="DASHSCOPE_API_KEY"):
        get_chat_model(settings=empty)

    ollama_settings = Settings(
        _env_file=None,
        LLM_BASE_URL="http://127.0.0.1:11434/v1",
    )
    ollama_model = get_chat_model(settings=ollama_settings)
    assert isinstance(ollama_model, ChatOpenAI)


def test_embeddings_sets_dashscope_safe_defaults() -> None:
    """验证向量模型默认关闭 tiktoken 预分词并限制单批 chunk_size=10。"""
    settings = Settings(_env_file=None, DASHSCOPE_API_KEY="mock-ds-token")
    emb = get_embeddings(settings=settings)

    assert isinstance(emb, OpenAIEmbeddings)
    assert emb.model == "text-embedding-v4"
    assert emb.check_embedding_ctx_length is False
    assert emb.chunk_size == 10
    assert emb.dimensions == 1024


def test_reranker_switches_between_local_fallback_and_dashscope_v2() -> None:
    """验证重排器在无密钥时降级为本地词法重排，有密钥时启用自封装 DashScope v2。"""
    no_key = Settings(_env_file=None)
    local_reranker = get_reranker(top_n=2, settings=no_key)
    assert isinstance(local_reranker, LocalLexicalReranker)

    docs = [
        Document(page_content="前端 CSS 暗黑主题变量说明"),
        Document(page_content="支付网关连接池耗尽导致 P99 飙升的回滚 Runbook"),
        Document(page_content="连接池监控指标告警阈值规范"),
    ]
    ranked = local_reranker.compress_documents(docs, query="支付网关连接池回滚")
    assert len(ranked) == 2
    assert "支付网关" in ranked[0].page_content
    assert ranked[0].metadata["rerank_backend"] == "local-lexical"

    with_key = Settings(_env_file=None, DASHSCOPE_API_KEY="mock-ds-token")
    ds_reranker = get_reranker(top_n=3, settings=with_key)
    assert isinstance(ds_reranker, DashScopeV2Reranker)
    assert ds_reranker.model == "gte-rerank-v2"


def test_offline_test_doubles_work_deterministically() -> None:
    """验证脚本化模型替身与确定性伪向量替身均离线稳定工作。"""
    fake_model = ScriptedToolChatModel.from_messages([AIMessage(content="ok")])
    bound = fake_model.bind_tools([{"name": "demo_tool"}])
    reply = bound.invoke("hello")

    assert reply.content == "ok"
    assert len(fake_model.invocations) == 1

    emb = DeterministicEmbeddings(dimensions=8)
    v1 = emb.embed_query("LangGraph")
    v2 = emb.embed_query("LangGraph")
    assert len(v1) == 8
    assert v1 == v2


def test_scripted_model_supports_exception_injection_and_records_invocations() -> None:
    """验证离线测试替身在预设序列中混入异常时先记录调用历史再抛出，并在后续调用继续消费。"""
    fake_model = ScriptedToolChatModel.from_messages(
        [
            TimeoutError("simulated upstream timeout"),
            AIMessage(content="recovered-response"),
        ]
    )
    bound = fake_model.bind_tools([{"name": "verify_risk_policy"}])

    with pytest.raises(TimeoutError, match="simulated upstream timeout"):
        bound.invoke("first attempt")

    assert len(fake_model.invocations) == 1

    reply = bound.invoke("second attempt")
    assert reply.content == "recovered-response"
    assert len(fake_model.invocations) == 2


def test_scripted_model_streams_incremental_chunks_and_preserves_metadata() -> None:
    """验证配置 stream_chunk_size 后同步 stream 逐块产出文本并保留工具调用与用量元数据。"""
    fake_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="诊断根因完成！",
                tool_calls=[
                    {
                        "name": "query_logs",
                        "args": {"service": "checkout"},
                        "id": "call_1",
                        "type": "tool_call",
                    }
                ],
                usage_metadata={
                    "input_tokens": 12,
                    "output_tokens": 7,
                    "total_tokens": 19,
                },
            ),
            RuntimeError("stream interrupted"),
        ],
        stream_chunk_size=3,
    )
    bound = fake_model.bind_tools([{"name": "query_logs"}])

    chunks = list(bound.stream("排查延迟飙升"))
    assert len(chunks) == 3
    assert [chunk.content for chunk in chunks] == ["诊断根", "因完成", "！"]

    merged = chunks[0]
    for chunk in chunks[1:]:
        merged = merged + chunk
    assert merged.content == "诊断根因完成！"
    assert merged.tool_calls == [
        {
            "name": "query_logs",
            "args": {"service": "checkout"},
            "id": "call_1",
            "type": "tool_call",
        }
    ]
    assert merged.usage_metadata == {
        "input_tokens": 12,
        "output_tokens": 7,
        "total_tokens": 19,
    }
    assert len(fake_model.invocations) == 1

    with pytest.raises(RuntimeError, match="stream interrupted"):
        list(bound.stream("第二次调用触发异常"))
    assert len(fake_model.invocations) == 2


def test_scripted_model_default_stream_is_single_chunk_and_rejects_non_positive_chunk_size() -> (
    None
):
    """验证默认 stream_chunk_size=None 保持单块向后兼容，非法分块大小立即报错。"""
    default_model = ScriptedToolChatModel.from_messages([AIMessage(content="single-block")])
    chunks = list(default_model.stream("ping"))
    assert len(chunks) == 1
    assert chunks[0].content == "single-block"

    with pytest.raises(ValueError, match="stream_chunk_size"):
        ScriptedToolChatModel.from_messages(
            [AIMessage(content="x")],
            stream_chunk_size=0,
        )


async def test_scripted_model_astreams_incremental_chunks_and_raises_injected_error() -> None:
    """验证异步 astream 按分块切片输出并在异常项上先留痕再抛出。"""
    fake_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="ABCDEFGH",
                tool_calls=[
                    {
                        "name": "fetch_metrics",
                        "args": {"window": "5m"},
                        "id": "call_async_1",
                        "type": "tool_call",
                    }
                ],
            ),
            TimeoutError("async stream timeout"),
        ],
        stream_chunk_size=3,
    )
    bound = fake_model.bind_tools([{"name": "fetch_metrics"}])

    chunks = [chunk async for chunk in bound.astream("异步排障")]
    assert [chunk.content for chunk in chunks] == ["ABC", "DEF", "GH"]

    merged = chunks[0]
    for chunk in chunks[1:]:
        merged = merged + chunk
    assert merged.content == "ABCDEFGH"
    assert merged.tool_calls[0]["name"] == "fetch_metrics"
    assert merged.tool_calls[0]["args"] == {"window": "5m"}
    assert len(fake_model.invocations) == 1

    with pytest.raises(TimeoutError, match="async stream timeout"):
        _ = [chunk async for chunk in bound.astream("第二次触发异常")]
    assert len(fake_model.invocations) == 2


def test_scripted_model_emits_incremental_chunks_in_langgraph_messages_stream() -> None:
    """验证节点内调用 invoke 时，LangGraph stream_mode='messages' 可自动捕获增量分块。"""
    from langgraph.graph import START, MessagesState, StateGraph

    fake_model = ScriptedToolChatModel.from_messages(
        [AIMessage(content="根因：连接池耗尽")],
        stream_chunk_size=3,
    )

    def _diagnose(state: MessagesState) -> dict[str, list[AIMessage]]:
        return {"messages": [fake_model.invoke(state["messages"])]}

    graph = (
        StateGraph(MessagesState)
        .add_node("diagnose", _diagnose)
        .add_edge(START, "diagnose")
        .compile()
    )
    token_pieces = [
        chunk.content
        for chunk, _meta in graph.stream(
            {"messages": [("user", "排查超时")]},
            stream_mode="messages",
        )
    ]
    assert token_pieces == ["根因：", "连接池", "耗尽"]
