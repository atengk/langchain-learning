"""OpsPilot 5 节点全异步主干状态机、Send 双并行专家子图与完整受控执行闭环。

拓扑结构（遵循 ADR-0005）：
  START -> triage_supervisor (fast + 跨线程语义回忆)
    --[Send 并行扇出]--> telemetry_investigator (状态隔离编译子图)
                     --> runbook_researcher    (状态隔离编译子图)
    --[自动汇聚]-------> remediation_planner   (smart 版本化受控应急规划)
                     --> approval_gate         (原生 interrupt 三态审批 + replan<=2 熔断)
                     --> change_executor       (缓存并发锁 + SQLite 账本双重幂等 + 遥测健康复验)
                     --> postmortem_writer     (全终态审计复盘 + 仅 resolved 回写长期记忆)
                     --> END

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import inspect
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Any, Literal

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_core.prompt_values import ChatPromptValue
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.types import Command, Send, interrupt
from pydantic import BaseModel, Field, model_validator

from langchain_learning import (
    DeterministicEmbeddings,
    LocalLexicalReranker,
    Settings,
    get_chat_model,
    get_settings,
    redact_text,
)
from opspilot.observability import build_opspilot_run_config
from opspilot.runtime import OpsPilotRuntime, extract_mcp_json_payload, open_opspilot_runtime
from opspilot.schemas import (
    ACTION_ALLOWED_PARAM_KEYS,
    ApprovalDecision,
    ChangeAction,
    ExecutionReceipt,
    HealthStatus,
    HealthVerification,
    IncidentAlert,
    OpsPilotState,
    PostmortemReport,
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

DecisionProvider = Callable[
    [dict[str, Any], int],
    dict[str, Any] | ApprovalDecision | Awaitable[dict[str, Any] | ApprovalDecision],
]
StreamEventCallback = Callable[[dict[str, Any]], None]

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
    """工单 #39 端到端并行排查与应急规划结果快照（零副作用停靠审批前）。"""

    alert: IncidentAlert
    triage: TriageBrief
    telemetry: TelemetryFinding
    runbook: RunbookEvidence
    plan: RemediationPlan
    status: WorkflowStatus | Literal["awaiting_approval"]
    custom_events: list[dict[str, Any]] = Field(default_factory=list)
    trace_log: list[str] = Field(default_factory=list)


class IncidentWorkflowReport(BaseModel):
    """OpsPilot 全链路受控闭环执行结果（含审批轨迹、幂等复验与审计复盘）。"""

    thread_id: str
    alert: IncidentAlert
    triage: TriageBrief
    telemetry: TelemetryFinding
    runbook: RunbookEvidence
    plan: RemediationPlan
    approval_decision: ApprovalDecision | None = None
    execution_receipt: ExecutionReceipt | None = None
    postmortem: PostmortemReport
    replan_count: int = Field(ge=0)
    interrupt_rounds: int = Field(ge=0)
    custom_events: list[dict[str, Any]] = Field(default_factory=list)
    trace_log: list[str] = Field(default_factory=list)


def _emit_stage(stage: str, percent: int, detail: str, **extra: Any) -> None:
    """经 LangGraph 原生 custom 通道安全发射阶段进度事件。"""
    writer = get_stream_writer()
    writer({"stage": stage, "percent": percent, "detail": detail, **extra})


_ACTION_INT_BOUNDS: dict[ChangeAction, dict[str, tuple[int, int]]] = {
    "rollback_release": {},
    "scale_replicas": {"replicas": (1, 20), "canary_percent": (0, 100)},
    "update_pool_config": {"pool_size": (10, 500), "rate_limit_rps": (100, 10000)},
    "drain_canary": {"canary_percent": (0, 0)},
}


