"""Lab 05 四通道原生流式排障终端的状态定义与事件观测模型。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field

ScenarioName = Literal["incident", "tool-error"]
StreamChannel = Literal["custom", "tools", "updates", "messages"]


# region stream-schemas
class StreamEventRecord(BaseModel):
    """单条标准化后的多通道流式观测事件记录。"""

    seq: int = Field(ge=1, description="全局单调递增事件序号")
    elapsed_ms: float = Field(ge=0.0, description="距离本次排障流启动的毫秒耗时")
    channel: StreamChannel = Field(description="所属 LangGraph 原生流通道")
    event_type: str = Field(
        description="细粒度事件类型，如 tool-output-delta、node-update、token-chunk"
    )
    source: str = Field(description="事件来源节点或工具名称")
    summary: str = Field(description="面向终端展示的一行脱敏摘要")
    payload: dict[str, Any] = Field(default_factory=dict, description="结构化原始事件载荷")


class ChannelStats(BaseModel):
    """四通道流式事件计数统计汇总。"""

    custom_events: int = 0
    tool_started: int = 0
    tool_output_deltas: int = 0
    tool_finished: int = 0
    tool_errors: int = 0
    update_events: int = 0
    message_chunks: int = 0
    ignored_message_events: int = 0


class StreamDiagnosisReport(BaseModel):
    """顶层公开入口 run_stream_diagnosis / arun_stream_diagnosis 返回的强类型排障报告。"""

    scenario: ScenarioName
    service_name: str
    execution_mode: Literal["sync", "async"]
    events: list[StreamEventRecord]
    stats: ChannelStats
    final_report: str
    total_elapsed_ms: float


class DiagState(TypedDict):
    """排障状态机共享状态。"""

    messages: Annotated[list[AnyMessage], add_messages]
    service_name: str
    stage: str
    tool_rounds: int


# endregion stream-schemas
