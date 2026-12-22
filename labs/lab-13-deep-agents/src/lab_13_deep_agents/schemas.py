"""Lab 13 强类型领域模型、审查子图回执与运行报告契约。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ModelTier = Literal["fast", "smart"]

REQUIRED_SPEC_SECTIONS: tuple[str, ...] = (
    "## 1. 背景与非目标",
    "## 2. 架构方案",
    "## 3. 接口与数据模型",
    "## 4. 安全与脱敏边界",
    "## 5. 风险与回滚清单",
)

REQUIRED_GUARDRAILS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("幂等去重键（idempotency_key）", ("idempotency_key", "幂等")),
    ("PII 脱敏掩码", ("pii", "脱敏", "掩码")),
    ("审计留痕留存", ("审计", "180")),
    ("一键回滚预案", ("回滚", "降级")),
)


# region deep-agent-schemas
class DesignAuditResult(BaseModel):
    """自定义 2 节点 LangGraph `CompiledSubAgent`（审查子图）的强类型审查回执。"""

    target_path: str = Field(description="审查目标的虚拟沙箱路径")
    passed: bool = Field(description="是否通过全部必含章节与安全/回滚基线门禁")
    score: int = Field(ge=0, le=100, description="合规完备度得分（0-100）")
    present_sections: list[str] = Field(default_factory=list, description="已命中的规范二级标题")
    missing_sections: list[str] = Field(default_factory=list, description="缺失的规范二级标题")
    missing_guardrails: list[str] = Field(
        default_factory=list, description="缺失的安全/幂等/回滚基线"
    )
    summary: str = Field(description="精炼中文审查结论")


class TodoSnapshot(BaseModel):
    """记录 `TodoListMiddleware` 维护的单条任务规划条目。"""

    content: str
    status: str


class DeepSpecReport(BaseModel):
    """Lab 13 深度智能体（Deep Agent）端到端工作流结构化报告。"""

    workspace_dir: str
    output_spec_path: str
    spec_exists: bool
    spec_char_count: int
    todos: list[TodoSnapshot] = Field(default_factory=list)
    skill_loaded: bool
    evicted_files: list[str] = Field(default_factory=list)
    evicted_reread: bool
    permission_denied_verified: bool
    subagents_invoked: list[str] = Field(default_factory=list)
    audit_result: DesignAuditResult | None = None
    spec_headings: list[str] = Field(default_factory=list)
    final_message: str = ""


# endregion deep-agent-schemas
