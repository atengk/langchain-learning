"""OpsPilot 共享 WAL SQLite 双传输 FastMCP 与统一异步运行时端到端回归测试。

验证外部公开接缝行为：
- 内置 `langchain[mcp]` 拒绝本地 `stdio` 裸字符串路径；
- `open_opspilot_runtime` 默认自举 Streamable HTTP `telemetry-mcp` 与 `stdio` `changeops-mcp`；
- 共享 WAL SQLite 支撑全部只读遥测与 4 类受控动作、非白名单参数键拦截、持久账本与健康翻转；
- 支持外部预启 `telemetry-mcp` URL 覆写与 `opspilot-cli --mode probe --offline` 探活入口。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import ToolMessage
from langchain_core.tools import ToolException

from langchain_learning import (
    DeterministicEmbeddings,
    LocalLexicalReranker,
    Settings,
    get_settings,
)
from opspilot.changeops_mcp import CHANGEOPS_STDIO_SCRIPT
from opspilot.cli import eval_main, serve_main
from opspilot.cli import main as cli_main
from opspilot.knowledge import asearch_ops_knowledge_base
from opspilot.ops_store import DEFAULT_OPS_DB_PATH, init_shared_ops_db
from opspilot.runtime import (
    extract_mcp_json_payload,
    open_opspilot_runtime,
    run_foundation_probe,
    verify_bare_stdio_path_rejected,
)
from opspilot.telemetry_mcp import run_telemetry_http_server


class TestDualTransportMCPAndRuntime:
    """TDD Cycle 3 & 4：统一运行时公开接缝、双传输 MCP 与健康翻转闭环。"""

    def test_bare_stdio_path_is_rejected_and_default_db_stays_in_repo(self) -> None:
        message = verify_bare_stdio_path_rejected(CHANGEOPS_STDIO_SCRIPT)
        assert message
        assert "Path" in message or "path" in message or "URL" in message or "transport" in message

        repo_root = Path(__file__).resolve().parents[2]
        assert DEFAULT_OPS_DB_PATH.is_relative_to(repo_root)

    async def test_runtime_bootstrap_end_to_end_closed_loop(
        self,
        isolated_local_settings: Settings,
        tmp_path: Path,
    ) -> None:
        embeddings = DeterministicEmbeddings(dimensions=64)
        reranker = LocalLexicalReranker(top_n=3)

        report = await run_foundation_probe(
            settings=isolated_local_settings,
            embeddings=embeddings,
            reranker=reranker,
            ops_db_path=tmp_path / "ops_state.sqlite",
            milvus_db_path=tmp_path / "ops_milvus.db",
            checkpoint_db_path=tmp_path / "checkpoints.sqlite",
            store_db_path=tmp_path / "store.sqlite",
            reset_ops_db=True,
        )

        assert report.storage_backend == "sqlite"
        assert report.milvus_backend == "milvus_lite"
        assert report.cache_backend == "memory"
        assert report.collection_name == "lc_test_opspilot_runbooks"
        assert report.indexed_doc_count == 7
        assert report.indexed_chunk_count >= 14
        assert report.bare_path_rejected_error
        assert report.telemetry_url.startswith("http://127.0.0.1:")
        assert any("get_service_health" in name for name in report.discovered_tools)
        assert any("execute_controlled_change" in name for name in report.discovered_tools)
        assert report.top_search_citations
        assert report.before_health == "critical"
        assert report.after_health == "healthy"
        assert (
            "exec_shell" in report.illegal_action_rejected
            or "白名单" in report.illegal_action_rejected
        )
        assert report.first_execution_count == 1
        assert report.replay_execution_count == 1
        assert report.replay_deduplicated is True

    async def test_runtime_all_mcp_tools_param_whitelist_and_external_url_override(
        self,
        isolated_local_settings: Settings,
        tmp_path: Path,
    ) -> None:
        shared_db = init_shared_ops_db(tmp_path / "shared_external.sqlite", overwrite=True)
        embeddings = DeterministicEmbeddings(dimensions=64)
        reranker = LocalLexicalReranker(top_n=2)

        async with (
            run_telemetry_http_server(db_path=shared_db) as external_url,
            open_opspilot_runtime(
                settings=isolated_local_settings,
                embeddings=embeddings,
                reranker=reranker,
                ops_db_path=shared_db,
                milvus_db_path=tmp_path / "ext_milvus.db",
                checkpoint_db_path=tmp_path / "ext_checkpoints.sqlite",
                store_db_path=tmp_path / "ext_store.sqlite",
                telemetry_url=external_url,
                reset_ops_db=False,
            ) as runtime,
        ):
            assert runtime.telemetry_url == external_url

            # 1. 验证运行时内置知识库原生兼容异步检索接口
            async_hits = await asearch_ops_knowledge_base(
                runtime.knowledge_base,
                query="inventory-service ERR_CACHE_STAMPEDE update_pool_config",
                reranker=runtime.reranker,
                service="inventory-service",
                doc_type="runbook",
            )
            assert async_hits.reranked_docs

            # 2. 验证 telemetry-mcp 全部 4 个只读工具
            metrics_tool = runtime.get_tool("telemetry", "get_service_metrics")
            logs_tool = runtime.get_tool("telemetry", "query_error_logs")
            deploys_tool = runtime.get_tool("telemetry", "list_recent_deployments")
            health_tool = runtime.get_tool("telemetry", "get_service_health")
            change_tool = runtime.get_tool("changeops", "execute_controlled_change")
            ledger_tool = runtime.get_tool("changeops", "get_change_ledger_entry")

            metrics = extract_mcp_json_payload(
                await metrics_tool.ainvoke({"service": "order-dispatch"})
            )
            assert metrics["health_status"] == "degraded"
            assert metrics["p99_latency_ms"] >= 800

            logs = extract_mcp_json_payload(
                await logs_tool.ainvoke({"service": "order-dispatch", "limit": 3})
            )
            assert any(item["error_code"] == "ERR_QUEUE_LAG_HIGH" for item in logs["logs"])

            deploys = extract_mcp_json_payload(
                await deploys_tool.ainvoke({"service": "order-dispatch", "limit": 2})
            )
            assert deploys["deployments"][0]["version"] == "v4.5.2"

            # 3. 验证非白名单参数键被服务端明确拦截（不能静默忽略）
            try:
                bad_param_msg = await change_tool.ainvoke(
                    {
                        "name": change_tool.name,
                        "args": {
                            "incident_id": "INC-BAD-PARAM",
                            "idempotency_key": "INC-BAD-PARAM:v1",
                            "service": "payment-gateway",
                            "action": "rollback_release",
                            "params": {"target_version": "v2.18.3", "shell_cmd": "whoami"},
                        },
                        "id": "call-bad-param",
                        "type": "tool_call",
                    }
                )
            except ToolException as exc:
                assert "非白名单参数键" in str(exc) or "shell_cmd" in str(exc)
            else:
                assert isinstance(bad_param_msg, ToolMessage)
                assert bad_param_msg.status == "error"
                assert "shell_cmd" in str(bad_param_msg.content)

            # 4. 验证 scale_replicas、drain_canary 与 update_pool_config 及账本查询
            scale_receipt = extract_mcp_json_payload(
                await change_tool.ainvoke(
                    {
                        "incident_id": "INC-EXT-001",
                        "idempotency_key": "INC-EXT-001:v1",
                        "service": "order-dispatch",
                        "action": "scale_replicas",
                        "params": {"replicas": 8, "canary_percent": 20},
                    }
                )
            )
            assert scale_receipt["execution_count"] == 1
            assert scale_receipt["after_status"] == "healthy"

            drain_receipt = extract_mcp_json_payload(
                await change_tool.ainvoke(
                    {
                        "incident_id": "INC-EXT-002",
                        "idempotency_key": "INC-EXT-002:v1",
                        "service": "order-dispatch",
                        "action": "drain_canary",
                        "params": {"canary_percent": 0},
                    }
                )
            )
            assert drain_receipt["after_status"] == "healthy"

            pool_receipt = extract_mcp_json_payload(
                await change_tool.ainvoke(
                    {
                        "incident_id": "INC-EXT-003",
                        "idempotency_key": "INC-EXT-003:v1",
                        "service": "inventory-service",
                        "action": "update_pool_config",
                        "params": {"pool_size": 120, "rate_limit_rps": 800},
                    }
                )
            )
            assert pool_receipt["after_status"] == "healthy"

            ledger = extract_mcp_json_payload(
                await ledger_tool.ainvoke({"idempotency_key": "INC-EXT-003:v1"})
            )
            assert ledger["action"] == "update_pool_config"
            assert ledger["execution_count"] == 1

            after_order = extract_mcp_json_payload(
                await health_tool.ainvoke({"service": "order-dispatch"})
            )
            assert after_order["health_status"] == "healthy"
            assert after_order["canary_percent"] == 0

            after_inv = extract_mcp_json_payload(
                await health_tool.ainvoke({"service": "inventory-service"})
            )
            assert after_inv["health_status"] == "healthy"
            assert after_inv["pool_size"] == 120

    def test_cli_probe_offline_and_script_stubs(
        self,
        isolated_local_settings: Settings,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capfd: pytest.CaptureFixture[str],
    ) -> None:
        _ = isolated_local_settings
        cli_main(
            [
                "--mode",
                "probe",
                "--offline",
                "--data-dir",
                str(tmp_path / "cli-probe"),
            ]
        )
        out = capfd.readouterr().out
        assert "OpsPilot" in out
        assert "critical" in out and "healthy" in out

        # opspilot-serve 已在工单 #41 正式落地，校验其命令行参数解析与 ASGI 应用装配
        captured_serve: dict[str, Any] = {}

        def _fake_uvicorn_run(app: Any, *, host: str, port: int, log_level: str) -> None:
            captured_serve.update({"app": app, "host": host, "port": port, "log_level": log_level})

        monkeypatch.setattr("uvicorn.run", _fake_uvicorn_run)
        serve_main(["--offline", "--host", "127.0.0.1", "--port", "9099"])
        assert captured_serve["host"] == "127.0.0.1"
        assert captured_serve["port"] == 9099
        route_paths = {getattr(r, "path", "") for r in captured_serve["app"].routes}
        assert "/api/v1/incidents/stream" in route_paths

        # opspilot-eval 已在工单 #42 正式落地，校验其帮助与命令行入口注册正常
        with pytest.raises(SystemExit) as help_exc:
            eval_main(["--help"])
        assert help_exc.value.code == 0
        stub_out = capfd.readouterr().out
        assert "opspilot-eval" in stub_out


@pytest.mark.live
async def test_live_foundation_probe_with_real_models(tmp_path: Path) -> None:
    """真网冒烟：显式锁定本地存储模式，仅验证真实阿里云百炼嵌入与精排模型。"""
    base_settings = get_settings()
    if base_settings.resolve_llm_api_key() is None and not os.getenv("DASHSCOPE_API_KEY"):
        pytest.skip("未配置 DASHSCOPE_API_KEY / LLM_API_KEY，跳过真网冒烟测试。")

    local_only_settings = base_settings.model_copy(
        update={
            "storage_backend_mode": "local",
            "storage_local_dir": tmp_path / "live-local-data",
        }
    )

    report = await run_foundation_probe(
        settings=local_only_settings,
        ops_db_path=tmp_path / "live_ops.sqlite",
        milvus_db_path=tmp_path / "live_milvus.db",
        checkpoint_db_path=tmp_path / "live_checkpoints.sqlite",
        store_db_path=tmp_path / "live_store.sqlite",
        reset_ops_db=True,
    )
    assert report.storage_backend == "sqlite"
    assert report.milvus_backend == "milvus_lite"
    assert report.cache_backend == "memory"
    assert report.indexed_doc_count == 7
    assert report.before_health == "critical"
    assert report.after_health == "healthy"
    assert report.replay_deduplicated is True
