"""Lab 07 双层记忆研发助理的上下文模型、三层命名空间契约与演示报告结构。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field

ScenarioName = Literal["cross-thread", "isolation"]
ModelTier = Literal["fast", "smart"]
MemoryScope = Literal["team_standards", "user_preferences", "user_episodes"]

ALL_MEMORY_SCOPES: tuple[MemoryScope, ...] = (
    "team_standards",
    "user_preferences",
    "user_episodes",
)
MEMORY_SCOPE_LABELS: dict[MemoryScope, str] = {
    "team_standards": "团队共享规范",
    "user_preferences": "当前用户偏好",
    "user_episodes": "当前用户历史片段",
}


# region memory-namespaces
@dataclass(frozen=True)
class AssistantContext:
    """图运行时静态身份上下文（通过 StateGraph(..., context_schema=AssistantContext) 注入）。"""

    team_id: str
    user_id: str


def team_standards_ns(team_id: str) -> tuple[str, ...]:
    """团队共享研发规范命名空间（同团队多用户共同可见）。"""
    return ("lc_learn", "lab07", "team", team_id, "standards")


def user_preferences_ns(user_id: str) -> tuple[str, ...]:
    """个人编码与评审偏好命名空间（按 user_id 严格隔离）。"""
    return ("lc_learn", "lab07", "user", user_id, "preferences")


def user_episodes_ns(user_id: str) -> tuple[str, ...]:
    """个人历史排障与架构决策片段命名空间（按 user_id 严格隔离）。"""
    return ("lc_learn", "lab07", "user", user_id, "episodes")


def resolve_scope_namespace(ctx: AssistantContext, scope: MemoryScope) -> tuple[str, ...]:
    """将语义作用域映射为当前用户/团队对应的标准层级命名空间元组。"""
    if scope == "team_standards":
        return team_standards_ns(ctx.team_id)
    if scope == "user_preferences":
        return user_preferences_ns(ctx.user_id)
    return user_episodes_ns(ctx.user_id)


# endregion memory-namespaces


# region memory-schemas
class RecalledMemoryItem(BaseModel):
    """单条语义回忆或命名空间列举命中的长期记忆条目。"""

    scope: MemoryScope
    namespace: str
    key: str
    text: str
    score: float | None = Field(
        default=None, description="向量语义检索相似度分数（纯列举时为 None）"
    )


class MemoryAssistantState(TypedDict):
    """协同短期 Checkpointer 与长期 Store 的状态机共享状态。"""

    messages: Annotated[list[AnyMessage], add_messages]
    recalled_memories: list[dict[str, Any]]


class MemoryTurnReport(BaseModel):
    """单轮对话执行报告，同时呈现短期线程消息数与跨线程长期回忆证据。"""

    thread_id: str
    team_id: str
    user_id: str
    user_query: str
    thread_message_count: int
    recalled_memories: list[RecalledMemoryItem]
    tool_actions: list[str]
    reply: str


class CrossThreadDemoReport(BaseModel):
    """场景 1（cross-thread）：跨线程语义回忆与同 Key 幂等覆写更新实证报告。"""

    team_id: str
    user_id: str
    storage_backend: str
    thread_a_learn: MemoryTurnReport
    thread_b_recall: MemoryTurnReport
    thread_b_update: MemoryTurnReport
    thread_c_verify: MemoryTurnReport
    final_team_standards: list[RecalledMemoryItem]
    final_user_preferences: list[RecalledMemoryItem]


class IsolationDemoReport(BaseModel):
    """场景 2（isolation）：同团队多用户命名空间共享与个人偏好严格隔离实证报告。"""

    team_id: str
    storage_backend: str
    seeded_team_standards: list[RecalledMemoryItem]
    seeded_alice_private: list[RecalledMemoryItem]
    alice_turn: MemoryTurnReport
    bob_turn: MemoryTurnReport
    isolation_verified: bool


# endregion memory-schemas