def _validate_action_param_values(action: ChangeAction, params: dict[str, Any]) -> None:
    """校验受控动作参数键白名单与取值边界，拦截跨动作或越界参数。"""
    allowed_keys = ACTION_ALLOWED_PARAM_KEYS[action]
    illegal_keys = set(params) - allowed_keys
    if illegal_keys:
        bad = ", ".join(sorted(illegal_keys))
        ok = ", ".join(sorted(allowed_keys))
        raise ValueError(f"动作 {action!r} 的参数包含越界键：{bad}（仅允许 {ok}）。")

    if action == "rollback_release" and "target_version" in params:
        ver = params["target_version"]
        if not isinstance(ver, str) or not ver.strip().startswith("v") or len(ver.strip()) < 2:
            raise ValueError(f"target_version 格式非法（须为 v 开头的版本号）：{ver!r}。")

    for key, (low, high) in _ACTION_INT_BOUNDS[action].items():
        if key not in params:
            continue
        val = params[key]
        if isinstance(val, bool) or not isinstance(val, int) or not (low <= val <= high):
            raise ValueError(f"{action} 参数越界：{key} 须为 {low}–{high} 整数，收到 {val!r}。")


def _build_action_decision_schemas() -> dict[ChangeAction, type[ApprovalDecision]]:
    """为 4 类受控变更动作构建细粒度 ApprovalDecision 子类，供 interrupt 原生强校验。"""
    schemas: dict[ChangeAction, type[ApprovalDecision]] = {}
    for action_name in ACTION_ALLOWED_PARAM_KEYS:

        def _make_schema(act: ChangeAction) -> type[ApprovalDecision]:
            class _ScopedApprovalDecision(ApprovalDecision):
                @model_validator(mode="after")
                def _validate_scoped_params(self) -> _ScopedApprovalDecision:
                    if self.action == "edit" and self.edited_params is not None:
                        _validate_action_param_values(act, self.edited_params)
                    return self

            _ScopedApprovalDecision.__name__ = f"ApprovalDecision_{act}"
            return _ScopedApprovalDecision

        schemas[action_name] = _make_schema(action_name)
    return schemas


_ACTION_DECISION_SCHEMAS: dict[ChangeAction, type[ApprovalDecision]] = (
    _build_action_decision_schemas()
)


def approval_decision_schema_for_action(action: ChangeAction) -> type[ApprovalDecision]:
    """返回绑定具体受控动作白名单键与值域约束的 ApprovalDecision 校验模型。"""
    return _ACTION_DECISION_SCHEMAS[action]


def _extract_tool_error_text(msg: ToolMessage) -> str:
    content = msg.content
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return " ".join(
            str(item.get("text", item)) if isinstance(item, dict) else str(item) for item in content
        ).strip()
    return str(content)


def _parse_mcp_call_result(
    raw_result: Any,
    *,
    server_label: str,
    settings: Settings,
) -> dict[str, Any]:
    """统一解包 MCP 异步工具返回（错误文本脱敏，并优先读取 structured_content）。"""
    if isinstance(raw_result, ToolMessage):
        if raw_result.status == "error":
            safe_err = redact_text(_extract_tool_error_text(raw_result), settings=settings)
            raise RuntimeError(f"{server_label} 工具调用被拒绝：{safe_err}")
        if isinstance(raw_result.artifact, dict) and isinstance(
            raw_result.artifact.get("structured_content"), dict
        ):
            return dict(raw_result.artifact["structured_content"])
        return extract_mcp_json_payload(raw_result.content)
    return extract_mcp_json_payload(raw_result)


