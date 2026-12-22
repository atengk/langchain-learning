"""OpsPilot 5 节点全异步主干状态机与 Send 双并行专家子图编排。

拓扑结构（遵循 ADR-0005）：
  START -> triage_supervisor (fast + 跨线程语义回忆)
    --[Send 并行扇出]--> telemetry_investigator (状态隔离编译子图)
                     --> runbook_researcher    (状态隔离编译子图)
    --[自动汇聚]-------> remediation_planner   (smart 版本化受控应急规划)
                     --> approval_gate         (工单 #39 骨架分流 / 工单 #40 完整 HITL)
                     --> change_executor       (工单 #39 零副作用占位 / 工单 #40 双重幂等)
                     --> postmortem_writer     (工单 #39 升级摘要 / 工单 #40 完整复盘与记忆门控)
                     --> END

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from typing import Any, Literal

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.prompt_values import ChatPromptValue
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, Send
from pydantic import BaseModel, Field

from langchain_learning import get_chat_model
from opspilot.runtime import OpsPilotRuntime
from opspilot.schemas import (
    ACTION_ALLOWED_PARAM_KEYS,
    ChangeAction,
    IncidentAlert,
    OpsPilotState,
    RemediationPlan,
    RiskLevel,
    RunbookEvidence,
    ServiceId,
    TelemetryFinding,
    TriageBrief,
    WorkflowStatus,
)
from opspilot.subgraphs import (
    build_runbook_researcher_subgraph,
    build_telemetry_investigator_subgraph,
)

EXPECTED_GRAPH_NODES: frozenset[str] = frozenset(
    {
        "triage_supervisor",
        "telemetry_investigator",
        "runbook_researcher",
        "remediation_planner",
        "approval_gate",
        "change_executor",
        "postmortem_writer",
    }
)

_TRIAGE_SYSTEM_PROMPT = (
    "你是 OpsPilot 故障应急分诊编排主管。请结合告警事件与历史成功复盘回忆（如有），"
    "快速归类疑似故障域并列出 2 条精炼排查要点（每条不超过 24 字）。"
)

_PLANNER_SYSTEM_PROMPT = (
    "你是 OpsPilot 资深生产变更规划架构师。请严格综合【告警事件】、【历史复盘】、【遥测结论】、"
    "【Runbook 证据】以及【历史驳回理由（如有）】，输出结构化应急方案草案 `RemediationDraft`。\n"
    "安全红线：\n"
    "1. 仅允许选用 4 类受控动作：rollback_release / scale_replicas / "
    "update_pool_config / drain_canary；\n"
    "2. 若 Runbook 证据显示 grounded=false 且无权威受控止血依据，必须设置 requires_execution=false "
    "且 action=null，走只读人工升级；\n"
    "3. 若收到上一轮人工驳回理由，必须针对性收敛激进参数并明确标注回滚步骤；\n"
    "4. rollback_release 仅传 target_version；scale_replicas 仅传 replicas 与 canary_percent；"
    "update_pool_config 仅传 pool_size 与 rate_limit_rps；drain_canary 仅传 canary_percent=0；\n"
    "5. rationale 控制在 70 字以内精炼中文，直指根因与选型依据。"
)


def postmortem_memory_namespace(service: ServiceId) -> tuple[str, str, str]:
    """返回指定微服务在长期记忆存储中的规范化复盘命名空间。"""
    return ("opspilot", "postmortems", service)


class RemediationDraft(BaseModel):
    """应急规划节点由高能力模型生成的版本前草案（版本号与幂等键由代码确定性注入）。"""

    action: ChangeAction | None = Field(default=None)
    params: dict[str, Any] = Field(default_factory=dict)
    risk_level: RiskLevel = Field(default="medium")
    requires_execution: bool = Field(default=True)
    rationale: str = Field(min_length=4)
    rollback_steps: list[str] = Field(default_factory=list)


class IncidentPlanningReport(BaseModel):
    """工单 #39 端到端并行排查与应急规划结果快照（供 CLI 渲染与回归断言）。"""

    alert: IncidentAlert
    triage: TriageBrief
    telemetry: TelemetryFinding
    runbook: RunbookEvidence
    plan: RemediationPlan
    status: WorkflowStatus | Literal["awaiting_approval"]
    custom_events: list[dict[str, Any]] = Field(default_factory=list)
    trace_log: list[str] = Field(default_factory=list)


