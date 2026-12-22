"""Lab 03 运维角色上下文、工具规格与路由量化报告强类型契约。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

OpsRole = Literal["viewer", "sre", "admin"]
RetrieverKind = Literal["bilingual-bm25", "embedding"]
ToolLoadingMode = Literal["bind", "dispatch"]

ROLE_LEVEL: dict[OpsRole, int] = {
    "viewer": 1,
    "sre": 2,
    "admin": 3,
}


# region router-schemas
@dataclass(frozen=True)
class OpsUserContext:
    """透传给 `create_agent(..., context_schema=OpsUserContext)` 的运行时身份上下文。"""

    user_id: str
    role: OpsRole
    tenant: str = "prod-core"


@dataclass(frozen=True)
class OpsToolSpec:
    """声明式运维工具规格条目，用于批量生成百工具目录与统一 RBAC 元数据。"""

    name: str
    domain: str
    min_role: OpsRole
    risk_level: Literal["read", "change", "high"]
    description: str
    arg_name: str
    arg_description: str
    sample_output: dict[str, Any]


@dataclass(frozen=True)
class RoutingDecisionInfo:
    """`ModelRouterMiddleware` 写入终态的 `ChoiceAnswer` 路由决策摘要。"""

    selected_route: str
    confidence: float
    probabilities: dict[str, float]
    resolved_model: str


@dataclass(frozen=True)
class TurnBindingSnapshot:
    """单轮模型调用时实际绑定工具与估算 Schema Token 节省统计。"""

    turn: int
    model_label: str
    bound_tool_names: list[str]
    bound_tool_count: int
    estimated_bound_tokens: int
    full_catalog_tokens: int
    token_saved_pct: float


@dataclass(frozen=True)
class ToolAuditRecord:
    """单次工具检索、执行或越权拦截的审计记录。"""

    tool_name: str
    args: dict[str, Any]
    allowed: bool
    status: Literal["OK", "SEARCH", "PERMISSION_DENIED"]
    summary: str


@dataclass(frozen=True)
class OpsRoutingReport:
    """单次百工具 Ops 路由执行的完整可观测报告。"""

    query: str
    user_context: OpsUserContext
    retriever_kind: RetrieverKind
    loading_mode: ToolLoadingMode
    total_catalog_tools: int
    role_permitted_tools: int
    routing: RoutingDecisionInfo | None
    final_answer: str
    search_queries: list[str] = field(default_factory=list)
    turn_snapshots: list[TurnBindingSnapshot] = field(default_factory=list)
    tool_audits: list[ToolAuditRecord] = field(default_factory=list)
    denied_calls: list[ToolAuditRecord] = field(default_factory=list)


# endregion router-schemas