def _build_postmortem_narrative(
    *,
    status: WorkflowStatus,
    alert: IncidentAlert,
    telemetry: TelemetryFinding,
    runbook: RunbookEvidence,
    plan: RemediationPlan,
    decision: ApprovalDecision | None,
    receipt: ExecutionReceipt | None,
    max_replan: int,
    settings: Settings,
) -> tuple[str, list[str]]:
    """按终态构造经统一脱敏的根因摘要与经验沉淀要点。"""
    if status == "resolved" and receipt is not None:
        hv = receipt.health_verification
        raw_root = (
            f"{telemetry.summary}（已通过 {receipt.action} 参数 {receipt.applied_params} "
            f"恢复：{hv.before_status} -> {hv.after_status}，P99={hv.p99_latency_ms}ms）"
        )
        raw_lessons = [
            (
                f"服务 {alert.service} 命中 {telemetry.key_errors or ['告警']} 时，"
                f"受控动作 {receipt.action}({receipt.applied_params}) 经实测可稳定恢复健康。"
            ),
            (
                f"幂等键 {receipt.idempotency_key} 实际执行 "
                f"{receipt.execution_count} 次，严守单次副作用。"
            ),
        ]
    elif status == "aborted":
        reason = decision.reason if decision is not None else "达到重规划上限"
        raw_root = f"{telemetry.summary}（变更方案 v{plan.plan_version} 经审批熔断中止：{reason}）"
        raw_lessons = [
            f"已触发 max_replan={max_replan} 熔断保护，未对生产施加任何变更。",
            "驳回或未验证方案严禁写入长期记忆存储，防止污染后续语义回忆。",
        ]
    elif receipt is not None:
        hv = receipt.health_verification
        raw_root = (
            f"{telemetry.summary}（受控动作 {receipt.action} 执行后健康复验未通过："
            f"{hv.before_status} -> {hv.after_status}，自动升级人工接管）"
        )
        raw_lessons = [
            (
                f"动作 {receipt.action}({receipt.applied_params}) "
                "未能使服务恢复 healthy，须人工介入。"
            ),
            "健康复验未通过的变更事件严禁写入长期记忆存储，避免误导后续处置。",
        ]
    else:
        raw_root = (
            f"{telemetry.summary}（Runbook grounded={runbook.grounded}，按红线走只读人工升级）"
        )
        raw_lessons = [
            "在缺乏权威 Runbook 依据时，坚持只读升级、拒绝猜测性生产变更。",
            "未闭环验证的升级事件仅留存审计报告，不写入长期记忆存储。",
        ]
    return (
        redact_text(raw_root, settings=settings),
        [redact_text(item, settings=settings) for item in raw_lessons],
    )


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
    enable_hitl: bool = True,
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

    async def triage_supervisor(
        state: OpsPilotState,
        *,
        store: BaseStore | None = None,
    ) -> dict[str, Any]:
        """主干节点 1：规范化告警、跨线程语义回忆历史成功复盘并产出分诊单。"""
        alert = IncidentAlert.model_validate(state["alert"])
        ns = postmortem_memory_namespace(alert.service)
        recalled_ids: list[str] = []
        recalled_snippets: list[str] = []

        active_store = store or runtime.store
        if active_store is not None:
            hits = await active_store.asearch(ns, query=alert.alert_summary, limit=3)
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

    # region hitl-approval-gate
    async def approval_gate(
        state: OpsPilotState,
    ) -> Command[Literal["remediation_planner", "change_executor", "postmortem_writer", "__end__"]]:
        """主干节点 3（纯审批零副作用）：低置信分流升级，需执行方案经原生 interrupt 三态审批。"""
        plan = RemediationPlan.model_validate(state["plan"])
        replan_count = int(state.get("replan_count", 0))
        max_replan = int(state.get("max_replan", 2))

        if not plan.requires_execution:
            _emit_stage(
                "approval_gate",
                75,
                "证据不足或仅需只读升级，跳过变更执行直转复盘报告",
                requires_execution=False,
            )
            return Command(
                goto="postmortem_writer",
                update={
                    "status": "escalated",
                    "execution_receipt": None,
                    "trace_log": ["[approval_gate] requires_execution=False -> 分流只读升级"],
                },
            )

        if not enable_hitl:
            _emit_stage(
                "approval_gate",
                80,
                f"规划演示模式：方案 {plan.idempotency_key} 零副作用停靠待审批",
                requires_execution=True,
            )
            return Command(
                goto=END,
                update={
                    "trace_log": [
                        f"[approval_gate] 规划预览态挂起待审批（{plan.idempotency_key}，零副作用）"
                    ]
                },
            )

        assert plan.action is not None
        editable_keys = sorted(ACTION_ALLOWED_PARAM_KEYS[plan.action])
        interrupt_payload: dict[str, Any] = {
            **plan.model_dump(mode="json"),
            "replan_count": replan_count,
            "max_replan": max_replan,
            "allowed_actions": ["approve", "edit", "reject"],
            "editable_param_keys": editable_keys,
        }
        _emit_stage(
            "approval_gate",
            75,
            (
                f"等待人工审批 {plan.idempotency_key}"
                f"（{plan.action}，replan={replan_count}/{max_replan}）"
            ),
            idempotency_key=plan.idempotency_key,
            plan_version=plan.plan_version,
        )

        # 强 Schema 中断：按当前动作绑定细粒度白名单与值域，非法载荷抛 ValidationError 不污染检查点
        scoped_schema = approval_decision_schema_for_action(plan.action)
        raw_decision = interrupt(interrupt_payload, response_schema=scoped_schema)
        decision = (
            raw_decision
            if isinstance(raw_decision, ApprovalDecision)
            else scoped_schema.model_validate(raw_decision)
        )
        _emit_stage(
            "approval_gate",
            78,
            redact_text(
                f"已受理 {decision.reviewer} 的审批决策：{decision.action}（v{plan.plan_version}）",
                settings=cfg,
            ),
            decision=decision.action,
            plan_version=plan.plan_version,
        )

        if decision.action == "approve":
            return Command(
                goto="change_executor",
                update={
                    "approval_decision": decision.model_dump(mode="json"),
                    "trace_log": [
                        f"[approval_gate] {decision.reviewer} 批准 v{plan.plan_version}："
                        f"{decision.reason or '按原方案执行'}"
                    ],
                },
            )

        if decision.action == "edit":
            merged_params = {**plan.params, **(decision.edited_params or {})}
            updated_plan = RemediationPlan.model_validate(
                {**plan.model_dump(mode="json"), "params": merged_params}
            )
            return Command(
                goto="change_executor",
                update={
                    "plan": updated_plan.model_dump(mode="json"),
                    "approval_decision": decision.model_dump(mode="json"),
                    "trace_log": [
                        f"[approval_gate] {decision.reviewer} 修正 v{plan.plan_version} 参数："
                        f"{plan.params} -> {updated_plan.params}"
                    ],
                },
            )

        # decision.action == "reject"
        if replan_count < max_replan:
            next_replan = replan_count + 1
            return Command(
                goto="remediation_planner",
                update={
                    "approval_decision": decision.model_dump(mode="json"),
                    "replan_count": next_replan,
                    "last_rejection_reason": decision.reason,
                    "trace_log": [
                        f"[approval_gate] {decision.reviewer} 驳回 v{plan.plan_version}"
                        f"（replan {next_replan}/{max_replan}）：{decision.reason}"
                    ],
                },
            )

        return Command(
            goto="postmortem_writer",
            update={
                "approval_decision": decision.model_dump(mode="json"),
                "execution_receipt": None,
                "status": "aborted",
                "trace_log": [
                    f"[approval_gate] {decision.reviewer} 驳回 v{plan.plan_version}，"
                    f"已达 max_replan={max_replan} 熔断上限 -> 中止变更"
                ],
            },
        )

    # endregion hitl-approval-gate

    # region idempotent-executor
    async def change_executor(state: OpsPilotState) -> dict[str, Any]:
        """主干节点 4（双重幂等 + 遥测复验）：缓存并发锁 + SQLite 持久账本 + 健康翻转核验。"""
        plan = RemediationPlan.model_validate(state["plan"])
        if not plan.requires_execution or plan.action is None:
            raise ValueError("进入 change_executor 前必须持有已批准的可执行受控方案。")

        _emit_stage(
            "change_executor",
            85,
            (
                f"正在经双重幂等防线执行 {plan.service} 受控动作 "
                f"{plan.action}（{plan.idempotency_key}）"
            ),
            idempotency_key=plan.idempotency_key,
            action=plan.action,
        )

        lock_key = f"opspilot:exec:{plan.idempotency_key}"
        acquired = await runtime.cache_backend.acquire_idempotency(lock_key)
        if not acquired:
            cached = await runtime.cache_backend.get_idempotency(lock_key)
            if (
                cached is not None
                and cached.status == "completed"
                and isinstance(cached.payload, dict)
            ):
                cached_receipt = ExecutionReceipt.model_validate(cached.payload).model_copy(
                    update={"deduplicated": True}
                )
                resolved_status: WorkflowStatus = (
                    "resolved"
                    if cached_receipt.health_verification.verified_healthy
                    else "escalated"
                )
                return {
                    "execution_receipt": cached_receipt.model_dump(mode="json"),
                    "status": resolved_status,
                    "trace_log": [
                        f"[change_executor] 命中缓存幂等去重 {cached_receipt.idempotency_key} "
                        f"(execution_count={cached_receipt.execution_count})"
                    ],
                }
            if cached is None:
                raise RuntimeError(
                    f"幂等键 {plan.idempotency_key} 并发锁竞争或刚过期，已阻断重复下发。"
                )
            raise RuntimeError(f"幂等键 {plan.idempotency_key} 正处于并发执行中，已阻断重复下发。")

        change_tool = runtime.get_tool("changeops", "execute_controlled_change")
        health_tool = runtime.get_tool("telemetry", "get_service_health")
        try:
            raw_call_result = await change_tool.ainvoke(
                {
                    "name": change_tool.name,
                    "args": {
                        "incident_id": plan.incident_id,
                        "idempotency_key": plan.idempotency_key,
                        "service": plan.service,
                        "action": plan.action,
                        "params": dict(plan.params),
                    },
                    "id": f"exec-{plan.idempotency_key}",
                    "type": "tool_call",
                }
            )
            raw_receipt = _parse_mcp_call_result(
                raw_call_result,
                server_label="changeops-mcp",
                settings=cfg,
            )

            # 同节点尾段：调用只读 telemetry-mcp 探针实时复验服务健康状态翻转
            raw_health_result = await health_tool.ainvoke(
                {
                    "name": health_tool.name,
                    "args": {"service": plan.service},
                    "id": f"verify-{plan.idempotency_key}",
                    "type": "tool_call",
                }
            )
            health_snapshot = _parse_mcp_call_result(
                raw_health_result,
                server_label="telemetry-mcp",
                settings=cfg,
            )
            before_status: HealthStatus = raw_receipt["before_status"]
            after_status: HealthStatus = health_snapshot["health_status"]
            verification = HealthVerification(
                before_status=before_status,
                after_status=after_status,
                verified_healthy=after_status == "healthy",
                p99_latency_ms=int(health_snapshot["p99_latency_ms"]),
                error_rate_pct=float(health_snapshot["error_rate_pct"]),
                active_version=str(health_snapshot["active_version"]),
            )
            receipt = ExecutionReceipt(
                incident_id=plan.incident_id,
                idempotency_key=plan.idempotency_key,
                service=plan.service,
                action=plan.action,
                applied_params=dict(raw_receipt.get("applied_params") or plan.params),
                execution_count=int(raw_receipt["execution_count"]),
                deduplicated=bool(raw_receipt["deduplicated"]),
                health_verification=verification,
                note=redact_text(str(raw_receipt.get("note") or ""), settings=cfg),
            )
            await runtime.cache_backend.complete_idempotency(
                lock_key,
                receipt.model_dump(mode="json"),
            )
        except BaseException:
            # acquire_idempotency 内部自动附加 idempotency: 子命名空间，释放时须对齐前缀
            with suppress(Exception):
                await runtime.cache_backend.delete(f"idempotency:{lock_key}")
            raise

        next_status: WorkflowStatus = "resolved" if verification.verified_healthy else "escalated"
        return {
            "execution_receipt": receipt.model_dump(mode="json"),
            "status": next_status,
            "trace_log": [
                f"[change_executor] key={receipt.idempotency_key} count={receipt.execution_count} "
                f"deduplicated={receipt.deduplicated} "
                f"health={verification.before_status}->{verification.after_status}"
            ],
        }

    # endregion idempotent-executor

    # region postmortem-memory-gate
    async def postmortem_writer(
        state: OpsPilotState,
        *,
        store: BaseStore | None = None,
    ) -> dict[str, Any]:
        """主干节点 5（统一审计留痕 + 防污染记忆门控）：仅 resolved + 健康复验通过回写 Store。"""
        alert = IncidentAlert.model_validate(state["alert"])
        telemetry = TelemetryFinding.model_validate(state["telemetry"])
        runbook = RunbookEvidence.model_validate(state["runbook"])
        plan = RemediationPlan.model_validate(state["plan"])
        decision = (
            ApprovalDecision.model_validate(state["approval_decision"])
            if state.get("approval_decision") is not None
            else None
        )
        receipt = (
            ExecutionReceipt.model_validate(state["execution_receipt"])
            if state.get("execution_receipt") is not None
            else None
        )
        status: WorkflowStatus = state.get("status", "escalated")
        # 纵深防御：若终态标记为 resolved 但缺乏通过健康复验的回执，强制降级为 escalated
        if status == "resolved" and (
            receipt is None or not receipt.health_verification.verified_healthy
        ):
            status = "escalated"

        citations = [c.format_ref() for c in runbook.citations]
        root_cause, lessons = _build_postmortem_narrative(
            status=status,
            alert=alert,
            telemetry=telemetry,
            runbook=runbook,
            plan=plan,
            decision=decision,
            receipt=receipt,
            max_replan=int(state.get("max_replan", 2)),
            settings=cfg,
        )

        memory_written = False
        memory_ns_list: list[str] = []
        active_store = store or runtime.store
        # 防污染记忆门控：严格限定仅当终态为 resolved 且健康复验通过时回写 Memory Store
        if (
            status == "resolved"
            and receipt is not None
            and receipt.health_verification.verified_healthy
            and active_store is not None
        ):
            ns = postmortem_memory_namespace(alert.service)
            memory_text = redact_text(
                f"故障 {alert.incident_id}（{alert.service}）：{alert.alert_summary}；"
                f"根因：{telemetry.summary}；有效处置：{receipt.action} {receipt.applied_params}，"
                f"健康复验 {receipt.health_verification.before_status} -> "
                f"{receipt.health_verification.after_status}",
                settings=cfg,
            )
            await active_store.aput(
                ns,
                alert.incident_id,
                {
                    "incident_id": alert.incident_id,
                    "service": alert.service,
                    "action": receipt.action,
                    "applied_params": receipt.applied_params,
                    "text": memory_text,
                },
            )
            memory_written = True
            memory_ns_list = list(ns)

        raw_timeline = [*list(state.get("trace_log") or []), f"[postmortem_writer] status={status}"]
        timeline = [redact_text(str(item), settings=cfg) for item in raw_timeline]
        report = PostmortemReport(
            incident_id=alert.incident_id,
            service=alert.service,
            status=status,
            root_cause=root_cause,
            timeline=timeline,
            citations=citations,
            execution_receipt=receipt,
            lessons_learned=lessons,
            memory_written=memory_written,
            memory_namespace=memory_ns_list,
        )
        _emit_stage(
            "postmortem_writer",
            100,
            f"终态={status} 复盘已落盘（memory_written={memory_written}）",
            status=status,
            memory_written=memory_written,
        )
        return {
            "status": status,
            "postmortem": report.model_dump(mode="json"),
            "trace_log": [f"[postmortem_writer] status={status}, memory_written={memory_written}"],
        }

    # endregion postmortem-memory-gate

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
    """运行 OpsPilot 并行排查与应急规划预览（零副作用停靠审批门控前，供文档 02 复用）。"""
    graph = build_opspilot_graph(
        runtime=runtime,
        triage_model=triage_model,
        telemetry_model=telemetry_model,
        runbook_model=runbook_model,
        planner_model=planner_model,
        enable_hitl=False,
    )
    thread_id = f"opspilot:plan:{alert.incident_id}"
    state_config = {"configurable": {"thread_id": thread_id}}
    run_config = build_opspilot_run_config(
        runtime,
        thread_id=thread_id,
        phase="plan",
        tenant_id=alert.tenant_id,
        service=alert.service,
    )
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
    try:
        async for mode, chunk in graph.astream(
            initial_state,
            config=run_config,
            stream_mode=["updates", "custom"],
        ):
            if mode == "custom" and isinstance(chunk, dict):
                custom_events.append(chunk)
    finally:
        if runtime.observability is not None:
            with suppress(Exception):
                runtime.observability.flush()

    snapshot = await graph.aget_state(state_config)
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


