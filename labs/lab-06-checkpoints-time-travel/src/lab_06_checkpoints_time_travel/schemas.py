"""Lab 06 长耗时数据巡检故障回溯的状态结构与三大实证报告模型。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field

ScenarioName = Literal["crash-resume", "time-travel", "functional-compare"]
DurabilityMode = Literal["sync", "exit"]
ModelTier = Literal["fast", "smart"]


# region inspection-schemas
class RiskAssessment(BaseModel):
    """大模型巡检风险研判节点（llm_risk_assess）的强类型结构化输出。"""

    risk_level: Literal["low", "medium", "high"] = Field(
        description="巡检风险等级：low 放行、medium 观察、high 告警"
    )
    recommendation: str = Field(description="面向值班工程师的一句话简洁中文巡检结论与建议")


class InspectionState(TypedDict):
    """数据巡检 4 节点状态机共享状态。"""

    job_id: str
    error_rate_threshold: float
    branch_label: str
    snapshot: dict[str, Any]
    anomalies: list[str]
    rule_status: Literal["pending", "passed", "alert"]
    risk_level: Literal["pending", "low", "medium", "high"]
    recommendation: str
    audit_summary: str


class DurabilityRunResult(BaseModel):
    """单个 Durability 模式在进程硬崩溃与重启恢复后的可量化对比结果。"""

    durability: DurabilityMode
    thread_id: str
    worker_exit_code: int
    checkpoints_after_crash: int
    next_nodes_after_crash: list[str]
    resumed_from_checkpoint: bool
    extract_executions: int
    final_risk_level: str
    final_recommendation: str


class CrashResumeReport(BaseModel):
    """场景 1（crash-resume）：sync vs exit 持久化策略故障恢复对照报告。"""

    job_id: str
    storage_backend: str
    sync_result: DurabilityRunResult
    exit_result: DurabilityRunResult


class CheckpointNodeRecord(BaseModel):
    """get_state_history() 遍历产出的单条时间线快照元数据。"""

    step: int
    checkpoint_id: str
    parent_checkpoint_id: str | None
    next_nodes: list[str]
    branch_label: str
    threshold: float | None
    rule_status: str


class BranchSummary(BaseModel):
    """原主分支或时间旅行分叉分支的终态巡检摘要。"""

    branch_label: str
    checkpoint_id: str
    threshold: float
    rule_status: str
    anomalies: list[str]
    risk_level: str
    recommendation: str
    audit_summary: str


class TimeTravelReport(BaseModel):
    """场景 2（time-travel）：历史回溯、update_state 分叉重放与原分支保真报告。"""

    job_id: str
    thread_id: str
    storage_backend: str
    extract_executions: int
    fork_source_checkpoint_id: str
    fork_created_checkpoint_id: str
    timeline: list[CheckpointNodeRecord]
    original_branch: BranchSummary
    forked_branch: BranchSummary
    original_branch_preserved: bool


class FunctionalCompareReport(BaseModel):
    """场景 3（functional-compare）：Functional API (@entrypoint/@task) 故障续跑缓存实证报告。"""

    job_id: str
    thread_id: str
    storage_backend: str
    crash_triggered: bool
    crash_message: str
    extract_executions_before_crash: int
    extract_executions_after_resume: int
    task_cache_hit: bool
    final_rule_status: str
    final_risk_level: str
    final_recommendation: str


# endregion inspection-schemas
