"""主轨：基于 LangGraph 1.3 原生 `interrupt(response_schema)` 与独立幂等执行节点的生产变更审批图。

演示人工介入（Human-in-the-Loop）的两条生产铁律：
1. `interrupt(payload, response_schema=ChangeApprovalDecision)` 在恢复期执行 Pydantic 强校验，
   非法载荷触发 `ValidationError`（`is_invalid_resume(exc) == True`）且不污染检查点，
   可在原 `thread_id` 上无损重填；
2. `approval_gate` 严禁任何外部副作用，真实变更必须拆到下游独立 `execute_change` 节点，
   配合 `ChangeExecutionLedger` 的 `idempotency_key` 守住节点重执行单次副作用边界。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.errors import is_invalid_resume
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from lab_11_human_in_the_loop.ledger import ChangeExecutionLedger
from lab_11_human_in_the_loop.schemas import (
    ChangeApprovalDecision,
    ChangeApprovalState,
    ChangeEnvironment,
    ChangePlan,
    ChangePlanDraft,
    ExecutionReceipt,
    ModelTier,
    NativeApprovalReport,
    NativeApprovalStep,
    NativeStepPhase,
    WorkflowStatus,
)
from langchain_learning.config import Settings, get_settings
from langchain_learning.models import get_chat_model
from langchain_learning.storage import open_checkpointer, resolve_storage_backend

DecisionProvider = Callable[[dict[str, Any], dict[str, Any] | None, int], dict[str, Any]]

_DRAFT_SYSTEM_PROMPT = (
    "你是严谨的企业 SRE 生产变更规划工程师。"
    "请结合目标服务、发布环境、业务诉求与历史驳回意见（如有），"
    "生成结构化的生产变更方案草案（ChangePlanDraft）。"
    "若收到上一轮审批人的驳回理由，必须针对性下调激进参数并补充稳妥的灰度与回滚要点。"
)


# region native-approval-graph
def build_change_approval_graph(
    *,
    model: BaseChatModel | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    ledger: ChangeExecutionLedger | None = None,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """构建 4 节点生产变更审批与幂等执行 `StateGraph`。

    拓扑：`draft_change_plan → approval_gate(纯审批) → execute_change(幂等) → finalize_change`。
    """
    cfg = settings or get_settings()
    chat_model = model or get_chat_model(tier=tier, settings=cfg)
    # 在图构建期绑定结构化输出器，确保多轮驳回重拟复用同一结构化调用链与测试游标
    planner = chat_model.with_structured_output(ChangePlanDraft)
    active_ledger = ledger if ledger is not None else ChangeExecutionLedger()

    def draft_change_plan(state: ChangeApprovalState) -> dict[str, Any]:
        next_version = state.get("plan_version", 0) + 1
        change_id = state["change_id"]
        service = state["service"]
        environment = state["environment"]
        rejection_reason = state.get("last_rejection_reason", "").strip()

        user_lines = [
            f"变更单号：{change_id}",
            f"目标服务：{service}（环境：{environment}）",
            f"变更诉求：{state['request_summary']}",
            f"当前方案版本：v{next_version}",
        ]
        if rejection_reason:
            user_lines.append(f"上一版本驳回理由：{rejection_reason}")
            user_lines.append("请务必按驳回理由收敛变更风险并重新制定保守方案。")

        raw_draft = planner.invoke(
            [
                SystemMessage(content=_DRAFT_SYSTEM_PROMPT),
                HumanMessage(content="\n".join(user_lines)),
            ]
        )
        draft = (
            raw_draft
            if isinstance(raw_draft, ChangePlanDraft)
            else ChangePlanDraft.model_validate(raw_draft)
        )
        plan = ChangePlan(
            change_id=change_id,
            idempotency_key=f"{change_id}:v{next_version}",
            plan_version=next_version,
            service=service,
            environment=environment,
            target_replicas=draft.target_replicas,
            canary_percent=draft.canary_percent,
            risk_level=draft.risk_level,
            summary=draft.summary,
        )
        trace_entry = (
            f"[draft_change_plan] 生成 v{next_version} 方案"
            f"（{plan.target_replicas} 副本 / {plan.canary_percent}% 灰度，"
            f"key={plan.idempotency_key}）"
        )
        return {
            "plan_version": next_version,
            "plan": plan.model_dump(),
            "audit_trace": [trace_entry],
        }

    def approval_gate(
        state: ChangeApprovalState,
    ) -> Command[Literal["execute_change", "draft_change_plan", "finalize_change"]]:
        """纯审批门控节点（严禁任何外部副作用，恢复时会从节点首行重执行）。"""
        raw_plan = state.get("plan")
        assert raw_plan is not None, "进入 approval_gate 前必须已生成变更计划。"
        plan = ChangePlan.model_validate(raw_plan)
        replan_count = state.get("replan_count", 0)
        max_replan = state.get("max_replan", 2)

        payload = {
            **plan.model_dump(),
            "replan_count": replan_count,
            "max_replan": max_replan,
        }
        raw_decision = interrupt(payload, response_schema=ChangeApprovalDecision)
        decision = (
            raw_decision
            if isinstance(raw_decision, ChangeApprovalDecision)
            else ChangeApprovalDecision.model_validate(raw_decision)
        )

        if decision.action == "approve":
            return Command(
                goto="execute_change",
                update={
                    "decision": decision.model_dump(),
                    "audit_trace": [
                        f"[approval_gate] {decision.reviewer} 批准 v{plan.plan_version}："
                        f"{decision.reason or '按原方案执行'}"
                    ],
                },
            )

        if decision.action == "edit":
            updated_plan = plan.model_copy(
                update={
                    "target_replicas": (
                        decision.edited_replicas
                        if decision.edited_replicas is not None
                        else plan.target_replicas
                    ),
                    "canary_percent": (
                        decision.edited_canary_percent
                        if decision.edited_canary_percent is not None
                        else plan.canary_percent
                    ),
                }
            )
            return Command(
                goto="execute_change",
                update={
                    "plan": updated_plan.model_dump(),
                    "decision": decision.model_dump(),
                    "audit_trace": [
                        f"[approval_gate] {decision.reviewer} 修正 v{plan.plan_version} 参数："
                        f"{plan.target_replicas}→{updated_plan.target_replicas} 副本，"
                        f"{plan.canary_percent}%→{updated_plan.canary_percent}% 灰度"
                    ],
                },
            )

        # action == "reject"：检查是否触达重规划熔断上限
        if replan_count < max_replan:
            next_replan = replan_count + 1
            return Command(
                goto="draft_change_plan",
                update={
                    "decision": decision.model_dump(),
                    "replan_count": next_replan,
                    "last_rejection_reason": decision.reason,
                    "audit_trace": [
                        f"[approval_gate] {decision.reviewer} 驳回 v{plan.plan_version}"
                        f"（replan {next_replan}/{max_replan}）：{decision.reason}"
                    ],
                },
            )

        return Command(
            goto="finalize_change",
            update={
                "decision": decision.model_dump(),
                "receipt": None,
                "status": "aborted",
                "audit_trace": [
                    f"[approval_gate] {decision.reviewer} 驳回 v{plan.plan_version}，"
                    f"已达 max_replan={max_replan} 熔断上限，终止变更"
                ],
            },
        )

    def execute_change(state: ChangeApprovalState) -> dict[str, Any]:
        """独立副作用执行节点：仅依赖 `idempotency_key` 幂等账本，与审批节点彻底隔离。"""
        raw_plan = state.get("plan")
        assert raw_plan is not None, "进入 execute_change 前必须持有已批准变更计划。"
        plan = ChangePlan.model_validate(raw_plan)
        receipt = active_ledger.execute_once(plan)
        return {
            "receipt": receipt.model_dump(),
            "status": "executed",
            "audit_trace": [
                f"[execute_change] key={receipt.idempotency_key} "
                f"executed={receipt.execution_count} deduplicated={receipt.deduplicated}"
            ],
        }

    def finalize_change(state: ChangeApprovalState) -> dict[str, Any]:
        """收口审计终态并生成结构化摘要。"""
        status: WorkflowStatus = state.get("status", "aborted")
        raw_plan = state.get("plan")
        raw_receipt = state.get("receipt")
        raw_decision = state.get("decision")
        plan = ChangePlan.model_validate(raw_plan) if raw_plan is not None else None
        receipt = ExecutionReceipt.model_validate(raw_receipt) if raw_receipt is not None else None
        decision = (
            ChangeApprovalDecision.model_validate(raw_decision)
            if raw_decision is not None
            else None
        )
        if status == "executed" and receipt is not None:
            summary = (
                f"变更单 {receipt.change_id} 已按幂等键 {receipt.idempotency_key} 完成上线："
                f"{receipt.service} ({receipt.environment}) → {receipt.applied_replicas} 副本 / "
                f"{receipt.applied_canary_percent}% 灰度（真实执行 {receipt.execution_count} 次）。"
            )
        else:
            reason = decision.reason if decision is not None else "未知"
            version = plan.plan_version if plan is not None else 0
            summary = (
                f"变更单 {state['change_id']} 在 v{version} 触发熔断终止（status=aborted），"
                f"全程未触发生产执行副作用；末次驳回理由：{reason}"
            )
        return {
            "status": status,
            "receipt": raw_receipt,
            "final_summary": summary,
            "audit_trace": [f"[finalize_change] 终态收口：status={status}"],
        }

    builder = StateGraph(ChangeApprovalState)
    builder.add_node("draft_change_plan", draft_change_plan)
    builder.add_node("approval_gate", approval_gate)
    builder.add_node("execute_change", execute_change)
    builder.add_node("finalize_change", finalize_change)

    builder.add_edge(START, "draft_change_plan")
    builder.add_edge("draft_change_plan", "approval_gate")
    builder.add_edge("execute_change", "finalize_change")
    builder.add_edge("finalize_change", END)

    return builder.compile(checkpointer=checkpointer)


# endregion native-approval-graph


# region native-approval-workflow
def run_change_approval_workflow(
    *,
    change_id: str = "CHG-2026-1101",
    service: str = "order-api",
    environment: ChangeEnvironment = "prod",
    request_summary: str = (
        "双十一大促前对核心订单接口执行生产扩容（目标 12-16 副本），请给出分批灰度比例与回滚策略。"
    ),
    max_replan: int = 2,
    model: BaseChatModel | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    ledger: ChangeExecutionLedger | None = None,
    decision_provider: DecisionProvider | None = None,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
    db_path: str | Path | None = None,
    thread_id: str | None = None,
) -> NativeApprovalReport:
    """运行主轨生产变更审批与幂等执行全链路。

    默认以内置审批剧本零阻塞跑通：首轮暂停 → 非法载荷触发 `is_invalid_resume` 拦截 →
    合法 `reject` 触发重拟 → 次轮 `edit` 修正副本数与灰度比例执行 → 同幂等键重放验证去重。
    传入 `decision_provider` 可切换为终端人工交互审批。
    """
    cfg = settings or get_settings()
    backend_name = resolve_storage_backend(cfg) if checkpointer is None else "injected"
    active_ledger = ledger if ledger is not None else ChangeExecutionLedger()
    active_thread_id = thread_id or f"lab11-native-{uuid4().hex[:8]}"
    run_config: dict[str, Any] = {"configurable": {"thread_id": active_thread_id}}

    steps: list[NativeApprovalStep] = []
    step_no = 0
    invalid_caught = False
    invalid_error_msg = ""
    response_schema_title = ""

    def _record(phase: NativeStepPhase, detail: str) -> None:
        nonlocal step_no
        step_no += 1
        steps.append(NativeApprovalStep(step=step_no, phase=phase, detail=detail))

    with ExitStack() as stack:
        active_cp = checkpointer
        if active_cp is None:
            active_cp = stack.enter_context(open_checkpointer(settings=cfg, db_path=db_path))

        graph = build_change_approval_graph(
            model=model,
            checkpointer=active_cp,
            ledger=active_ledger,
            tier=tier,
            settings=cfg,
        )
        current_state: dict[str, Any] = graph.invoke(
            {
                "change_id": change_id,
                "service": service,
                "environment": environment,
                "request_summary": request_summary,
                "max_replan": max_replan,
                "plan_version": 0,
                "replan_count": 0,
                "last_rejection_reason": "",
                "audit_trace": [],
            },
            run_config,
        )

        approval_round = 0
        while current_state.get("__interrupt__"):
            approval_round += 1
            intr = current_state["__interrupt__"][0]
            payload: dict[str, Any] = dict(intr.value)
            schema: dict[str, Any] | None = intr.response_schema
            if schema and not response_schema_title:
                response_schema_title = str(schema.get("title", ""))

            _record(
                "interrupt",
                (
                    f"第 {approval_round} 轮暂停（v{payload['plan_version']}）："
                    f"{payload['service']} {payload['target_replicas']} 副本 / "
                    f"{payload['canary_percent']}% 灰度，"
                    f"response_schema={response_schema_title or 'none'}"
                ),
            )

            if decision_provider is not None:
                while True:
                    candidate = decision_provider(payload, schema, approval_round)
                    try:
                        current_state = graph.invoke(Command(resume=candidate), run_config)
                        _record(
                            "resumed",
                            f"第 {approval_round} 轮人工恢复成功：action={candidate.get('action')}",
                        )
                        break
                    except ValidationError as exc:
                        if not is_invalid_resume(exc):
                            raise
                        invalid_caught = True
                        invalid_error_msg = exc.errors()[0].get("msg", str(exc))
                        _record(
                            "invalid_resume_rejected",
                            f"拦截非法恢复载荷（is_invalid_resume=True）：{invalid_error_msg}",
                        )
                continue

            # 默认内置审批剧本：首轮先演练非法载荷拦截，再 reject 重拟；次轮 edit 修正放行
            if approval_round == 1:
                bad_payload = {
                    "action": "reject",
                    "reviewer": "sre-lead",
                    "reason": "",
                }
                try:
                    graph.invoke(Command(resume=bad_payload), run_config)
                except ValidationError as exc:
                    if not is_invalid_resume(exc):
                        raise
                    invalid_caught = True
                    invalid_error_msg = exc.errors()[0].get("msg", str(exc))
                    _record(
                        "invalid_resume_rejected",
                        f"拦截非法载荷（reject 缺 reason，is_invalid_resume=True）："
                        f"{invalid_error_msg}",
                    )

                valid_reject = {
                    "action": "reject",
                    "reviewer": "sre-lead",
                    "reason": "首版灰度放量偏激进，请收敛副本与首批灰度比例并明确回滚窗口。",
                }
                current_state = graph.invoke(Command(resume=valid_reject), run_config)
                _record(
                    "resumed",
                    "原 thread_id 无损重提合法 reject，触发 draft_change_plan 重拟 v2 方案",
                )
            else:
                valid_edit = {
                    "action": "edit",
                    "edited_replicas": 6,
                    "edited_canary_percent": 10,
                    "reviewer": "sre-oncall",
                    "reason": "大促封网前收敛为 6 副本、10% 首批灰度放行。",
                }
                current_state = graph.invoke(Command(resume=valid_edit), run_config)
                _record(
                    "resumed",
                    "提交 edit 修正参数（6 副本 / 10% 灰度）并路由至独立 execute_change 节点",
                )

    final_plan = ChangePlan.model_validate(current_state["plan"])
    raw_receipt = current_state.get("receipt")
    receipt = ExecutionReceipt.model_validate(raw_receipt) if raw_receipt is not None else None
    replay_receipt: ExecutionReceipt | None = None
    if receipt is not None:
        replay_receipt = active_ledger.execute_once(final_plan)
        _record(
            "idempotent_replay",
            (
                f"重复投递同一幂等键 {final_plan.idempotency_key}："
                f"deduplicated={replay_receipt.deduplicated}，"
                f"真实执行计数={active_ledger.execution_count_for(final_plan.idempotency_key)}"
            ),
        )

    return NativeApprovalReport(
        thread_id=active_thread_id,
        storage_backend=backend_name,
        status=current_state["status"],
        plan_version=current_state["plan_version"],
        replan_count=current_state["replan_count"],
        response_schema_title=response_schema_title,
        invalid_resume_caught=invalid_caught,
        invalid_resume_error=invalid_error_msg,
        final_plan=final_plan,
        receipt=receipt,
        replay_receipt=replay_receipt,
        ledger_execution_count=active_ledger.execution_count_for(final_plan.idempotency_key),
        audit_trace=list(current_state.get("audit_trace", [])),
        steps=steps,
        final_summary=str(current_state.get("final_summary", "")),
    )


# endregion native-approval-workflow