async def run_incident_workflow(
    *,
    alert: IncidentAlert,
    runtime: OpsPilotRuntime,
    decision_provider: DecisionProvider,
    thread_id: str | None = None,
    max_replan: int = 2,
    triage_model: BaseChatModel | None = None,
    telemetry_model: BaseChatModel | None = None,
    runbook_model: BaseChatModel | None = None,
    planner_model: BaseChatModel | None = None,
    on_event: StreamEventCallback | None = None,
) -> IncidentWorkflowReport:
    """端到端运行 OpsPilot 全闭环工作流：并行排查 -> 三态中断审批 -> 幂等执行 -> 审计复盘。"""
    graph = build_opspilot_graph(
        runtime=runtime,
        triage_model=triage_model,
        telemetry_model=telemetry_model,
        runbook_model=runbook_model,
        planner_model=planner_model,
        enable_hitl=True,
    )
    resolved_thread = thread_id or f"opspilot:{alert.incident_id}"
    state_config = {"configurable": {"thread_id": resolved_thread}}
    initial_state: OpsPilotState = {
        "incident_id": alert.incident_id,
        "tenant_id": alert.tenant_id,
        "alert": alert.model_dump(mode="json"),
        "plan_version": 0,
        "replan_count": 0,
        "max_replan": max_replan,
        "last_rejection_reason": "",
        "trace_log": [],
    }

    custom_events: list[dict[str, Any]] = []

    async def _consume(stream_input: Any, *, phase: str) -> None:
        run_config = build_opspilot_run_config(
            runtime,
            thread_id=resolved_thread,
            phase=phase,
            tenant_id=alert.tenant_id,
            service=alert.service,
        )
        async for mode, chunk in graph.astream(
            stream_input,
            config=run_config,
            stream_mode=["updates", "custom"],
        ):
            if mode == "custom" and isinstance(chunk, dict):
                custom_events.append(chunk)
                if on_event is not None:
                    on_event(chunk)

    interrupt_rounds = 0
    max_rounds = max_replan + 2
    try:
        await _consume(initial_state, phase="initial")

        while interrupt_rounds < max_rounds:
            snapshot = await graph.aget_state(state_config)
            if not snapshot.interrupts:
                break
            interrupt_rounds += 1
            raw_payload = snapshot.interrupts[0].value
            payload = dict(raw_payload) if isinstance(raw_payload, dict) else {"value": raw_payload}
            raw_decision = decision_provider(payload, interrupt_rounds)
            if inspect.isawaitable(raw_decision):
                raw_decision = await raw_decision
            resume_payload = (
                raw_decision.model_dump(mode="json")
                if isinstance(raw_decision, ApprovalDecision)
                else dict(raw_decision)
            )
            await _consume(Command(resume=resume_payload), phase=f"resume_r{interrupt_rounds}")
        else:
            final_check = await graph.aget_state(state_config)
            if final_check.interrupts:
                raise RuntimeError(f"中断审批轮次超过上限 {max_rounds}，已终止循环。")
    finally:
        if runtime.observability is not None:
            with suppress(Exception):
                runtime.observability.flush()

    final_snapshot = await graph.aget_state(state_config)
    values = dict(final_snapshot.values)
    decision_val = values.get("approval_decision")
    receipt_val = values.get("execution_receipt")

    return IncidentWorkflowReport(
        thread_id=resolved_thread,
        alert=alert,
        triage=TriageBrief.model_validate(values["triage"]),
        telemetry=TelemetryFinding.model_validate(values["telemetry"]),
        runbook=RunbookEvidence.model_validate(values["runbook"]),
        plan=RemediationPlan.model_validate(values["plan"]),
        approval_decision=(
            ApprovalDecision.model_validate(decision_val) if decision_val is not None else None
        ),
        execution_receipt=(
            ExecutionReceipt.model_validate(receipt_val) if receipt_val is not None else None
        ),
        postmortem=PostmortemReport.model_validate(values["postmortem"]),
        replan_count=int(values.get("replan_count", 0)),
        interrupt_rounds=interrupt_rounds,
        custom_events=custom_events,
        trace_log=list(values.get("trace_log") or []),
    )


