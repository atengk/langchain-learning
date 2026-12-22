"""Lab 04 PR 自动化变更审查与分级修复的状态结构与输出契约。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import operator
from typing import Annotated, Literal, TypedDict

from pydantic import BaseModel, Field

ScenarioName = Literal["clean", "autofix", "circuit-break"]
SeverityLevel = Literal["low", "medium", "high", "critical"]


# region pr-review-schemas
class ReviewFinding(BaseModel):
    """单条代码审查或安全扫描发现项。"""

    rule_id: str = Field(description="规则编号，例如 SEC-SQLI、QUAL-TIMEOUT")
    severity: SeverityLevel = Field(description="严重级别：low / medium / high / critical")
    source: Literal["static_scanner", "security_auditor", "llm_reviewer"] = Field(
        description="产出该发现的图节点来源"
    )
    summary: str = Field(description="面向研发人员的缺陷描述与修复建议")
    round_index: int = Field(ge=0, description="检出该发现时的审查轮次（从 0 开始）")


class ReviewerDecision(BaseModel):
    """大模型审查节点（llm_reviewer）的强类型结构化裁决输出。"""

    action: Literal["approve", "request_fix", "escalate"] = Field(
        description="审查动作：approve 通过、request_fix 触发自动修复、escalate 升级人工审批"
    )
    rationale: str = Field(description="做出当前路由决策的简要工程依据")
    blocking_issues: list[str] = Field(
        default_factory=list,
        description="阻断合并的缺陷规则编号或要点列表",
    )


class FixPatch(BaseModel):
    """自动修复节点（auto_fixer）产出的强类型补丁结构。"""

    patched_diff: str = Field(description="修复后的完整代码或统一 Diff 文本")
    change_summary: str = Field(description="本轮修复改动的简洁中文摘要")


class PRScenarioSample(BaseModel):
    """内置仿真 PR 变更样本定义。"""

    scenario: ScenarioName
    pr_id: str
    pr_title: str
    author: str
    target_file: str
    diff: str


class PRReviewState(TypedDict):
    """LangGraph 状态机共享状态：明确区分覆写字段与 operator.add 累加 Reducer 字段。"""

    pr_id: str
    pr_title: str
    author: str
    target_file: str
    current_diff: str
    revision_count: int
    max_revisions: int
    security_flagged: bool
    # 覆写字段：仅保存本轮静态扫描尚未解决的实时缺陷快照
    active_findings: list[ReviewFinding]
    # 累加 Reducer 字段：跨节点、跨修复轮次完整留存历史审计轨迹，绝不覆写前轮记录
    findings: Annotated[list[ReviewFinding], operator.add]
    audit_log: Annotated[list[str], operator.add]
    security_guidance: str
    reviewer_rationale: str
    circuit_broken: bool
    verdict: Literal["pending", "approved", "escalated"]
    final_summary: str


class PRReviewReport(BaseModel):
    """顶层公开入口 run_pr_review 返回的强类型审计终态报告。"""

    scenario: str
    pr_id: str
    pr_title: str
    author: str
    verdict: Literal["approved", "escalated"]
    circuit_broken: bool
    revision_count: int
    max_revisions: int
    total_findings: list[ReviewFinding]
    remaining_findings: list[ReviewFinding]
    audit_log: list[str]
    final_diff: str
    final_summary: str


# endregion pr-review-schemas
