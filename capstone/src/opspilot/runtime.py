"""OpsPilot 统一异步运行时自举容器与底座端到端探活闭环。

遵循 ADR-0001 至 ADR-0005 契约：
- 通过单一 `open_opspilot_runtime(...)` 异步上下文管理器闭环托管：
  1. 双模 Checkpointer / Memory Store / Redis 8 缓存限流 / Milvus 向量知识库；
  2. 共享 WAL SQLite 运行态与双传输 FastMCP（默认自动拉起本地回环 Streamable HTTP
     `telemetry-mcp` 并经 `MCPConfig` + `Path(...)` 启动 `changeops-mcp`，同时支持覆写外部 URL）；
- 退出时按序优雅回收 Uvicorn、子进程、Milvus Lite Windows 文件锁与全部数据库连接。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
import sys
import warnings
from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastmcp.mcp_config import MCPConfig
from langchain_core._api import LangChainBetaWarning
from langchain_core.documents import BaseDocumentCompressor
from langchain_core.embeddings import Embeddings
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, ToolException
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.store.base import BaseStore

from langchain_learning import (
    AsyncCacheBackend,
    BilingualSparseEncoder,
    MilvusVectorKnowledgeBase,
    ObservabilitySession,
    Settings,
    get_embeddings,
    get_reranker,
    get_settings,
    open_async_cache_backend,
    open_async_checkpointer,
    open_async_milvus_client,
    open_async_store,
    open_observability,
    resolve_cache_backend,
    resolve_milvus_backend,
    resolve_storage_backend,
)
from opspilot.changeops_mcp import CHANGEOPS_STDIO_SCRIPT
from opspilot.knowledge import (
    DEFAULT_COLLECTION_NAME,
    DEFAULT_IDENTIFIER_BOOST,
    DEFAULT_KNOWLEDGE_DIR,
    asearch_ops_knowledge_base,
    load_and_split_ops_docs,
)
from opspilot.ops_store import init_shared_ops_db
from opspilot.schemas import HealthStatus, RuntimeProbeReport
from opspilot.telemetry_mcp import run_telemetry_http_server

with warnings.catch_warnings():
    warnings.simplefilter("ignore", LangChainBetaWarning)
    from langchain.mcp import MCPAdapter


# region opspilot-runtime
def verify_bare_stdio_path_rejected(script_path: Path = CHANGEOPS_STDIO_SCRIPT) -> str:
    """实证内置 langchain[mcp] 安全红线：本地 stdio 脚本裸字符串路径必须被立即拒绝。"""
    bare_path = str(script_path.resolve())
    try:
        MCPAdapter(bare_path)
    except ValueError as exc:
        return str(exc)
    raise AssertionError(f"预期 MCPAdapter 拒绝裸字符串本地路径，但未抛出 ValueError：{bare_path}")


def build_opspilot_mcp_config(
    *,
    telemetry_url: str,
    changeops_script: Path = CHANGEOPS_STDIO_SCRIPT,
    ops_db_path: Path | None = None,
) -> MCPConfig:
    """构造多服务声明式 MCPConfig，驱动 MCPAdapter 自动附加命名空间前缀防工具重名。"""
    stdio_args = [str(Path(changeops_script).resolve())]
    if ops_db_path is not None:
        stdio_args.extend(["--db-path", str(Path(ops_db_path).resolve())])

    return MCPConfig.from_dict(
        {
            "mcpServers": {
                "telemetry": {
                    "url": telemetry_url,
                    "transport": "http",
                },
                "changeops": {
                    "command": sys.executable,
                    "args": stdio_args,
                    "transport": "stdio",
                },
            }
        }
    )


@dataclass
class OpsPilotRuntime:
    """OpsPilot 统一异步运行时托管资源集合。"""

    settings: Settings
    checkpointer: BaseCheckpointSaver[Any] | None
    store: BaseStore | None
    cache_backend: AsyncCacheBackend
    knowledge_base: MilvusVectorKnowledgeBase
    reranker: BaseDocumentCompressor
    ops_db_path: Path
    telemetry_url: str
    mcp_tools: list[BaseTool]
    indexed_chunk_ids: list[str]
    indexed_doc_count: int
    observability: ObservabilitySession | None = None

    def get_tools_by_server(self, server_prefix: str) -> list[BaseTool]:
        """按 MCP 服务命名空间前缀（如 `telemetry` / `changeops`）筛选工具子集。"""
        prefix = f"{server_prefix.rstrip('_')}_"
        return [tool for tool in self.mcp_tools if tool.name.startswith(prefix)]

    def get_tool(self, server_prefix: str, tool_name: str) -> BaseTool:
        """按服务前缀与工具名精确定位异步 MCP 工具。"""
        prefixed = f"{server_prefix.rstrip('_')}_{tool_name}"
        for tool in self.mcp_tools:
            if tool.name in (prefixed, tool_name):
                return tool
        available = ", ".join(tool.name for tool in self.mcp_tools)
        raise KeyError(f"未在当前运行时中找到 MCP 工具 {prefixed!r}（可用：{available}）。")


def extract_mcp_json_payload(raw_output: Any) -> dict[str, Any]:
    """统一提取 MCP 异步工具返回的 JSON 结构化字典（兼容文本块与 artifact 元组）。"""
    if isinstance(raw_output, dict):
        return raw_output
    if isinstance(raw_output, tuple) and len(raw_output) == 2:
        content, artifact = raw_output
        if isinstance(artifact, dict) and isinstance(artifact.get("structured_content"), dict):
            return dict(artifact["structured_content"])
        raw_output = content
    if isinstance(raw_output, Sequence) and not isinstance(raw_output, (str, bytes)):
        for block in raw_output:
            if isinstance(block, dict) and "text" in block:
                return dict(json.loads(str(block["text"])))
    if isinstance(raw_output, str):
        return dict(json.loads(raw_output))
    raise ValueError(f"无法解析 MCP 工具输出为结构化字典：{raw_output!r}")


@asynccontextmanager
async def open_opspilot_runtime(
    *,
    settings: Settings | None = None,
    embeddings: Embeddings | None = None,
    reranker: BaseDocumentCompressor | None = None,
    ops_db_path: Path | None = None,
    milvus_db_path: Path | None = None,
    checkpoint_db_path: Path | None = None,
    store_db_path: Path | None = None,
    knowledge_dir: Path | None = None,
    collection_name: str = DEFAULT_COLLECTION_NAME,
    telemetry_url: str | None = None,
    reset_ops_db: bool = False,
    drop_old_kb: bool = False,
    index_knowledge: bool = True,
    manage_persistence: bool = True,
    enable_observability: bool = True,
    observability_service_name: str = "opspilot",
    capture_spans_in_memory: bool = False,
    export_remote_spans: bool = True,
) -> AsyncIterator[OpsPilotRuntime]:
    """一键自举并闭环托管 OpsPilot 全套存储、观测上下文、向量知识库与双传输 FastMCP 工具。"""
    cfg = settings or get_settings()
    active_embeddings = embeddings or get_embeddings(settings=cfg)
    active_reranker = reranker or get_reranker(settings=cfg)

    resolved_ops_db = init_shared_ops_db(
        db_path=ops_db_path or (cfg.storage_local_dir / "opspilot" / "ops_state.sqlite"),
        overwrite=reset_ops_db,
    )

    async with AsyncExitStack() as stack:
        obs_session = (
            stack.enter_context(
                open_observability(
                    settings=cfg,
                    service_name=observability_service_name,
                    capture_in_memory=capture_spans_in_memory,
                    export_remote=export_remote_spans,
                )
            )
            if enable_observability
            else None
        )
        checkpointer = (
            await stack.enter_async_context(
                open_async_checkpointer(settings=cfg, db_path=checkpoint_db_path)
            )
            if manage_persistence
            else None
        )
        store = (
            await stack.enter_async_context(
                open_async_store(
                    settings=cfg,
                    db_path=store_db_path,
                    embeddings=active_embeddings,
                )
            )
            if manage_persistence
            else None
        )
        cache_backend = await stack.enter_async_context(open_async_cache_backend(settings=cfg))
        milvus_client = await stack.enter_async_context(
            open_async_milvus_client(
                settings=cfg,
                db_path=milvus_db_path,
                local_filename="opspilot_milvus.db",
            )
        )
        kb = MilvusVectorKnowledgeBase(
            milvus_client,
            collection_name=collection_name,
            embeddings=active_embeddings,
            sparse_encoder=BilingualSparseEncoder(identifier_boost=DEFAULT_IDENTIFIER_BOOST),
            settings=cfg,
        )

        target_kb_dir = knowledge_dir or DEFAULT_KNOWLEDGE_DIR
        indexed_chunk_ids: list[str] = []
        indexed_doc_count = 0
        if index_knowledge:
            docs = load_and_split_ops_docs(knowledge_dir=target_kb_dir)
            indexed_doc_count = len({str(d.metadata["doc_id"]) for d in docs})
            await kb.aensure_collection(drop_old=drop_old_kb)
            indexed_chunk_ids = await kb.aupsert_documents(docs)

        if telemetry_url is None:
            active_telemetry_url = await stack.enter_async_context(
                run_telemetry_http_server(db_path=resolved_ops_db)
            )
        else:
            active_telemetry_url = telemetry_url.strip()

        mcp_config = build_opspilot_mcp_config(
            telemetry_url=active_telemetry_url,
            changeops_script=CHANGEOPS_STDIO_SCRIPT,
            ops_db_path=resolved_ops_db,
        )
        adapter = await stack.enter_async_context(MCPAdapter(mcp_config))
        tools = await adapter.list_tools()

        yield OpsPilotRuntime(
            settings=cfg,
            checkpointer=checkpointer,
            store=store,
            cache_backend=cache_backend,
            knowledge_base=kb,
            reranker=active_reranker,
            ops_db_path=resolved_ops_db,
            telemetry_url=active_telemetry_url,
            mcp_tools=list(tools),
            indexed_chunk_ids=indexed_chunk_ids,
            indexed_doc_count=indexed_doc_count,
            observability=obs_session,
        )


async def run_foundation_probe(
    *,
    settings: Settings | None = None,
    embeddings: Embeddings | None = None,
    reranker: BaseDocumentCompressor | None = None,
    ops_db_path: Path | None = None,
    milvus_db_path: Path | None = None,
    checkpoint_db_path: Path | None = None,
    store_db_path: Path | None = None,
    telemetry_url: str | None = None,
    reset_ops_db: bool = True,
) -> RuntimeProbeReport:
    """运行 Ticket 1 底座端到端自检：安全边界 + Milvus 混合精排 + 双 MCP 幂等与健康翻转。"""
    cfg = settings or get_settings()
    bare_error = verify_bare_stdio_path_rejected(CHANGEOPS_STDIO_SCRIPT)

    async with open_opspilot_runtime(
        settings=cfg,
        embeddings=embeddings,
        reranker=reranker,
        ops_db_path=ops_db_path,
        milvus_db_path=milvus_db_path,
        checkpoint_db_path=checkpoint_db_path,
        store_db_path=store_db_path,
        telemetry_url=telemetry_url,
        reset_ops_db=reset_ops_db,
    ) as runtime:
        search_res = await asearch_ops_knowledge_base(
            runtime.knowledge_base,
            query="payment-gateway 发布 v2.18.4 后 ERR_PG_POOL_EXHAUSTED 连接池耗尽如何回滚",
            reranker=runtime.reranker,
            service="payment-gateway",
            doc_type="runbook",
            coarse_top_k=6,
            rerank_top_n=2,
        )

        health_tool = runtime.get_tool("telemetry", "get_service_health")
        change_tool = runtime.get_tool("changeops", "execute_controlled_change")

        before_snapshot = extract_mcp_json_payload(
            await health_tool.ainvoke({"service": "payment-gateway"})
        )
        before_health: HealthStatus = before_snapshot["health_status"]

        illegal_error = ""
        try:
            illegal_result = await change_tool.ainvoke(
                {
                    "name": change_tool.name,
                    "args": {
                        "incident_id": "INC-PROBE-2026-01",
                        "idempotency_key": "INC-PROBE-2026-01:illegal",
                        "service": "payment-gateway",
                        "action": "exec_shell",
                        "params": {"cmd": "whoami"},
                    },
                    "id": "probe-illegal-action",
                    "type": "tool_call",
                }
            )
        except ToolException as exc:
            illegal_error = str(exc)
        else:
            if isinstance(illegal_result, ToolMessage) and illegal_result.status == "error":
                if isinstance(illegal_result.content, str):
                    illegal_error = illegal_result.content.strip()
                elif isinstance(illegal_result.content, Sequence):
                    illegal_error = " ".join(
                        str(item.get("text", item)) if isinstance(item, dict) else str(item)
                        for item in illegal_result.content
                    ).strip()
                else:
                    illegal_error = str(illegal_result.content)
            else:
                raise AssertionError(
                    f"预期 changeops-mcp 拒绝非白名单动作 exec_shell，但返回：{illegal_result!r}"
                )

        first_receipt = extract_mcp_json_payload(
            await change_tool.ainvoke(
                {
                    "incident_id": "INC-PROBE-2026-01",
                    "idempotency_key": "INC-PROBE-2026-01:v1",
                    "service": "payment-gateway",
                    "action": "rollback_release",
                    "params": {"target_version": "v2.18.3"},
                }
            )
        )
        replay_receipt = extract_mcp_json_payload(
            await change_tool.ainvoke(
                {
                    "incident_id": "INC-PROBE-2026-01",
                    "idempotency_key": "INC-PROBE-2026-01:v1",
                    "service": "payment-gateway",
                    "action": "rollback_release",
                    "params": {"target_version": "v2.18.3"},
                }
            )
        )

        after_snapshot = extract_mcp_json_payload(
            await health_tool.ainvoke({"service": "payment-gateway"})
        )
        after_health: HealthStatus = after_snapshot["health_status"]

        return RuntimeProbeReport(
            storage_backend=resolve_storage_backend(cfg),
            milvus_backend=resolve_milvus_backend(cfg),
            cache_backend=resolve_cache_backend(cfg),
            collection_name=runtime.knowledge_base.collection_name,
            indexed_doc_count=runtime.indexed_doc_count,
            indexed_chunk_count=len(runtime.indexed_chunk_ids),
            bare_path_rejected_error=bare_error,
            telemetry_url=runtime.telemetry_url,
            discovered_tools=[tool.name for tool in runtime.mcp_tools],
            top_search_citations=[c.format_ref() for c in search_res.citations],
            before_health=before_health,
            after_health=after_health,
            illegal_action_rejected=illegal_error,
            first_execution_count=int(first_receipt["execution_count"]),
            replay_execution_count=int(replay_receipt["execution_count"]),
            replay_deduplicated=bool(replay_receipt["deduplicated"]),
        )


# endregion opspilot-runtime
