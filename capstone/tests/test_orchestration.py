"""OpsPilot 5 节点主图骨架、Send 双并行隔离专家子图与应急规划端到端回归测试。

围绕最高公开接缝验证外部行为：
- 遥测调查子图经内置 `langchain[mcp]` + Middleware 熔断/脱敏采集证据，私有状态零泄漏；
- 处置手册调研子图经 Milvus 混合精排 + 自反思相关性校验（至多 1 次改写），支持低置信安全标记；
- 5 节点全异步主图完成跨线程历史记忆回忆、`Send` 并行扇出、规范化 `custom` 进度流与强类型规划；
- 真实百炼真网排查冒烟测试标记 `@pytest.mark.live` 并显式锁定本地存储模式。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from langchain_learning import (
    DeterministicEmbeddings,
    LocalLexicalReranker,
    ScriptedToolChatModel,
    Settings,
    get_settings,
)
from opspilot.cli import main as cli_main
from opspilot.graph import (
    EXPECTED_GRAPH_NODES,
    build_opspilot_graph,
    postmortem_memory_namespace,
    run_incident_planning,
)
from opspilot.runtime import open_opspilot_runtime
from opspilot.schemas import (
    IncidentAlert,
    RemediationPlan,
    RunbookEvidence,
    TelemetryFinding,
    TriageBrief,
)
from opspilot.subgraphs import (
    RUNBOOK_PRIVATE_KEYS,
    TELEMETRY_PRIVATE_KEYS,
    RunbookGradeDecision,
    RunbookQueryRewrite,
    TelemetryRedactionMiddleware,
    build_runbook_researcher_subgraph,
    build_telemetry_investigator_subgraph,
)


class TestIsolatedExpertSubgraphs:
    """TDD Cycle 1：双状态隔离专家子图（遥测 MCP+Middleware / Runbook Agentic RAG）。"""

    async def test_telemetry_subgraph_enforces_middleware_limit_redaction_and_isolation(
        self,
        isolated_local_settings: Settings,
        tmp_path: Path,
    ) -> None:
        embeddings = DeterministicEmbeddings(dimensions=64)
        reranker = LocalLexicalReranker(top_n=2)

        async with open_opspilot_runtime(
            settings=isolated_local_settings,
            embeddings=embeddings,
            reranker=reranker,
            ops_db_path=tmp_path / "ops_state.sqlite",
            milvus_db_path=tmp_path / "ops_milvus.db",
            checkpoint_db_path=tmp_path / "checkpoints.sqlite",
            store_db_path=tmp_path / "store.sqlite",
            reset_ops_db=True,
        ) as runtime:
            # 预设连续 3 次工具调用，但限制 run_limit=2 验证 ToolCallLimitMiddleware 熔断
            agent_model = ScriptedToolChatModel.from_messages(
                [
                    AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "name": "telemetry_get_service_health",
                                "args": {"service": "payment-gateway"},
                                "id": "tc_1",
                                "type": "tool_call",
                            },
                            {
                                "name": "telemetry_query_error_logs",
                                "args": {"service": "payment-gateway", "limit": 3},
                                "id": "tc_2",
                                "type": "tool_call",
                            },
                        ],
                    ),
                    AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "name": "telemetry_list_recent_deployments",
                                "args": {"service": "payment-gateway", "limit": 2},
                                "id": "tc_3",
                                "type": "tool_call",
                            }
                        ],
                    ),
                    AIMessage(
                        content=(
                            "已完成 payment-gateway 遥测核查：v2.18.4 触发 ERR_PG_POOL_EXHAUSTED。"
                        )
                    ),
                ],
                structured_responses=[
                    TelemetryFinding(
                        service="payment-gateway",
                        health_status="critical",
                        p99_latency_ms=1920,
                        error_rate_pct=14.8,
                        active_version="v2.18.4",
                        recent_deployment="v2.18.4",
                        key_errors=["ERR_PG_POOL_EXHAUSTED"],
                        summary="发布 v2.18.4 后连接池耗尽，P99 延迟达 1920ms，错误率 14.8%。",
                    )
                ],
            )
            subgraph = build_telemetry_investigator_subgraph(
                telemetry_tools=runtime.get_tools_by_server("telemetry"),
                model=agent_model,
                settings=isolated_local_settings,
                tool_call_limit=2,
            )
            result = await subgraph.ainvoke(
                {
                    "alert": IncidentAlert(
                        incident_id="INC-TEL-01",
                        service="payment-gateway",
                        alert_summary="payment-gateway 延迟飙升并报 ERR_PG_POOL_EXHAUSTED",
                        severity="P0",
                    ).model_dump(mode="json"),
                    "focus": ["检查健康状态与错误日志"],
                }
            )

            finding = TelemetryFinding.model_validate(result["telemetry_finding"])
            assert finding.service == "payment-gateway"
            assert finding.health_status == "critical"
            assert "ERR_PG_POOL_EXHAUSTED" in finding.key_errors
            assert result["tool_calls_executed"] == 2
            assert result["tool_limit_hit"] is True
            assert len(result["telemetry_private_messages"]) >= 3

    async def test_telemetry_redaction_middleware_masks_content_and_artifact(
        self,
        isolated_local_settings: Settings,
    ) -> None:
        secret_uri = "postgresql://ops_admin:TestPass9876@10.24.8.15:5432/prod"
        redaction_mw = TelemetryRedactionMiddleware(settings=isolated_local_settings)

        async def _fake_handler(_request: Any) -> ToolMessage:
            return ToolMessage(
                content=f"DB timeout connecting to {secret_uri}",
                tool_call_id="tc_secret",
                name="telemetry_query_error_logs",
                artifact={
                    "structured_content": {
                        "logs": [{"message": f"leak={secret_uri}", "host": "10.24.8.15"}]
                    }
                },
            )

        sanitized = await redaction_mw.awrap_tool_call(
            type("Req", (), {"tool_call": {"name": "telemetry_query_error_logs"}})(),  # type: ignore[arg-type]
            _fake_handler,
        )
        assert isinstance(sanitized, ToolMessage)
        assert "TestPass9876" not in str(sanitized.content)
        assert "10.24.8.15" not in str(sanitized.content)
        assert "TestPass9876" not in json.dumps(sanitized.artifact, ensure_ascii=False)
        assert "10.24.8.15" not in json.dumps(sanitized.artifact, ensure_ascii=False)

    async def test_runbook_subgraph_self_reflection_rewrite_and_ungrounded_fallback(
        self,
        isolated_local_settings: Settings,
        tmp_path: Path,
    ) -> None:
        embeddings = DeterministicEmbeddings(dimensions=64)
        reranker = LocalLexicalReranker(top_n=3)

        async with open_opspilot_runtime(
            settings=isolated_local_settings,
            embeddings=embeddings,
            reranker=reranker,
            ops_db_path=tmp_path / "ops_state.sqlite",
            milvus_db_path=tmp_path / "ops_milvus.db",
            checkpoint_db_path=tmp_path / "checkpoints.sqlite",
            store_db_path=tmp_path / "store.sqlite",
            reset_ops_db=True,
        ) as runtime:
            # 路径 A：首轮评分不相关 -> 自动触发 1 次改写 -> 二次检索命中权威 Runbook
            rewrite_model = ScriptedToolChatModel.from_messages(
                [
                    AIMessage(
                        content=RunbookGradeDecision(
                            relevant=False,
                            confidence=0.32,
                            gap_note=(
                                "首轮查询口语化，缺少 ERR_PG_POOL_EXHAUSTED 与 "
                                "rollback_release 关键词"
                            ),
                            recommended_action=None,
                            key_steps=[],
                            summary="首轮证据不充分，需改写查询二次检索。",
                        ).model_dump_json()
                    ),
                    AIMessage(
                        content=RunbookQueryRewrite(
                            rewritten_query=(
                                "payment-gateway ERR_PG_POOL_EXHAUSTED 连接池耗尽 "
                                "rollback_release v2.18.3"
                            ),
                            reason="补充错误码与标准回滚动作词项",
                        ).model_dump_json()
                    ),
                    AIMessage(
                        content=RunbookGradeDecision(
                            relevant=True,
                            confidence=0.93,
                            gap_note="",
                            recommended_action="rollback_release",
                            key_steps=["优先执行 rollback_release 回滚至稳定版本 v2.18.3"],
                            summary="命中 payment-gateway 连接池耗尽 Runbook，建议回滚 v2.18.3。",
                        ).model_dump_json()
                    ),
                ]
            )
            subgraph_a = build_runbook_researcher_subgraph(
                knowledge_base=runtime.knowledge_base,
                reranker=runtime.reranker,
                model=rewrite_model,
                max_rewrites=1,
            )
            res_a = await subgraph_a.ainvoke(
                {
                    "alert": IncidentAlert(
                        incident_id="INC-RB-01",
                        service="payment-gateway",
                        alert_summary="支付接口非常卡顿疑似数据库连不上",
                        severity="P0",
                    ).model_dump(mode="json"),
                    "focus": ["排查支付网关连接问题"],
                }
            )
            ev_a = RunbookEvidence.model_validate(res_a["runbook_evidence"])
            assert res_a["rewrite_count"] == 1
            assert ev_a.grounded is True
            assert ev_a.recommended_action == "rollback_release"
            assert len(ev_a.citations) >= 1

            # 路径 B：改写达上限仍不相关 -> 输出 grounded=False 与 recommended_action=None
            ungrounded_model = ScriptedToolChatModel.from_messages(
                [
                    AIMessage(
                        content=RunbookGradeDecision(
                            relevant=False,
                            confidence=0.18,
                            gap_note="未知时钟漂移故障未在现有 Runbook 收录",
                            recommended_action=None,
                            key_steps=[],
                            summary="未命中对应处置手册。",
                        ).model_dump_json()
                    ),
                    AIMessage(
                        content=RunbookQueryRewrite(
                            rewritten_query=(
                                "inventory-service 跨数据中心时钟漂移 证书校验异常 升级准则"
                            ),
                            reason="尝试检索升级规范",
                        ).model_dump_json()
                    ),
                    AIMessage(
                        content=RunbookGradeDecision(
                            relevant=False,
                            confidence=0.22,
                            gap_note="仍无确定性自动变更步骤，需转交人工排查",
                            recommended_action=None,
                            key_steps=[],
                            summary="证据不足，严禁自动执行生产变更。",
                        ).model_dump_json()
                    ),
                ]
            )
            subgraph_b = build_runbook_researcher_subgraph(
                knowledge_base=runtime.knowledge_base,
                reranker=runtime.reranker,
                model=ungrounded_model,
                max_rewrites=1,
            )
            res_b = await subgraph_b.ainvoke(
                {
                    "alert": IncidentAlert(
                        incident_id="INC-RB-02",
                        service="inventory-service",
                        alert_summary="未知第三方证书错配且跨机房时钟漂移",
                        severity="P1",
                    ).model_dump(mode="json"),
                    "focus": ["确认是否存在对应应急手册"],
                }
            )
            ev_b = RunbookEvidence.model_validate(res_b["runbook_evidence"])
            assert res_b["rewrite_count"] == 1
            assert ev_b.grounded is False
            assert ev_b.recommended_action is None


class TestOpsPilotOrchestrationGraph:
    """TDD Cycle 2：5 节点主图骨架、记忆回忆、Send 并行、状态零泄漏与应急规划。"""

    async def test_five_node_graph_memory_recall_send_fanout_and_planning(
        self,
        isolated_local_settings: Settings,
        tmp_path: Path,
    ) -> None:
        embeddings = DeterministicEmbeddings(dimensions=64)
        reranker = LocalLexicalReranker(top_n=3)

        async with open_opspilot_runtime(
            settings=isolated_local_settings,
            embeddings=embeddings,
            reranker=reranker,
            ops_db_path=tmp_path / "ops_state.sqlite",
            milvus_db_path=tmp_path / "ops_milvus.db",
            checkpoint_db_path=tmp_path / "checkpoints.sqlite",
            store_db_path=tmp_path / "store.sqlite",
            reset_ops_db=True,
        ) as runtime:
            # 预先在长期记忆存储写入一条历史成功复盘，验证跨线程语义回忆
            ns = postmortem_memory_namespace("payment-gateway")
            await runtime.store.aput(
                ns,
                "PM-PAY-2026-01",
                {
                    "incident_id": "PM-PAY-2026-01",
                    "service": "payment-gateway",
                    "text": (
                        "payment-gateway 发布引发 ERR_PG_POOL_EXHAUSTED 连接池耗尽，"
                        "首选 rollback_release 回滚稳定版本"
                    ),
                },
            )

            triage_model = ScriptedToolChatModel.from_messages(
                [],
                structured_responses=[
                    TriageBrief(
                        incident_id="INC-2026-0101",
                        service="payment-gateway",
                        severity="P0",
                        suspected_domain="database-connection-pool",
                        recalled_postmortems=["PM-FAKE-HALLUCINATED-999"],
                        investigation_focus=[
                            "核查近期发布与错误日志",
                            "匹配连接池耗尽回滚 Runbook",
                        ],
                    )
                ],
            )
            telemetry_model = ScriptedToolChatModel.from_messages(
                [
                    AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "name": "telemetry_get_service_health",
                                "args": {"service": "payment-gateway"},
                                "id": "call_h1",
                                "type": "tool_call",
                            },
                            {
                                "name": "telemetry_list_recent_deployments",
                                "args": {"service": "payment-gateway", "limit": 2},
                                "id": "call_d1",
                                "type": "tool_call",
                            },
                        ],
                    ),
                    AIMessage(content="遥测确认 v2.18.4 上线后状态 critical，P99=1920ms。"),
                ],
                structured_responses=[
                    TelemetryFinding(
                        service="payment-gateway",
                        health_status="critical",
                        p99_latency_ms=1920,
                        error_rate_pct=14.8,
                        active_version="v2.18.4",
                        recent_deployment="v2.18.4",
                        key_errors=["ERR_PG_POOL_EXHAUSTED"],
                        summary="v2.18.4 发布后连接池耗尽，状态 critical。",
                    )
                ],
            )
            runbook_model = ScriptedToolChatModel.from_messages(
                [],
                structured_responses=[
                    RunbookGradeDecision(
                        relevant=True,
                        confidence=0.95,
                        gap_note="",
                        recommended_action="rollback_release",
                        key_steps=["立即回滚至稳定基线版本 v2.18.3 并复验 P99 < 400ms"],
                        summary="命中连接池耗尽 Runbook，建议回滚 v2.18.3。",
                    )
                ],
            )
            planner_model = ScriptedToolChatModel.from_messages(
                [],
                structured_responses=[
                    {
                        "action": "rollback_release",
                        "params": {"target_version": "v2.18.3"},
                        "risk_level": "high",
                        "requires_execution": True,
                        "rationale": (
                            "结合遥测 v2.18.4 连接池耗尽与 Runbook 回滚步骤，"
                            "优先回滚至稳定版 v2.18.3。"
                        ),
                        "rollback_steps": ["如回滚异常，立即切换至备份节点并升级支付架构主值班人"],
                    }
                ],
            )

            graph = build_opspilot_graph(
                runtime=runtime,
                triage_model=triage_model,
                telemetry_model=telemetry_model,
                runbook_model=runbook_model,
                planner_model=planner_model,
            )
            assert set(graph.get_graph().nodes) >= EXPECTED_GRAPH_NODES

            alert = IncidentAlert(
                incident_id="INC-2026-0101",
                service="payment-gateway",
                alert_summary=(
                    "payment-gateway 发布 v2.18.4 后出现 ERR_PG_POOL_EXHAUSTED 与 P99 飙升"
                ),
                severity="P0",
            )
            custom_events: list[dict[str, Any]] = []
            async for mode, chunk in graph.astream(
                {
                    "incident_id": alert.incident_id,
                    "tenant_id": alert.tenant_id,
                    "alert": alert.model_dump(mode="json"),
                    "plan_version": 0,
                    "replan_count": 0,
                    "max_replan": 2,
                    "trace_log": [],
                },
                config={"configurable": {"thread_id": f"opspilot:{alert.incident_id}"}},
                stream_mode=["updates", "custom"],
            ):
                if mode == "custom" and isinstance(chunk, dict):
                    custom_events.append(chunk)

            snapshot = await graph.aget_state(
                {"configurable": {"thread_id": f"opspilot:{alert.incident_id}"}}
            )
            final_state = dict(snapshot.values)

            # 1. 验证跨线程长期记忆语义回忆生效且剔除模型编造 ID
            triage = TriageBrief.model_validate(final_state["triage"])
            assert triage.recalled_postmortems == ["PM-PAY-2026-01"]

            # 2. 验证双子图隔离结论已归并且零私有键泄漏到父图
            for leaked in (*TELEMETRY_PRIVATE_KEYS, *RUNBOOK_PRIVATE_KEYS):
                assert leaked not in final_state
            assert (
                TelemetryFinding.model_validate(final_state["telemetry"]).health_status
                == "critical"
            )
            assert RunbookEvidence.model_validate(final_state["runbook"]).grounded is True

            # 3. 验证应急规划产出强类型版本化方案与幂等键
            plan = RemediationPlan.model_validate(final_state["plan"])
            assert plan.plan_version == 1
            assert plan.idempotency_key == "INC-2026-0101:v1"
            assert plan.action == "rollback_release"
            assert plan.params == {"target_version": "v2.18.3"}
            assert plan.requires_execution is True

            # 4. 验证 custom 流覆盖分诊、双子图与规划全部关键阶段
            stages = {ev.get("stage") for ev in custom_events}
            assert {
                "triage_supervisor",
                "telemetry_investigator",
                "runbook_researcher",
                "remediation_planner",
            } <= stages

    async def test_ungrounded_evidence_forces_escalate_only_and_replan_increments_version(
        self,
        isolated_local_settings: Settings,
        tmp_path: Path,
    ) -> None:
        embeddings = DeterministicEmbeddings(dimensions=64)
        reranker = LocalLexicalReranker(top_n=2)

        async with open_opspilot_runtime(
            settings=isolated_local_settings,
            embeddings=embeddings,
            reranker=reranker,
            ops_db_path=tmp_path / "ops_state.sqlite",
            milvus_db_path=tmp_path / "ops_milvus.db",
            checkpoint_db_path=tmp_path / "checkpoints.sqlite",
            store_db_path=tmp_path / "store.sqlite",
            reset_ops_db=True,
        ) as runtime:
            triage_model = ScriptedToolChatModel.from_messages(
                [],
                structured_responses=[
                    TriageBrief(
                        incident_id="INC-2026-0202",
                        service="inventory-service",
                        severity="P1",
                        suspected_domain="unknown-clock-drift",
                        recalled_postmortems=[],
                        investigation_focus=["核查库存服务健康与升级手册"],
                    )
                ],
            )
            telemetry_model = ScriptedToolChatModel.from_messages(
                [AIMessage(content="库存服务呈 degraded，未见近期代码变更。")],
                structured_responses=[
                    TelemetryFinding(
                        service="inventory-service",
                        health_status="degraded",
                        p99_latency_ms=640,
                        error_rate_pct=2.1,
                        active_version="v1.9.1",
                        recent_deployment="v1.9.1",
                        key_errors=["ERR_UNKNOWN_CLOCK_DRIFT"],
                        summary="出现未知时钟漂移告警，无明确近期代码回归。",
                    )
                ],
            )
            runbook_model = ScriptedToolChatModel.from_messages(
                [
                    AIMessage(
                        content=RunbookGradeDecision(
                            relevant=False,
                            confidence=0.2,
                            gap_note="手册无此未知异常处置流程",
                            recommended_action=None,
                            key_steps=[],
                            summary="证据不足。",
                        ).model_dump_json()
                    ),
                    AIMessage(
                        content=RunbookQueryRewrite(
                            rewritten_query="inventory-service 未知异常升级准则",
                            reason="二次确认升级标准",
                        ).model_dump_json()
                    ),
                    AIMessage(
                        content=RunbookGradeDecision(
                            relevant=False,
                            confidence=0.25,
                            gap_note="按规范仅可只读人工升级",
                            recommended_action=None,
                            key_steps=[],
                            summary="证据不足，不可执行自动变更。",
                        ).model_dump_json()
                    ),
                ]
            )
            # 故意让规划替身激进输出 requires_execution=True，验证 grounded=False 强制兜底
            planner_model = ScriptedToolChatModel.from_messages(
                [
                    AIMessage(
                        content=json.dumps(
                            {
                                "action": "rollback_release",
                                "params": {"target_version": "v1.9.0"},
                                "risk_level": "high",
                                "requires_execution": True,
                                "rationale": (
                                    "Runbook 证据不足且非已知受控模式，转交值班专家只读升级。"
                                ),
                                "rollback_steps": [],
                            },
                            ensure_ascii=False,
                        )
                    )
                ]
            )

            report = await run_incident_planning(
                alert=IncidentAlert(
                    incident_id="INC-2026-0202",
                    service="inventory-service",
                    alert_summary="未知跨机房时钟漂移与证书错配",
                    severity="P1",
                ),
                runtime=runtime,
                triage_model=triage_model,
                telemetry_model=telemetry_model,
                runbook_model=runbook_model,
                planner_model=planner_model,
                initial_plan_version=1,
                last_rejection_reason="上一版风险偏高，需核验是否有权威 Runbook 支撑",
            )
            assert report.plan.plan_version == 2
            assert report.plan.idempotency_key == "INC-2026-0202:v2"
            assert report.plan.requires_execution is False
            assert report.plan.action is None
            assert report.status == "escalated"
            assert any(
                "上一版风险偏高" in str(msg.content)
                for call_msgs in planner_model.invocations
                for msg in call_msgs
            )


def test_cli_plan_mode_offline(
    isolated_local_settings: Settings,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
) -> None:
    _ = isolated_local_settings
    cli_main(
        [
            "--mode",
            "plan",
            "--offline",
            "--scenario",
            "standard-rollback",
            "--data-dir",
            str(tmp_path / "cli-plan"),
        ]
    )
    out = capfd.readouterr().out
    assert "OpsPilot" in out
    assert "rollback_release" in out
    assert "v2.18.3" in out


@pytest.mark.live
async def test_live_orchestration_plan_with_dashscope(tmp_path: Path) -> None:
    """真网冒烟：显式锁定本地存储模式，用百炼真实模型跑通 5 节点并行排障与规划闭环。"""
    base_settings = get_settings()
    if base_settings.resolve_llm_api_key() is None and not os.getenv("DASHSCOPE_API_KEY"):
        pytest.skip("未配置 DASHSCOPE_API_KEY / LLM_API_KEY，跳过真网冒烟测试。")

    local_only = base_settings.model_copy(
        update={
            "storage_backend_mode": "local",
            "storage_local_dir": tmp_path / "live-plan-data",
        }
    )
    async with open_opspilot_runtime(
        settings=local_only,
        ops_db_path=tmp_path / "live_ops.sqlite",
        milvus_db_path=tmp_path / "live_milvus.db",
        checkpoint_db_path=tmp_path / "live_checkpoints.sqlite",
        store_db_path=tmp_path / "live_store.sqlite",
        reset_ops_db=True,
    ) as runtime:
        report = await run_incident_planning(
            alert=IncidentAlert(
                incident_id="INC-LIVE-2026-01",
                service="payment-gateway",
                alert_summary=(
                    "payment-gateway 发布 v2.18.4 后出现 ERR_PG_POOL_EXHAUSTED 与 P99 飙升"
                ),
                severity="P0",
            ),
            runtime=runtime,
        )
        assert report.telemetry.service == "payment-gateway"
        assert report.runbook.grounded is True
        assert report.runbook.citations
        assert report.plan.plan_version == 1
        assert report.plan.requires_execution is True
        assert report.plan.action in ("rollback_release", "update_pool_config")
