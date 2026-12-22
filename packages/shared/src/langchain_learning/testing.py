"""离线确定性测试替身（Offline Test Double）。

为全仓 `uv run pytest` 离线回归与 CI 门禁提供零外网、零费用、100% 确定性的模型与向量替身，
原生兼容 LangChain 1.7 `create_agent`（含工具绑定 `bind_tools` 与 `ToolStrategy` 结构化输出）
以及 LCEL `with_structured_output`。

@author Ateng
@since 2026-12-18
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.callbacks import (
    AsyncCallbackManagerForLLMRun,
    CallbackManagerForLLMRun,
)
from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable, RunnableLambda
from langchain_core.tools import BaseTool
from pydantic import BaseModel, ConfigDict, Field


class _ScriptedCursor:
    """共享脚本游标，使 `bind_tools` 派生实例仍按序消费同一回复序列并记录全部调用。"""

    def __init__(self, responses: Sequence[AIMessage | Exception]) -> None:
        self.responses: list[AIMessage | Exception] = list(responses)
        self.index = 0
        self.invocations: list[list[BaseMessage]] = []

    def next_message(self, messages: list[BaseMessage]) -> AIMessage:
        self.invocations.append(list(messages))
        if self.index >= len(self.responses):
            raise IndexError(
                f"离线测试替身预设回复已耗尽（共 {len(self.responses)} 条，"
                f"当前触发第 {self.index + 1} 次模型调用）。"
            )
        item = self.responses[self.index]
        self.index += 1
        if isinstance(item, Exception):
            raise item
        return item


class ScriptedToolChatModel(BaseChatModel):
    """支持工具调用、结构化输出与调用轨迹断言的确定性离线对话模型替身。"""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    cursor: _ScriptedCursor
    bound_tool_names: list[str] = Field(default_factory=list)
    structured_responses: list[Any] = Field(default_factory=list)

    @classmethod
    def from_messages(
        cls,
        responses: Sequence[AIMessage | Exception],
        *,
        structured_responses: Sequence[Any] = (),
    ) -> ScriptedToolChatModel:
        """按预设的 `AIMessage | Exception` 响应序列构造测试替身。

        Args:
            responses: 供 `create_agent` 每轮依次消费的响应列表（可携带 `tool_calls`，
                或混入 `Exception` 实例以确定性模拟模型瞬态故障/超时/降级）。
            structured_responses: 可选，供 `with_structured_output` 直接消费的结构化对象列表。

        Returns:
            可直接传入 `create_agent(model=...)` 或 LCEL 管道的离线测试替身。
        """
        return cls(
            cursor=_ScriptedCursor(responses),
            structured_responses=list(structured_responses),
        )

    @property
    def _llm_type(self) -> str:
        return "scripted-tool-chat-model"

    @property
    def invocations(self) -> list[list[BaseMessage]]:
        """返回截至当前所有轮次传入模型的完整消息历史记录。"""
        return self.cursor.invocations

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[Any, AIMessage]:
        """兼容 `create_agent` 工具绑定契约，共享同一脚本游标。"""
        names: list[str] = []
        for tool in tools:
            if isinstance(tool, BaseTool):
                names.append(tool.name)
            elif isinstance(tool, dict):
                fn = tool.get("function", {})
                names.append(str(fn.get("name") or tool.get("name") or "dict_tool"))
            else:
                names.append(getattr(tool, "__name__", str(tool)))
        return ScriptedToolChatModel(
            cursor=self.cursor,
            bound_tool_names=names,
            structured_responses=self.structured_responses,
        )

    def with_structured_output(
        self,
        schema: dict[str, Any] | type,
        **kwargs: Any,
    ) -> Runnable[Any, Any]:
        """兼容 LCEL `prompt | model.with_structured_output(Schema)` 离线单测。"""
        queue = list(self.structured_responses)

        def _invoke(prompt_input: Any) -> Any:
            if queue:
                return queue.pop(0)
            msg = self.cursor.next_message(
                prompt_input.to_messages() if hasattr(prompt_input, "to_messages") else []
            )
            if isinstance(schema, type) and issubclass(schema, BaseModel):
                return schema.model_validate_json(str(msg.content))
            return msg.content

        return RunnableLambda(_invoke)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        reply = self.cursor.next_message(messages)
        return ChatResult(generations=[ChatGeneration(message=reply)])

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        return self._generate(messages, stop=stop, **kwargs)


class DeterministicEmbeddings(Embeddings):
    """基于哈希的确定性离线伪向量嵌入替身（零网络、固定维度单位向量）。"""

    def __init__(self, dimensions: int = 16) -> None:
        if dimensions <= 0:
            raise ValueError("向量维度必须为正整数。")
        self.dimensions = dimensions

    def embed_query(self, text: str) -> list[float]:
        """将单条文本确定性映射为单位归一化向量。"""
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        raw = [((digest[i % len(digest)] / 255.0) * 2.0 - 1.0) for i in range(self.dimensions)]
        norm = math.sqrt(sum(v * v for v in raw)) or 1.0
        return [round(v / norm, 6) for v in raw]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """批量将文本列表映射为单位归一化向量列表。"""
        return [self.embed_query(text) for text in texts]
