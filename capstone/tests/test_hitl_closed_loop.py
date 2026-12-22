"""OpsPilot 三态 HITL 审批熔断、双重幂等执行、防污染记忆与 Rich CLI 端到端回归测试。

围绕主图与运行时最高公开接缝验证工单 #40 全部核心不变量：
1. 标准批准回滚：中断暂停零副作用、非法恢复触发 `is_invalid_resume` 不污染检查点、
   批准后双重幂等执行与健康态翻转、复盘回写长期记忆并在新线程跨线程语义召回；
2. 驳回重规划与受控编辑修正：`reject` 递增方案版本与 `replan_count`，`edit` 修正白名单参数落地；
3. 重规划熔断：`replan_count >= 2` 自动中止（`aborted`），零副作用且绝不污染长期记忆；
4. 双重幂等防线：Redis/内存并发锁与 SQLite 持久账本在重放与检查点重演下真实执行次数恒为 1；
5. 低置信只读升级：跳过审批中断与变更执行，统一产出 `escalated` 复盘且不写入长期记忆；
6. Rich 流式 CLI 覆盖全部 3 条剧本与熔断演示；`@pytest.mark.live` 验证阿里云百炼全闭环。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langgraph.errors import is_invalid_resume
from langgraph.types import Command
from pydantic import ValidationError

from langchain_learning import (
    DeterministicEmbeddings,
    LocalLexicalReranker,
    ScriptedToolChatModel,
    Settings,
    get_settings,
)
from opspilot.cli import main as cli_main
from opspilot.graph import (
    build_opspilot_graph,
    postmortem_memory_namespace,
    run_incident_workflow,
)
from opspilot.runtime import extract_mcp_json_payload, open_opspilot_runtime
from opspilot.schemas import (
    ExecutionReceipt,
    IncidentAlert,
    PostmortemReport,
    TelemetryFinding,
    TriageBrief,
)
from opspilot.subgraphs import RunbookGradeDecision, RunbookQueryRewrite


def _build_payment_models(
    *,
    incident_id: str,
    planner_drafts: list[dict[str, Any]],
) -> tuple[
    ScriptedToolChatModel,
    ScriptedToolChatModel,
    ScriptedToolChatModel,
    ScriptedToolChatModel,
]:
    triage_model = ScriptedToolChatModel.from_messages(
        [],
        structured_responses=[
            TriageBrief(
                incident_id=incident_id,
                service="payment-gateway",
                severity="P0",
                suspected_domain="database-connection-pool",
                recalled_postmortems=[],
                investigation_focus=["核查近期发布版本与错误日志", "匹配连接池耗尽回滚手册"],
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
                        "id": "call_pay_h",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="payment-gateway 当前 v2.18.4 处于 critical，P99=1920ms。"),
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
                summary="发布 v2.18.4 后连接池耗尽，状态 critical。",
            )
        ],
    )
    runbook_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content=RunbookGradeDecision(
                    relevant=True,
                    confidence=0.95,
                    gap_note="",
                    recommended_action="rollback_release",
                    key_steps=["立即执行 rollback_release 回滚至 v2.18.3 并复验健康"],
                    summary="命中支付网关连接池耗尽 Runbook。",
                ).model_dump_json()
            )
        ]
    )
    planner_model = ScriptedToolChatModel.from_messages(
        [AIMessage(content=json.dumps(draft, ensure_ascii=False)) for draft in planner_drafts]
    )
    return triage_model, telemetry_model, runbook_model, planner_model


class TestHITLClosedLoop:
    """工单 #40 完整后半程受控闭环与记忆门控端到端测试。"""

    async def test_standard_approve_invalid_resume_health_flip_and_memory_recall(
        self,
        isolated_local_settings: Settings,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("LANGGRAPH_STRICT_MSGPACK", "true")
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
            triage_m, tele_m, rb_m, plan_m = _build_payment_models(
                incident_id="INC-HITL-001",
                planner_drafts=[
                    {
                        "action": "rollback_release",
                        "params": {"target_version": "v2.18.3"},
                        "risk_level": "high",
                        "requires_execution": True,
                        "rationale": "v2.18.4 导致连接池耗尽，首选回滚至稳定版 v2.18.3。",
                        "rollback_steps": ["若指标未收敛立即升级支付架构主值班人"],
                    }
                ],
            )
            graph = build_opspilot_graph(
                runtime=runtime,
                triage_model=triage_m,
                telemetry_model=tele_m,
                runbook_model=rb_m,
                planner_model=plan_m,
                enable_hitl=True,
            )
            alert = IncidentAlert(
                incident_id="INC-HITL-001",
                service="payment-gateway",
                alert_summary="payment-gateway 发布 v2.18.4 后出现 ERR_PG_POOL_EXHAUSTED",
                severity="P0",
            )
            config = {"configurable": {"thread_id": "opspilot:INC-HITL-001"}}

            first_result = await graph.ainvoke(
                {
                    "incident_id": alert.incident_id,
                    "tenant_id": alert.tenant_id,
                    "alert": alert.model_dump(mode="json"),
                    "plan_version": 0,
                    "replan_count": 0,
                    "max_replan": 2,
                    "trace_log": [],
                },
                config=config,
            )
            assert "__interrupt__" in first_result

            # 中断挂起期严格零副作用：遥测服务仍为 critical
            health_tool = runtime.get_tool("telemetry", "get_service_health")
            mid_health = extract_mcp_json_payload(
                await health_tool.ainvoke({"service": "payment-gateway"})
            )
            assert mid_health["health_status"] == "critical"

            # 非法恢复载荷 1：reject 缺少必填 reason -> ValidationError 且 is_invalid_resume=True
            with pytest.raises(ValidationError) as exc_info:
                await graph.ainvoke(
                    Command(resume={"action": "reject", "reviewer": "sre-lead", "reason": "  "}),
                    config=config,
                )
            assert is_invalid_resume(exc_info.value) is True

            # 非法恢复载荷 2：edit 含非白名单键 -> 拦截且检查点仍挂起在中断态
            with pytest.raises(ValidationError) as exc_info_2:
                await graph.ainvoke(
                    Command(
                        resume={
                            "action": "edit",
                            "reviewer": "sre-lead",
                            "edited_params": {"shell_cmd": "whoami"},
                        }
                    ),
                    config=config,
                )
            assert is_invalid_resume(exc_info_2.value) is True

            # 非法恢复载荷 3：动作参数键跨动作越界与取值越界 -> 均经 response_schema 拦截无损重填
            for bad_params in ({"replicas": 8}, {"target_version": "bad-ver"}):
                with pytest.raises(ValidationError) as exc_info_scoped:
                    await graph.ainvoke(
                        Command(
                            resume={
                                "action": "edit",
                                "reviewer": "sre-lead",
                                "edited_params": bad_params,
                            }
                        ),
                        config=config,
                    )
                assert is_invalid_resume(exc_info_scoped.value) is True
            paused_state = await graph.aget_state(config)
            assert paused_state.interrupts

            # 合法批准恢复 -> 双重幂等执行 -> 遥测健康翻转 -> 复盘写入长期记忆
            final_result = await graph.ainvoke(
                Command(
                    resume={
                        "action": "approve",
                        "reviewer": "sre-lead",
                        "reason": "同意回滚至稳定基线 v2.18.3",
                    }
                ),
                config=config,
            )
            assert "__interrupt__" not in final_result
            receipt = ExecutionReceipt.model_validate(final_result["execution_receipt"])
            assert receipt.idempotency_key == "INC-HITL-001:v1"
            assert receipt.execution_count == 1
            assert receipt.deduplicated is False
            assert receipt.health_verification.before_status == "critical"
            assert receipt.health_verification.after_status == "healthy"
            assert receipt.health_verification.verified_healthy is True

            postmortem = PostmortemReport.model_validate(final_result["postmortem"])
            assert postmortem.status == "resolved"
            assert postmortem.memory_written is True
            assert postmortem.memory_namespace == ["opspilot", "postmortems", "payment-gateway"]

            # 线程 2：新 thread_id 发起告警，验证跨线程语义召回刚写入的 INC-HITL-001 复盘
            t2, tel2, rb2, pl2 = _build_payment_models(
                incident_id="INC-HITL-002",
                planner_drafts=[
                    {
                        "action": "rollback_release",
                        "params": {"target_version": "v2.18.3"},
                        "risk_level": "medium",
                        "requires_execution": True,
                        "rationale": "复用历史复盘经验回滚稳定版本。",
                        "rollback_steps": [],
                    }
                ],
            )
            graph2 = build_opspilot_graph(
                runtime=runtime,
                triage_model=t2,
                telemetry_model=tel2,
                runbook_model=rb2,
                planner_model=pl2,
                enable_hitl=False,
            )
            res2 = await graph2.ainvoke(
                {
                    "incident_id": "INC-HITL-002",
                    "tenant_id": "default",
                    "alert": IncidentAlert(
                        incident_id="INC-HITL-002",
                        service="payment-gateway",
                        alert_summary="payment-gateway 再次报 ERR_PG_POOL_EXHAUSTED 连接池耗尽",
                        severity="P0",
                    ).model_dump(mode="json"),
                    "plan_version": 0,
                    "replan_count": 0,
                    "max_replan": 2,
                    "trace_log": [],
                },
                config={"configurable": {"thread_id": "opspilot:INC-HITL-002"}},
            )
            triage2 = TriageBrief.model_validate(res2["triage"])
            assert "INC-HITL-001" in triage2.recalled_postmortems

    async def test_reject_replan_and_edit_params_take_effect(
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
            triage_m = ScriptedToolChatModel.from_messages(
                [],
                structured_responses=[
                    TriageBrief(
                        incident_id="INC-EDIT-001",
                        service="order-dispatch",
                        severity="P1",
                        suspected_domain="queue-consumer-lag",
                        recalled_postmortems=[],
                        investigation_focus=["排查消费积压与灰度占比"],
                    )
                ],
            )
            tele_m = ScriptedToolChatModel.from_messages(
                [AIMessage(content="order-dispatch degraded, P99=980ms, canary=40%.")],
                structured_responses=[
                    TelemetryFinding(
                        service="order-dispatch",
                        health_status="degraded",
                        p99_latency_ms=980,
                        error_rate_pct=4.6,
                        active_version="v4.5.2",
                        recent_deployment="v4.5.2",
                        key_errors=["ERR_QUEUE_LAG_HIGH"],
                        summary="大促消费积压导致状态 degraded。",
                    )
                ],
            )
            rb_m = ScriptedToolChatModel.from_messages(
                [
                    AIMessage(
                        content=RunbookGradeDecision(
                            relevant=True,
                            confidence=0.92,
                            gap_note="",
                            recommended_action="scale_replicas",
                            key_steps=["收敛副本步长至 6–12 且灰度 <= 30%"],
                            summary="命中订单调度渐进扩容手册。",
                        ).model_dump_json()
                    )
                ]
            )
            plan_m = ScriptedToolChatModel.from_messages(
                [
                    # v1：激进方案将被审批驳回
                    AIMessage(
                        content=json.dumps(
                            {
                                "action": "scale_replicas",
                                "params": {"replicas": 18, "canary_percent": 60},
                                "risk_level": "high",
                                "requires_execution": True,
                                "rationale": "一次性扩至 18 副本以快速消化积压。",
                                "rollback_steps": ["异常时执行 drain_canary"],
                            },
                            ensure_ascii=False,
                        )
                    ),
                    # v2：收到驳回理由后收敛，但仍由审批人进一步 edit 微调
                    AIMessage(
                        content=json.dumps(
                            {
                                "action": "scale_replicas",
                                "params": {"replicas": 10, "canary_percent": 30},
                                "risk_level": "medium",
                                "requires_execution": True,
                                "rationale": "根据驳回理由下调至 10 副本、30% 灰度。",
                                "rollback_steps": ["异常时执行 drain_canary"],
                            },
                            ensure_ascii=False,
                        )
                    ),
                ]
            )

            decisions = iter(
                [
                    {
                        "action": "reject",
                        "reviewer": "sre-lead",
                        "reason": "18 副本与 60% 灰度过激，会打满下游库存连接，请收敛参数",
                    },
                    {
                        "action": "edit",
                        "reviewer": "sre-lead",
                        "edited_params": {"replicas": 8, "canary_percent": 20},
                        "reason": "进一步微调至 8 副本与 20% 灰度放行",
                    },
                ]
            )

            report = await run_incident_workflow(
                alert=IncidentAlert(
                    incident_id="INC-EDIT-001",
                    service="order-dispatch",
                    alert_summary="order-dispatch 大促积压报 ERR_QUEUE_LAG_HIGH",
                    severity="P1",
                ),
                runtime=runtime,
                decision_provider=lambda _payload, _round: next(decisions),
                triage_model=triage_m,
                telemetry_model=tele_m,
                runbook_model=rb_m,
                planner_model=plan_m,
            )

            assert report.replan_count == 1
            assert report.plan.plan_version == 2
            assert report.plan.idempotency_key == "INC-EDIT-001:v2"
            assert report.plan.params == {"replicas": 8, "canary_percent": 20}
            # 确认重规划模型第 2 轮调用确实收到了首轮人工驳回理由
            assert len(plan_m.invocations) == 2
            replan_prompt_text = "\n".join(str(m.content) for m in plan_m.invocations[1])
            assert "18 副本与 60% 灰度过激" in replan_prompt_text
            assert report.execution_receipt is not None
            assert report.execution_receipt.applied_params == {"replicas": 8, "canary_percent": 20}
            assert report.execution_receipt.health_verification.before_status == "degraded"
            assert report.execution_receipt.health_verification.after_status == "healthy"
            assert report.postmortem.status == "resolved"
            assert report.postmortem.memory_written is True

    async def test_replan_limit_aborts_without_execution_or_memory_pollution(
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
            draft = {
                "action": "rollback_release",
                "params": {"target_version": "v2.18.3"},
                "risk_level": "high",
                "requires_execution": True,
                "rationale": "建议回滚至 v2.18.3 止血。",
                "rollback_steps": [],
            }
            triage_m, tele_m, rb_m, plan_m = _build_payment_models(
                incident_id="INC-ABORT-001",
                planner_drafts=[draft, draft, draft],
            )
            report = await run_incident_workflow(
                alert=IncidentAlert(
                    incident_id="INC-ABORT-001",
                    service="payment-gateway",
                    alert_summary="payment-gateway 报 ERR_PG_POOL_EXHAUSTED",
                    severity="P0",
                ),
                runtime=runtime,
                decision_provider=lambda payload, idx: {
                    "action": "reject",
                    "reviewer": "change-board",
                    "reason": (
                        f"第 {idx} 轮驳回：当前窗口禁止生产变更（v{payload['plan_version']}）"
                    ),
                },
                triage_model=triage_m,
                telemetry_model=tele_m,
                runbook_model=rb_m,
                planner_model=plan_m,
            )

            assert report.replan_count == 2
            assert report.plan.plan_version == 3
            assert report.execution_receipt is None
            assert report.postmortem.status == "aborted"
            assert report.postmortem.memory_written is False

            # 严守零副作用与零记忆污染
            health_tool = runtime.get_tool("telemetry", "get_service_health")
            still_critical = extract_mcp_json_payload(
                await health_tool.ainvoke({"service": "payment-gateway"})
            )
            assert still_critical["health_status"] == "critical"
            stored = await runtime.store.asearch(
                postmortem_memory_namespace("payment-gateway"),
                query="ERR_PG_POOL_EXHAUSTED",
                limit=5,
            )
            assert stored == []

    async def test_double_idempotency_across_cache_and_sqlite_ledger(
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
            triage_m, tele_m, rb_m, plan_m = _build_payment_models(
                incident_id="INC-IDEM-001",
                planner_drafts=[
                    {
                        "action": "rollback_release",
                        "params": {"target_version": "v2.18.3"},
                        "risk_level": "high",
                        "requires_execution": True,
                        "rationale": "回滚至 v2.18.3 止血。",
                        "rollback_steps": [],
                    }
                ],
            )
            first_report = await run_incident_workflow(
                alert=IncidentAlert(
                    incident_id="INC-IDEM-001",
                    service="payment-gateway",
                    alert_summary="payment-gateway 报 ERR_PG_POOL_EXHAUSTED",
                    severity="P0",
                ),
                runtime=runtime,
                decision_provider=lambda _p, _i: {
                    "action": "approve",
                    "reviewer": "sre-lead",
                    "reason": "批准首次回滚",
                },
                triage_model=triage_m,
                telemetry_model=tele_m,
                runbook_model=rb_m,
                planner_model=plan_m,
            )
            assert first_report.execution_receipt is not None
            assert first_report.execution_receipt.execution_count == 1
            assert first_report.execution_receipt.deduplicated is False

            # 重放 1：命中第一道防线（AsyncCacheBackend 幂等缓存）
            t2, tel2, rb2, pl2 = _build_payment_models(
                incident_id="INC-IDEM-001",
                planner_drafts=[
                    {
                        "action": "rollback_release",
                        "params": {"target_version": "v2.18.3"},
                        "risk_level": "high",
                        "requires_execution": True,
                        "rationale": "并发重放测试。",
                        "rollback_steps": [],
                    }
                ],
            )
            replay_cache = await run_incident_workflow(
                alert=IncidentAlert(
                    incident_id="INC-IDEM-001",
                    service="payment-gateway",
                    alert_summary="payment-gateway 报 ERR_PG_POOL_EXHAUSTED",
                    severity="P0",
                ),
                runtime=runtime,
                thread_id="opspilot:INC-IDEM-001:replay-cache",
                decision_provider=lambda _p, _i: {
                    "action": "approve",
                    "reviewer": "sre-lead",
                    "reason": "重放测试",
                },
                triage_model=t2,
                telemetry_model=tel2,
                runbook_model=rb2,
                planner_model=pl2,
            )
            assert replay_cache.execution_receipt is not None
            assert replay_cache.execution_receipt.execution_count == 1
            assert replay_cache.execution_receipt.deduplicated is True
            assert any("命中缓存幂等去重" in line for line in replay_cache.trace_log)

            # 重放 2：清空第一道缓存（注意带 idempotency: 子命名空间），实证第二道 SQLite 账本生效
            deleted = await runtime.cache_backend.delete(
                "idempotency:opspilot:exec:INC-IDEM-001:v1"
            )
            assert deleted is True
            assert (
                await runtime.cache_backend.get_idempotency("opspilot:exec:INC-IDEM-001:v1") is None
            )
            t3, tel3, rb3, pl3 = _build_payment_models(
                incident_id="INC-IDEM-001",
                planner_drafts=[
                    {
                        "action": "rollback_release",
                        "params": {"target_version": "v2.18.3"},
                        "risk_level": "high",
                        "requires_execution": True,
                        "rationale": "SQLite 账本重演兜底测试。",
                        "rollback_steps": [],
                    }
                ],
            )
            replay_ledger = await run_incident_workflow(
                alert=IncidentAlert(
                    incident_id="INC-IDEM-001",
                    service="payment-gateway",
                    alert_summary="payment-gateway 报 ERR_PG_POOL_EXHAUSTED",
                    severity="P0",
                ),
                runtime=runtime,
                thread_id="opspilot:INC-IDEM-001:replay-ledger",
                decision_provider=lambda _p, _i: {
                    "action": "approve",
                    "reviewer": "sre-lead",
                    "reason": "账本重演测试",
                },
                triage_model=t3,
                telemetry_model=tel3,
                runbook_model=rb3,
                planner_model=pl3,
            )
            assert replay_ledger.execution_receipt is not None
            assert replay_ledger.execution_receipt.execution_count == 1
            assert replay_ledger.execution_receipt.deduplicated is True
            assert not any("命中缓存幂等去重" in line for line in replay_ledger.trace_log)
            assert "命中 SQLite 幂等账本去重缓存" in replay_ledger.execution_receipt.note

    async def test_change_executor_concurrent_lock_blocks_and_failure_releases_lock(
        self,
        isolated_local_settings: Settings,
        tmp_path: Path,
    ) -> None:
        """验证并发锁拦截与 MCP 执行失败后精准释放 idempotency: 锁支持立即重试。"""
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
            lock_key = "opspilot:exec:INC-LOCK-001:v1"
            assert await runtime.cache_backend.acquire_idempotency(lock_key) is True

            # 1. 并发锁占用中：立即拒绝重复下发且零副作用
            t1, tel1, rb1, pl1 = _build_payment_models(
                incident_id="INC-LOCK-001",
                planner_drafts=[
                    {
                        "action": "rollback_release",
                        "params": {"target_version": "v2.18.3"},
                        "risk_level": "high",
                        "requires_execution": True,
                        "rationale": "并发竞争测试。",
                        "rollback_steps": [],
                    }
                ],
            )
            with pytest.raises(RuntimeError, match="并发执行中"):
                await run_incident_workflow(
                    alert=IncidentAlert(
                        incident_id="INC-LOCK-001",
                        service="payment-gateway",
                        alert_summary="payment-gateway 报 ERR_PG_POOL_EXHAUSTED",
                        severity="P0",
                    ),
                    runtime=runtime,
                    thread_id="opspilot:INC-LOCK-001:busy",
                    decision_provider=lambda _p, _i: {
                        "action": "approve",
                        "reviewer": "sre-lead",
                        "reason": "并发测试",
                    },
                    triage_model=t1,
                    telemetry_model=tel1,
                    runbook_model=rb1,
                    planner_model=pl1,
                )
            assert await runtime.cache_backend.delete(f"idempotency:{lock_key}") is True

            # 2. changeops-mcp 返回错误（target_version 格式非法）-> 异常自动释放锁，随后重试成功
            t2, tel2, rb2, pl2 = _build_payment_models(
                incident_id="INC-LOCK-001",
                planner_drafts=[
                    {
                        "action": "rollback_release",
                        "params": {"target_version": "invalid-ver"},
                        "risk_level": "high",
                        "requires_execution": True,
                        "rationale": "故意构造非法版本触发 changeops-mcp 拒绝。",
                        "rollback_steps": [],
                    }
                ],
            )
            with pytest.raises(RuntimeError, match="changeops-mcp"):
                await run_incident_workflow(
                    alert=IncidentAlert(
                        incident_id="INC-LOCK-001",
                        service="payment-gateway",
                        alert_summary="payment-gateway 报 ERR_PG_POOL_EXHAUSTED",
                        severity="P0",
                    ),
                    runtime=runtime,
                    thread_id="opspilot:INC-LOCK-001:fail",
                    decision_provider=lambda _p, _i: {
                        "action": "approve",
                        "reviewer": "sre-lead",
                        "reason": "演练 MCP 失败释放锁",
                    },
                    triage_model=t2,
                    telemetry_model=tel2,
                    runbook_model=rb2,
                    planner_model=pl2,
                )
            # 异常后锁必须已真正清除，而非残留 300s
            assert await runtime.cache_backend.get_idempotency(lock_key) is None

            # 3. 修复参数后立即重试同一幂等键，顺利执行闭环
            t3, tel3, rb3, pl3 = _build_payment_models(
                incident_id="INC-LOCK-001",
                planner_drafts=[
                    {
                        "action": "rollback_release",
                        "params": {"target_version": "v2.18.3"},
                        "risk_level": "high",
                        "requires_execution": True,
                        "rationale": "重试合法稳定版本 v2.18.3。",
                        "rollback_steps": [],
                    }
                ],
            )
            retry_report = await run_incident_workflow(
                alert=IncidentAlert(
                    incident_id="INC-LOCK-001",
                    service="payment-gateway",
                    alert_summary="payment-gateway 报 ERR_PG_POOL_EXHAUSTED",
                    severity="P0",
                ),
                runtime=runtime,
                thread_id="opspilot:INC-LOCK-001:retry",
                decision_provider=lambda _p, _i: {
                    "action": "approve",
                    "reviewer": "sre-lead",
                    "reason": "锁释放后重试放行",
                },
                triage_model=t3,
                telemetry_model=tel3,
                runbook_model=rb3,
                planner_model=pl3,
            )
            assert retry_report.execution_receipt is not None
            assert retry_report.execution_receipt.execution_count == 1
            assert retry_report.postmortem.status == "resolved"

    async def test_ungrounded_alert_escalates_without_interrupt_or_memory_write(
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
            triage_m = ScriptedToolChatModel.from_messages(
                [],
                structured_responses=[
                    TriageBrief(
                        incident_id="INC-ESC-001",
                        service="inventory-service",
                        severity="P1",
                        suspected_domain="unknown-clock-drift",
                        recalled_postmortems=[],
                        investigation_focus=["核查库存健康与升级准则"],
                    )
                ],
            )
            tele_m = ScriptedToolChatModel.from_messages(
                [AIMessage(content="inventory-service degraded, no recent deploy.")],
                structured_responses=[
                    TelemetryFinding(
                        service="inventory-service",
                        health_status="degraded",
                        p99_latency_ms=640,
                        error_rate_pct=2.1,
                        active_version="v1.9.1",
                        recent_deployment="v1.9.1",
                        key_errors=["ERR_UNKNOWN_CLOCK_DRIFT"],
                        summary="未知时钟漂移告警。",
                    )
                ],
            )
            rb_m = ScriptedToolChatModel.from_messages(
                [
                    AIMessage(
                        content=RunbookGradeDecision(
                            relevant=False,
                            confidence=0.2,
                            gap_note="未知时钟漂移无对应手册",
                            recommended_action=None,
                            key_steps=[],
                            summary="未命中有效处置手册。",
                        ).model_dump_json()
                    ),
                    AIMessage(
                        content=RunbookQueryRewrite(
                            rewritten_query="inventory-service 时钟漂移升级准则",
                            reason="确认升级规范",
                        ).model_dump_json()
                    ),
                    AIMessage(
                        content=RunbookGradeDecision(
                            relevant=False,
                            confidence=0.25,
                            gap_note="仍无自动处置步骤",
                            recommended_action=None,
                            key_steps=[],
                            summary="证据不足，转交人工只读升级。",
                        ).model_dump_json()
                    ),
                ]
            )
            plan_m = ScriptedToolChatModel.from_messages(
                [
                    AIMessage(
                        content=json.dumps(
                            {
                                "action": None,
                                "params": {},
                                "risk_level": "medium",
                                "requires_execution": False,
                                "rationale": "缺乏权威 Runbook 证据，跳过变更执行仅人工升级。",
                                "rollback_steps": [],
                            },
                            ensure_ascii=False,
                        )
                    )
                ]
            )

            called_approval = False

            def _should_not_be_called(_payload: dict[str, Any], _idx: int) -> dict[str, Any]:
                nonlocal called_approval
                called_approval = True
                return {"action": "approve", "reviewer": "sre"}

            report = await run_incident_workflow(
                alert=IncidentAlert(
                    incident_id="INC-ESC-001",
                    service="inventory-service",
                    alert_summary="未知跨机房时钟漂移与证书错配",
                    severity="P1",
                ),
                runtime=runtime,
                decision_provider=_should_not_be_called,
                triage_model=triage_m,
                telemetry_model=tele_m,
                runbook_model=rb_m,
                planner_model=plan_m,
            )

            assert called_approval is False
            assert report.interrupt_rounds == 0
            assert report.execution_receipt is None
            assert report.postmortem.status == "escalated"
            assert report.postmortem.memory_written is False
            stored = await runtime.store.asearch(
                postmortem_memory_namespace("inventory-service"),
                query="时钟漂移",
                limit=5,
            )
            assert stored == []

    async def test_unverified_post_change_health_escalates_without_memory_write(
        self,
        isolated_local_settings: Settings,
        tmp_path: Path,
    ) -> None:
        """即便受控变更已执行，若遥测健康复验未恢复 healthy，仍须走 escalated 且禁写记忆。"""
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
            triage_m = ScriptedToolChatModel.from_messages(
                [],
                structured_responses=[
                    TriageBrief(
                        incident_id="INC-UNVERIFIED-001",
                        service="order-dispatch",
                        severity="P1",
                        suspected_domain="queue-consumer-lag",
                        recalled_postmortems=[],
                        investigation_focus=["排查大促积压"],
                    )
                ],
            )
            tele_m = ScriptedToolChatModel.from_messages(
                [AIMessage(content="order-dispatch degraded.")],
                structured_responses=[
                    TelemetryFinding(
                        service="order-dispatch",
                        health_status="degraded",
                        p99_latency_ms=980,
                        error_rate_pct=4.6,
                        active_version="v4.5.2",
                        recent_deployment="v4.5.2",
                        key_errors=["ERR_QUEUE_LAG_HIGH"],
                        summary="消费积压导致服务处于 degraded。",
                    )
                ],
            )
            rb_m = ScriptedToolChatModel.from_messages(
                [
                    AIMessage(
                        content=RunbookGradeDecision(
                            relevant=True,
                            confidence=0.9,
                            gap_note="",
                            recommended_action="scale_replicas",
                            key_steps=["扩容副本并压降灰度"],
                            summary="命中订单调度扩容手册。",
                        ).model_dump_json()
                    )
                ]
            )
            # 故意批准未收敛的高激进参数（replicas=16, canary=50），执行后服务仍为 degraded
            plan_m = ScriptedToolChatModel.from_messages(
                [
                    AIMessage(
                        content=json.dumps(
                            {
                                "action": "scale_replicas",
                                "params": {"replicas": 16, "canary_percent": 50},
                                "risk_level": "high",
                                "requires_execution": True,
                                "rationale": "尝试直接激进扩容测试复验未通过门控。",
                                "rollback_steps": ["立即 drain_canary"],
                            },
                            ensure_ascii=False,
                        )
                    )
                ]
            )
            report = await run_incident_workflow(
                alert=IncidentAlert(
                    incident_id="INC-UNVERIFIED-001",
                    service="order-dispatch",
                    alert_summary="order-dispatch 消费积压",
                    severity="P1",
                ),
                runtime=runtime,
                decision_provider=lambda _p, _i: {
                    "action": "approve",
                    "reviewer": "sre-lead",
                    "reason": "演练健康复验未通过场景",
                },
                triage_model=triage_m,
                telemetry_model=tele_m,
                runbook_model=rb_m,
                planner_model=plan_m,
            )

            assert report.execution_receipt is not None
            assert report.execution_receipt.execution_count == 1
            assert report.execution_receipt.health_verification.verified_healthy is False
            assert report.execution_receipt.health_verification.after_status == "degraded"
            assert report.postmortem.status == "escalated"
            assert report.postmortem.memory_written is False
            stored = await runtime.store.asearch(
                postmortem_memory_namespace("order-dispatch"),
                query="消费积压",
                limit=5,
            )
            assert stored == []


def test_cli_run_mode_all_scenarios_and_abort_fuse_offline(
    isolated_local_settings: Settings,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
) -> None:
    _ = isolated_local_settings

    for scenario, expected_token in (
        ("standard-rollback", "resolved"),
        ("replan-and-edit", "resolved"),
        ("memory-and-escalate", "escalated"),
    ):
        cli_main(
            [
                "--mode",
                "run",
                "--offline",
                "--scenario",
                scenario,
                "--data-dir",
                str(tmp_path / f"cli-{scenario}"),
            ]
        )
        out = capfd.readouterr().out
        assert "OpsPilot" in out
        assert expected_token in out

    cli_main(
        [
            "--mode",
            "run",
            "--offline",
            "--scenario",
            "standard-rollback",
            "--approval-mode",
            "abort-fuse",
            "--data-dir",
            str(tmp_path / "cli-abort"),
        ]
    )
    abort_out = capfd.readouterr().out
    assert "aborted" in abort_out

    # 验证 auto-approve 与自定义 thread-id 中的非回环 IP 脱敏保护
    cli_main(
        [
            "--mode",
            "run",
            "--offline",
            "--scenario",
            "standard-rollback",
            "--approval-mode",
            "auto-approve",
            "--thread-id",
            "opspilot:auto:10.99.88.77",
            "--data-dir",
            str(tmp_path / "cli-auto"),
        ]
    )
    auto_out = capfd.readouterr().out
    assert "resolved" in auto_out
    assert "10.99.88.77" not in auto_out


def test_cli_interactive_approval_recovers_from_invalid_input(
    isolated_local_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """验证交互式审批：非法输入脱敏重填后放行，且离线交互连驳 2 次平滑熔断不崩。"""
    _ = isolated_local_settings
    answers = iter(
        [
            "reject",
            "sre-oncall",
            "",  # 缺失驳回理由 -> 校验失败原地重填
            "edit",
            "sre-oncall",
            "尝试跨动作编辑且夹带内网地址 192.168.77.66",
            '{"replicas": 8}',  # rollback_release 不允许 replicas -> 脱敏提示并原地重填
            "approve",
            "sre-oncall",
            "核验通过，执行回滚",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    cli_main(
        [
            "--mode",
            "run",
            "--offline",
            "--scenario",
            "standard-rollback",
            "--approval-mode",
            "interactive",
            "--thread-id",
            "opspilot:cli-interactive-demo",
            "--data-dir",
            str(tmp_path / "cli-interactive"),
        ]
    )
    out = capfd.readouterr().out
    assert "审批载荷校验未通过" in out
    assert "192.168.77.66" not in out
    assert "resolved" in out
    assert "opspilot:cli-interactive-demo" in out

    # 离线交互连续驳回 3 轮（v1 -> v2 -> v3）正常触发 max_replan=2 熔断
    reject_answers = iter(
        [
            "reject",
            "sre-lead",
            "第 1 轮驳回重规划",
            "reject",
            "sre-lead",
            "第 2 轮驳回重规划",
            "reject",
            "sre-lead",
            "第 3 轮触发熔断中止",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(reject_answers))
    cli_main(
        [
            "--mode",
            "run",
            "--offline",
            "--scenario",
            "standard-rollback",
            "--approval-mode",
            "interactive",
            "--data-dir",
            str(tmp_path / "cli-interactive-abort"),
        ]
    )
    abort_interactive_out = capfd.readouterr().out
    assert "aborted" in abort_interactive_out


@pytest.mark.live
async def test_live_hitl_closed_loop_with_dashscope(tmp_path: Path) -> None:
    """真网冒烟：显式锁定本地存储，用真实阿里云百炼跑通审批、回滚、复验与记忆回写全闭环。"""
    base_settings = get_settings()
    if base_settings.resolve_llm_api_key() is None and not os.getenv("DASHSCOPE_API_KEY"):
        pytest.skip("未配置 DASHSCOPE_API_KEY / LLM_API_KEY，跳过真网冒烟测试。")

    local_only = base_settings.model_copy(
        update={
            "storage_backend_mode": "local",
            "storage_local_dir": tmp_path / "live-hitl-data",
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
        report = await run_incident_workflow(
            alert=IncidentAlert(
                incident_id="INC-LIVE-HITL-01",
                service="payment-gateway",
                alert_summary=(
                    "payment-gateway 发布 v2.18.4 后报 ERR_PG_POOL_EXHAUSTED 与 P99 飙升"
                ),
                severity="P0",
            ),
            runtime=runtime,
            decision_provider=lambda payload, _idx: {
                "action": "approve",
                "reviewer": "live-smoke-sre",
                "reason": f"真网验收批准 v{payload['plan_version']} 方案",
            },
        )
        assert report.interrupt_rounds >= 1
        assert report.execution_receipt is not None
        assert report.execution_receipt.execution_count == 1
        assert report.execution_receipt.health_verification.verified_healthy is True
        assert report.postmortem.status == "resolved"
        assert report.postmortem.memory_written is True
