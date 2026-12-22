"""Lab 16 云原生服务排障网关强类型请求/响应模型与图状态定义。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from typing import Annotated, Literal

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel, ConfigDict, Field
from typing_extensions import TypedDict

ModelTier = Literal["fast", "smart"]
CacheBackendName = Literal["memory", "redis"]

DEFAULT_MAX_QUERY_CHARS = 800
DEFAULT_DEMO_TENANT_KEYS: dict[str, str] = {
    "demo-ops-key-alpha": "tenant-alpha",
    "demo-ops-key-beta": "tenant-beta",
}


class ServingAgentState(TypedDict):
    """云原生服务排障核心图状态（接入检查点与多模式异步流式通道）。"""

    messages: Annotated[list[BaseMessage], add_messages]
    service_name: str
    tenant_id: str
    stage: str
    tool_rounds: int


class AgentInvokeRequest(BaseModel):
    """同步与流式 Agent 网关统一请求体。"""

    model_config = ConfigDict(extra="forbid")

    service: str = Field(
        default="order-gateway",
        min_length=1,
        max_length=64,
        description="待排障的云原生微服务名称（如 order-gateway / billing-worker / search-edge）。",
    )
    query: str = Field(
        ...,
        min_length=1,
        description="运维排障问题描述（由网关实例按配置的 max_query_chars 执行长度上限拦截）。",
    )
    thread_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="可选会话线程标识，用于检查点持久化与跨轮次上下文追踪。",
    )
    bypass_cache: bool = Field(
        default=False,
        description="为 true 时跳过规范化响应缓存强制回源模型推理。",
    )


class AgentInvokeResponse(BaseModel):
    """`POST /v1/agent/invoke` 同步排障响应结构。"""

    request_id: str = Field(description="全链路贯通的请求标识（与响应头 X-Request-ID 一致）。")
    thread_id: str = Field(description="本次执行使用的检查点线程标识。")
    tenant_id: str = Field(description="鉴权解析后的租户标识。")
    service: str = Field(description="目标微服务名称。")
    answer: str = Field(description="排障结论与应急建议文本。")
    tools_called: list[str] = Field(
        default_factory=list, description="本次实际调用的只读工具列表。"
    )
    cache_hit: bool = Field(default=False, description="是否直接命中规范化响应缓存。")
    idempotent_replay: bool = Field(
        default=False, description="是否为 Idempotency-Key 完成态重放。"
    )
    cache_backend: CacheBackendName = Field(
        description="当前生效的缓存限流后端（memory / redis）。"
    )
    latency_ms: float = Field(ge=0.0, description="本次请求端到端处理耗时（毫秒）。")


class HealthResponse(BaseModel):
    """`/healthz` 存活探针响应。"""

    status: Literal["ok"] = "ok"
    service: str = "lab-16-serving-and-resilience"
    request_id: str


class ReadinessResponse(BaseModel):
    """`/readyz` 就绪探针响应。"""

    status: Literal["ready", "not_ready"]
    cache_backend: CacheBackendName
    request_id: str
    detail: str | None = None


class GatewayErrorResponse(BaseModel):
    """全局脱敏错误响应结构。"""

    error: str
    detail: str
    request_id: str
