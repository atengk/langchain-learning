"""Lab 10 内置 langchain[mcp] 与双传输 FastMCP 桥接公共强类型数据模型。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ToolCallAudit(BaseModel):
    """单次异步 MCP 工具调用的审计记录与 MCPToolArtifact 结构化载荷摘要。"""

    model_config = ConfigDict(frozen=True)

    call_id: str
    tool_name: str
    status: Literal["success", "error"]
    arguments: dict[str, Any] = Field(default_factory=dict)
    text_excerpt: str = ""
    structured_content: Any = None


class MCPBridgeReport(BaseModel):
    """Lab 10 双传输 MCP 桥接异步执行的最终结构化交付报告。"""

    model_config = ConfigDict(frozen=True)

    scenario: Literal["bridge", "error-resilience"]
    task: str
    ticket_endpoint: str
    discovered_tools: list[str] = Field(default_factory=list)
    prefixed_config_tools: list[str] = Field(default_factory=list)
    security_guard_message: str = ""
    tool_audits: list[ToolCallAudit] = Field(default_factory=list)
    recovered_from_error: bool = False
    final_answer: str