def _emit_stage(stage: str, percent: int, detail: str, **extra: Any) -> None:
    """经 LangGraph 原生 custom 通道安全发射阶段进度事件。"""
    writer = get_stream_writer()
    writer({"stage": stage, "percent": percent, "detail": detail, **extra})


# region opspilot-main-graph
def build_opspilot_graph(
    *,
    runtime: OpsPilotRuntime,
    triage_model: BaseChatModel | None = None,
    telemetry_model: BaseChatModel | None = None,
    runbook_model: BaseChatModel | None = None,
    planner_model: BaseChatModel | None = None,
    tool_call_limit: int = 5,
    max_runbook_rewrites: int = 1,
    attach_persistence: bool = True,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """构建 5 节点全异步主干 + `Send` 双并行状态隔离专家子图的 OpsPilot 核心状态机。"""
    cfg = runtime.settings
    fast_default = (
        get_chat_model(tier="fast", thinking=False, settings=cfg)
        if (triage_model is None or telemetry_model is None or runbook_model is None)
        else None
    )
    active_triage_model = triage_model or fast_default
    active_telemetry_model = telemetry_model or fast_default
    active_runbook_model = runbook_model or fast_default
    active_planner_model = planner_model or get_chat_model(
        tier="smart",
        thinking=False,
        settings=cfg,
    )
    assert active_triage_model is not None
    assert active_telemetry_model is not None
    assert active_runbook_model is not None

    triage_chain = active_triage_model.with_structured_output(TriageBrief)
    planner_chain = active_planner_model.with_structured_output(RemediationDraft)

    telemetry_subgraph = build_telemetry_investigator_subgraph(
        telemetry_tools=runtime.get_tools_by_server("telemetry"),
        model=active_telemetry_model,
        settings=cfg,
        tool_call_limit=tool_call_limit,
    )
    runbook_subgraph = build_runbook_researcher_subgraph(
        knowledge_base=runtime.knowledge_base,
        reranker=runtime.reranker,
        model=active_runbook_model,
        settings=cfg,
        max_rewrites=max_runbook_rewrites,
    )

    async def triage_supervisor(state: OpsPilotState) -> dict[str, Any]:
        """主干节点 1：规范化告警、跨线程语义回忆历史成功复盘并产出分诊单。"""
        alert = IncidentAlert.model_validate(state["alert"])
        ns = postmortem_memory_namespace(alert.service)
        recalled_ids: list[str] = []
        recalled_snippets: list[str] = []

        if runtime.store is not None:
            hits = await runtime.store.asearch(ns, query=alert.alert_summary, limit=3)
            for item in hits:
                recalled_ids.append(str(item.key))
                text = str(item.value.get("text", "")).strip()
                if text:
                    recalled_snippets.append(f"[{item.key}] {text}")

        _emit_stage(
            "triage_supervisor",
            15,
            f"已受理 {alert.service}（{alert.severity}）告警，召回 {len(recalled_ids)} 条历史复盘",
            service=alert.service,
            recalled_count=len(recalled_ids),
        )

        memory_block = "\n".join(recalled_snippets) if recalled_snippets else "（暂无历史复盘记录）"
        raw_triage = await triage_chain.ainvoke(
            ChatPromptValue(
                messages=[
                    SystemMessage(content=_TRIAGE_SYSTEM_PROMPT),
                    HumanMessage(
                        content=(
                            f"告警单号：{alert.incident_id}\n"
                            f"目标微服务：{alert.service}（级别：{alert.severity}）\n"
                            f"告警摘要：{alert.alert_summary}\n\n"
                            f"【长期记忆语义回忆】\n{memory_block}"
                        )
                    ),
                ]
            )
        )
        triage = (
            raw_triage
            if isinstance(raw_triage, TriageBrief)
            else TriageBrief.model_validate(raw_triage)
        )
        # 仅以长期记忆存储实际召回的键为权威来源，防止模型编造或拼入长摘要重复展示
        triage = triage.model_copy(
            update={
                "incident_id": alert.incident_id,
                "service": alert.service,
                "severity": alert.severity,
                "recalled_postmortems": list(dict.fromkeys(recalled_ids)),
            }
        )
        return {
            "incident_id": alert.incident_id,
            "tenant_id": alert.tenant_id,
            "triage": triage.model_dump(mode="json"),
            "trace_log": [
                f"[triage_supervisor] 故障域={triage.suspected_domain}，"
                f"历史回忆={len(triage.recalled_postmortems)} 条 -> Send 并行扇出双专家子图"
            ],
        }

    def fanout_investigators(state: OpsPilotState) -> list[Send]:
        """条件边：经 Send 并行扇出至遥测调查与处置手册调研两路状态隔离专家子图。"""
        triage = TriageBrief.model_validate(state["triage"])
        shared_payload = {
            "alert": state["alert"],
            "focus": list(triage.investigation_focus),
        }
        return [
            Send("telemetry_investigator", shared_payload),
            Send("runbook_researcher", shared_payload),
        ]

    async def telemetry_investigator(branch_input: dict[str, Any]) -> dict[str, Any]:
        """并行隔离适配节点 A：运行遥测编译子图并仅投影公开 `TelemetryFinding`。"""
        alert = IncidentAlert.model_validate(branch_input["alert"])
        _emit_stage(
            "telemetry_investigator",
            35,
            f"正在经 telemetry-mcp 并行采集 {alert.service} 指标、错误日志与近期发布",
            service=alert.service,
        )
        sub_result = await telemetry_subgraph.ainvoke(
            {
                "alert": branch_input["alert"],
                "focus": list(branch_input.get("focus") or []),
            }
        )
        finding = TelemetryFinding.model_validate(sub_result["telemetry_finding"])
        return {
            "telemetry": finding.model_dump(mode="json"),
            "trace_log": [
                f"[telemetry_investigator] health={finding.health_status}, "
                f"p99={finding.p99_latency_ms}ms, version={finding.active_version}"
            ],
        }

    async def runbook_researcher(branch_input: dict[str, Any]) -> dict[str, Any]:
        """并行隔离适配节点 B：运行 Agentic RAG 编译子图并仅投影公开 `RunbookEvidence`。"""
        alert = IncidentAlert.model_validate(branch_input["alert"])
        _emit_stage(
            "runbook_researcher",
            45,
            f"正在检索 Milvus 向量知识库并执行 {alert.service} 处置手册相关性校验",
            service=alert.service,
        )
        sub_result = await runbook_subgraph.ainvoke(
            {
                "alert": branch_input["alert"],
                "focus": list(branch_input.get("focus") or []),
            }
        )
        evidence = RunbookEvidence.model_validate(sub_result["runbook_evidence"])
        return {
            "runbook": evidence.model_dump(mode="json"),
            "trace_log": [
                f"[runbook_researcher] grounded={evidence.grounded}, "
                f"citations={len(evidence.citations)}, action={evidence.recommended_action}"
            ],
        }

    # endregion opspilot-main-graph

    # region remediation-planner
    async def remediation_planner(state: OpsPilotState) -> dict[str, Any]:
        """主干节点 2：高能力模型汇总双并行专家证据，生成版本化强类型受控应急方案。"""
        alert = IncidentAlert.model_validate(state["alert"])
        triage = TriageBrief.model_validate(state["triage"])
        telemetry = TelemetryFinding.model_validate(state["telemetry"])
        runbook = RunbookEvidence.model_validate(state["runbook"])
        next_version = int(state.get("plan_version", 0)) + 1
        rejection_reason = str(state.get("last_rejection_reason") or "").strip()

        _emit_stage(
            "remediation_planner",
            65,
            f"正在综合双专家证据制定 {alert.service} v{next_version} 应急处置方案",
            plan_version=next_version,
        )

        citation_lines = (
            ", ".join(c.format_ref() for c in runbook.citations)
            if runbook.citations
            else "（无权威引用）"
        )
        prompt_lines = [
            f"告警单号：{alert.incident_id} | 服务：{alert.service} | 级别：{alert.severity}",
            f"告警摘要：{alert.alert_summary}",
            f"历史复盘回忆：{', '.join(triage.recalled_postmortems) or '无'}",
            (
                f"遥测结论：health={telemetry.health_status}, p99={telemetry.p99_latency_ms}ms, "
                f"error_rate={telemetry.error_rate_pct}%, version={telemetry.active_version}, "
                f"errors={', '.join(telemetry.key_errors) or '无'} | {telemetry.summary}"
            ),
            (
                f"Runbook 证据：grounded={runbook.grounded}, confidence={runbook.confidence}, "
                f"recommended_action={runbook.recommended_action}, citations={citation_lines} | "
                f"{runbook.summary}"
            ),
            f"当前方案版本号：v{next_version}",
        ]
        if rejection_reason:
            prompt_lines.append(f"上一轮人工审批驳回理由：{rejection_reason}")
            prompt_lines.append("请严格结合驳回理由下调风险参数并重新制定稳妥方案。")

        raw_draft = await planner_chain.ainvoke(
            ChatPromptValue(
                messages=[
                    SystemMessage(content=_PLANNER_SYSTEM_PROMPT),
                    HumanMessage(content="\n".join(prompt_lines)),
                ]
            )
        )
        draft = (
            raw_draft
            if isinstance(raw_draft, RemediationDraft)
            else RemediationDraft.model_validate(raw_draft)
        )

        # 低置信安全兜底：Runbook 无有效依据时严禁擅自下发自动生产变更，并按白名单收口参数
        requires_execution = draft.requires_execution and runbook.grounded
        action = draft.action if requires_execution else None
        if requires_execution and action is None:
            requires_execution = False
        if requires_execution and action is not None:
            allowed_keys = ACTION_ALLOWED_PARAM_KEYS[action]
            params = {k: v for k, v in draft.params.items() if k in allowed_keys}
        else:
            params = {}

        plan = RemediationPlan(
            incident_id=alert.incident_id,
            plan_version=next_version,
            idempotency_key=f"{alert.incident_id}:v{next_version}",
            service=alert.service,
            action=action,
            params=params,
            risk_level=draft.risk_level,
            requires_execution=requires_execution,
            rationale=draft.rationale,
            rollback_steps=list(draft.rollback_steps),
        )
        return {
            "plan_version": next_version,
            "plan": plan.model_dump(mode="json"),
            "trace_log": [
                f"[remediation_planner] 生成 v{next_version} 方案"
                f"（requires_execution={plan.requires_execution}, action={plan.action}, "
                f"key={plan.idempotency_key}）"
            ],
        }

    # endregion remediation-planner

    async def approval_gate(
        state: OpsPilotState,
    ) -> Command[Literal["change_executor", "postmortem_writer", "__end__"]]:
        """主干节点 3（工单 #39 骨架）：低置信只读升级直达复盘；待审批方案零副作用暂停收口。"""
        # TODO(Ateng): 工单 #40 替换为原生 interrupt(response_schema=ApprovalDecision) 审批与熔断。
        plan = RemediationPlan.model_validate(state["plan"])
        if not plan.requires_execution:
            _emit_stage(
                "approval_gate",
                80,
                "证据不足或仅需只读升级，跳过变更执行直转复盘报告",
                requires_execution=False,
            )
            return Command(
                goto="postmortem_writer",
                update={
                    "status": "escalated",
                    "trace_log": ["[approval_gate] requires_execution=False -> 分流只读升级"],
                },
            )
        _emit_stage(
            "approval_gate",
            80,
            f"方案 {plan.idempotency_key} 已就绪，等待工单 #40 人工介入审批门控放行",
            requires_execution=True,
        )
        return Command(
            goto=END,
            update={
                "trace_log": [
                    f"[approval_gate] 骨架态挂起待审批（{plan.idempotency_key}，零副作用）"
                ]
            },
        )

    async def change_executor(state: OpsPilotState) -> dict[str, Any]:
        """主干节点 4（工单 #39 零副作用骨架占位，完整双重幂等执行将在工单 #40 落地）。"""
        # TODO(Ateng): 在工单 #40 接入 Redis/内存并发锁 + changeops-mcp SQLite 幂等账本与健康复验。
        return {"trace_log": ["[change_executor] 骨架占位节点（未触发任何副作用）"]}

    async def postmortem_writer(state: OpsPilotState) -> dict[str, Any]:
        """主干节点 5（工单 #39 只读升级收口，完整复盘与 resolved 记忆门控将在工单 #40 落地）。"""
        # TODO(Ateng): 工单 #40 补全全终态结构化 PostmortemReport 与仅 resolved 回写 Memory Store。
        status: WorkflowStatus = state.get("status", "escalated")
        _emit_stage("postmortem_writer", 100, f"已生成终态（{status}）审计摘要", status=status)
        return {
            "status": status,
            "trace_log": [f"[postmortem_writer] 收口终态={status}（记忆回写门控将在 #40 启用）"],
        }

    builder = StateGraph(OpsPilotState)
    builder.add_node("triage_supervisor", triage_supervisor)
    builder.add_node("telemetry_investigator", telemetry_investigator)
    builder.add_node("runbook_researcher", runbook_researcher)
    builder.add_node("remediation_planner", remediation_planner)
    builder.add_node("approval_gate", approval_gate)
    builder.add_node("change_executor", change_executor)
    builder.add_node("postmortem_writer", postmortem_writer)

    builder.add_edge(START, "triage_supervisor")
    builder.add_conditional_edges(
        "triage_supervisor",
        fanout_investigators,
        ["telemetry_investigator", "runbook_researcher"],
    )
    builder.add_edge("telemetry_investigator", "remediation_planner")
    builder.add_edge("runbook_researcher", "remediation_planner")
    builder.add_edge("remediation_planner", "approval_gate")
    builder.add_edge("change_executor", "postmortem_writer")
    builder.add_edge("postmortem_writer", END)

    if attach_persistence:
        return builder.compile(
            checkpointer=runtime.checkpointer,
            store=runtime.store,
        )
    return builder.compile()


async def run_incident_planning(
    *,
    alert: IncidentAlert,
    runtime: OpsPilotRuntime,
    triage_model: BaseChatModel | None = None,
    telemetry_model: BaseChatModel | None = None,
    runbook_model: BaseChatModel | None = None,
    planner_model: BaseChatModel | None = None,
    initial_plan_version: int = 0,
    last_rejection_reason: str = "",
) -> IncidentPlanningReport:
    """运行 OpsPilot 端到端并行排查与受控应急规划，返回强类型结果与流式进度轨迹。"""
    graph = build_opspilot_graph(
        runtime=runtime,
        triage_model=triage_model,
        telemetry_model=telemetry_model,
        runbook_model=runbook_model,
        planner_model=planner_model,
    )
    thread_id = f"opspilot:{alert.incident_id}"
    config = {"configurable": {"thread_id": thread_id}}
    initial_state: OpsPilotState = {
        "incident_id": alert.incident_id,
        "tenant_id": alert.tenant_id,
        "alert": alert.model_dump(mode="json"),
        "plan_version": initial_plan_version,
        "replan_count": 0,
        "max_replan": 2,
        "last_rejection_reason": last_rejection_reason,
        "trace_log": [],
    }

    custom_events: list[dict[str, Any]] = []
    async for mode, chunk in graph.astream(
        initial_state,
        config=config,
        stream_mode=["updates", "custom"],
    ):
        if mode == "custom" and isinstance(chunk, dict):
            custom_events.append(chunk)

    snapshot = await graph.aget_state(config)
    values = dict(snapshot.values)
    plan = RemediationPlan.model_validate(values["plan"])
    resolved_status: WorkflowStatus | Literal["awaiting_approval"] = values.get(
        "status",
        "awaiting_approval",
    )
    return IncidentPlanningReport(
        alert=alert,
        triage=TriageBrief.model_validate(values["triage"]),
        telemetry=TelemetryFinding.model_validate(values["telemetry"]),
        runbook=RunbookEvidence.model_validate(values["runbook"]),
        plan=plan,
        status=resolved_status,
        custom_events=custom_events,
        trace_log=list(values.get("trace_log") or []),
    )
