"""Lab 03 `ModelRouterMiddleware` 与阿里云百炼兼容的 `BaseDecisionModel` 适配层。

LangChain 1.7 内置 `ModelRouterMiddleware`（`@beta`）强制依赖 `BaseDecisionModel`，
而上游目前仅提供面向 OpenAI 专有 Decisions API 的 `OpenAIDecisions`，不兼容阿里云百炼与
通用 OpenAI 兼容端点。本模块封装轻量 `ChatModelDecisionAdapter(BaseDecisionModel)`，
底层复用公共模型工厂的 `fast` 模型完成结构化分类并返回标准 `ChoiceAnswer`。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
from typing import Any

from langchain.agents.middleware import ModelChoice, ModelRouterMiddleware
from langchain_core.decisions import (
    BaseDecisionModel,
    Choice,
    ChoiceAnswer,
    ClassifierResponse,
    Question,
    State,
)
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel, ConfigDict, Field


# region decision-adapter
class RouteDecisionSchema(BaseModel):
    """分类模型输出的结构化路由判定契约。"""

    choice: str = Field(description="从候选路由键名中选出的最佳模型档位（fast 或 smart）")
    confidence: float = Field(ge=0.0, le=1.0, description="本次路由判断的置信度（0.0 到 1.0）")
    reason: str = Field(description="一句话说明选择该档位的依据")


def _extract_state_text(state: State) -> str:
    """将 `ModelRouterMiddleware` 传入的 `State` 统一抽取为可读文本。"""
    if isinstance(state, BaseMessage):
        return str(state.content)
    if isinstance(state, str):
        return state
    return json.dumps(state, ensure_ascii=False, default=str)


def describe_chat_model(model: BaseChatModel) -> str:
    """提取模型的可读名称，便于路由报告与终端展示。"""
    name = getattr(model, "model_name", None) or getattr(model, "model", None)
    return str(name) if name else model._llm_type


class ChatModelDecisionAdapter(BaseDecisionModel):
    """基于任意 `BaseChatModel` 实现的轻量 `BaseDecisionModel` 适配器。

    无缝兼容阿里云百炼、Ollama、任意 OpenAI 兼容端点以及离线 `ScriptedToolChatModel`。
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    model: str
    chat_model: BaseChatModel

    @classmethod
    def from_chat_model(cls, chat_model: BaseChatModel) -> ChatModelDecisionAdapter:
        """从模型工厂或离线测试替身构造路由决策适配器。"""
        return cls(model=describe_chat_model(chat_model), chat_model=chat_model)

    @property
    def _provider(self) -> str:
        return "chat-model-decision-adapter"

    def _build_choice_answer(
        self,
        question: Choice,
        decision: RouteDecisionSchema,
    ) -> ChoiceAnswer:
        valid_keys = list(question.criteria.keys())
        chosen = decision.choice.strip()
        if chosen not in valid_keys:
            lowered = {k.lower(): k for k in valid_keys}
            chosen = lowered.get(chosen.lower(), valid_keys[0])

        confidence = max(0.0, min(1.0, float(decision.confidence)))
        if len(valid_keys) == 1:
            probabilities = {chosen: 1.0}
        else:
            remainder = max(0.0, 1.0 - confidence) / (len(valid_keys) - 1)
            probabilities = {
                key: round(confidence if key == chosen else remainder, 4) for key in valid_keys
            }

        return ChoiceAnswer(
            type="choice",
            choice=chosen,
            probabilities=probabilities,
            confidence=round(confidence, 4),
        )

    def _classify_choice(self, text: str, question: Choice) -> ChoiceAnswer:
        criteria_json = json.dumps(question.criteria, ensure_ascii=False, indent=2)
        prompt = ChatPromptTemplate.from_messages(
            [
                (
                    "system",
                    "你是一名运维请求复杂度路由分类器。请严格从以下候选档位中选出一个最合适的键名，"
                    "遵循路由准则并输出结构化判断。\n"
                    "路由指引：{instructions}\n"
                    "候选档位与准则：\n{criteria}",
                ),
                ("human", "用户运维请求：{query}"),
            ]
        )
        structured_llm = self.chat_model.with_structured_output(
            RouteDecisionSchema,
            method="function_calling",
        )
        decision = (prompt | structured_llm).invoke(
            {
                "instructions": str(question.instructions),
                "criteria": criteria_json,
                "query": text,
            }
        )
        if not isinstance(decision, RouteDecisionSchema):
            decision = RouteDecisionSchema.model_validate(decision)
        return self._build_choice_answer(question, decision)

    def _classify(
        self,
        state: State,
        questions: dict[str, Question],
    ) -> ClassifierResponse:
        text = _extract_state_text(state)
        answers: dict[str, Any] = {}
        for qid, question in questions.items():
            if not isinstance(question, Choice):
                raise NotImplementedError(
                    "ChatModelDecisionAdapter 仅支持 Choice 路由题型，"
                    f"收到 {type(question).__name__}"
                )
            answers[qid] = self._classify_choice(text, question)
        return ClassifierResponse(model=self.model, answers=answers)


ROUTING_INSTRUCTIONS = (
    "在保证诊断质量的前提下优先选择更低成本的模型档位："
    "单域只读查询、账单/告警概览或明显越权的权限拦截选 fast；"
    "跨多个运维域（如 K8s + 数据库 + 故障工单/发布）的复杂根因排查或综合处置规划选 smart。"
)


def build_model_router(
    *,
    fast_model: BaseChatModel,
    smart_model: BaseChatModel,
    classifier_model: BaseChatModel,
) -> ModelRouterMiddleware:
    """构造驱动 `fast`（轻量快速）与 `smart`（高推理主力）双档切换的 `ModelRouterMiddleware`。"""
    return ModelRouterMiddleware(
        choices={
            "fast": ModelChoice(
                model=fast_model,
                criteria=(
                    "单域只读运维查询（如查月度账单、单服务告警、值班表）或简单权限边界说明。"
                ),
            ),
            "smart": ModelChoice(
                model=smart_model,
                criteria=(
                    "跨多个运维域（例如 K8s Pod OOM + 数据库连接池 + 近期发布/故障工单）的"
                    "复杂故障根因排查、关联取证与分级处置方案制定。"
                ),
            ),
        },
        instructions=ROUTING_INSTRUCTIONS,
        classifier=ChatModelDecisionAdapter.from_chat_model(classifier_model),
    )


# endregion decision-adapter