# region opspilot-langgraph-dev
@asynccontextmanager
async def make_langgraph_dev_graph() -> AsyncIterator[CompiledStateGraph[Any, Any, Any, Any]]:
    """供 `capstone/langgraph.json` 与 `langgraph dev` 延迟装载的同源无参异步图工厂。

    遵循 ADR-0005：
    - `attach_persistence=False` 且 `manage_persistence=False`：不传入自定义 Checkpointer/Store，
      完整交由 LangGraph Server（`langgraph-cli[inmem]`）托管持久化与 Studio 断点调试；
    - 内部懒自举共享 WAL SQLite 运行态、双传输本地 FastMCP 与本地 Milvus 向量知识库，
      退出时按异步上下文栈自动回收子进程与文件锁。
    """
    offline = os.getenv("OPSPILOT_STUDIO_OFFLINE", "").strip().lower() in ("1", "true", "yes")
    cfg = get_settings()
    if offline:
        cfg = cfg.model_copy(update={"storage_backend_mode": "local", "langsmith_tracing": False})
        from opspilot.scenarios import BUILTIN_SCENARIOS, build_offline_scenario_models

        triage_m, tele_m, rb_m, plan_m = build_offline_scenario_models(
            "standard-rollback",
            BUILTIN_SCENARIOS["standard-rollback"],
            planner_rounds=3,
        )
        embeddings = DeterministicEmbeddings(dimensions=64)
        reranker = LocalLexicalReranker(top_n=3)
    else:
        triage_m = tele_m = rb_m = plan_m = None
        embeddings = None
        reranker = None

    async with open_opspilot_runtime(
        settings=cfg,
        embeddings=embeddings,
        reranker=reranker,
        manage_persistence=False,
    ) as runtime:
        yield build_opspilot_graph(
            runtime=runtime,
            triage_model=triage_m,
            telemetry_model=tele_m,
            runbook_model=rb_m,
            planner_model=plan_m,
            attach_persistence=False,
            enable_hitl=True,
        )


# endregion opspilot-langgraph-dev
