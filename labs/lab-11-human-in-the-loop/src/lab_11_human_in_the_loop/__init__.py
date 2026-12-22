"""Lab 11：人工介入（Human-in-the-Loop）审批门控与幂等执行实验单元。

@author Ateng
@since 2026-12-22
"""

from lab_11_human_in_the_loop.approval_graph import (
    build_change_approval_graph,
    run_change_approval_workflow,
)
from lab_11_human_in_the_loop.ledger import ChangeExecutionLedger
from lab_11_human_in_the_loop.middleware_hitl import (
    build_hitl_middleware_agent,
    run_middleware_hitl_workflow,
    should_interrupt_release,
)
from lab_11_human_in_the_loop.schemas import (
    ApprovalAction,
    ChangeApprovalDecision,
    ChangeApprovalState,
    ChangeEnvironment,
    ChangePlan,
    ChangePlanDraft,
    ChangeRiskLevel,
    ExecutionReceipt,
    MiddlewareHitlReport,
    MiddlewareToolRecord,
    ModelTier,
    NativeApprovalReport,
    NativeApprovalStep,
    NativeStepPhase,
    ScenarioName,
    WorkflowStatus,
)

__all__ = [
    "ApprovalAction",
    "ChangeApprovalDecision",
    "ChangeApprovalState",
    "ChangeEnvironment",
    "ChangeExecutionLedger",
    "ChangePlan",
    "ChangePlanDraft",
    "ChangeRiskLevel",
    "ExecutionReceipt",
    "MiddlewareHitlReport",
    "MiddlewareToolRecord",
    "ModelTier",
    "NativeApprovalReport",
    "NativeApprovalStep",
    "NativeStepPhase",
    "ScenarioName",
    "WorkflowStatus",
    "build_change_approval_graph",
    "build_hitl_middleware_agent",
    "run_change_approval_workflow",
    "run_middleware_hitl_workflow",
    "should_interrupt_release",
]
