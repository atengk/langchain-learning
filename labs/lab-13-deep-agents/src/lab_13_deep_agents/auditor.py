"""自定义 2 节点纯确定性 LangGraph 审查子图（作为 Deep Agents `CompiledSubAgent` 接入）。

演示如何将既有 LangGraph 工程规则校验图无缝嵌入 `create_deep_agent(subagents=[...])`：
- 状态继承 `MessagesState`（满足 `CompiledSubAgent` 要求含 `messages` 键的契约），
  并在终态节点写入 `structured_response: DesignAuditResult`；
- `deepagents` 会自动检测非空 `structured_response` 并将其 JSON 序列化回传主代理 `task` 工具；
- 全链路零模型调用、零幻觉漂移，共享同一沙箱 `BackendProtocol` 读取 `/outputs/design-spec.md`。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import re
from typing import Any

from deepagents.backends.protocol import BackendProtocol
from langchain_core.messages import AIMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph

from lab_13_deep_agents.schemas import (
    REQUIRED_GUARDRAILS,
    REQUIRED_SPEC_SECTIONS,
    DesignAuditResult,
)

DEFAULT_SPEC_VIRTUAL_PATH = "/outputs/design-spec.md"
_VIRTUAL_PATH_PATTERN = re.compile(r"(/[A-Za-z0-9_./-]+\.md)")


# region compiled-subagent-auditor
class ComplianceAuditState(MessagesState, total=False):
    """2 节点确定性审查子图状态（包含 `messages` 与 `structured_response` 契约键）。"""

    target_path: str
    raw_content: str
    read_error: str | None
    present_sections: list[str]
    missing_sections: list[str]
    missing_guardrails: list[str]
    structured_response: DesignAuditResult | None


def _extract_target_path(messages: list[Any], default_path: str) -> str:
    """从父代理委派的 `task` 描述消息中提取待审虚拟 Markdown 路径。"""
    for msg in reversed(messages):
        text = str(getattr(msg, "content", "") or "")
        match = _VIRTUAL_PATH_PATTERN.search(text)
        if match:
            candidate = match.group(1)
            if candidate.startswith("/outputs/"):
                return candidate
    return default_path


def build_compliance_auditor_subgraph(
    backend: BackendProtocol,
    *,
    default_target_path: str = DEFAULT_SPEC_VIRTUAL_PATH,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """构建 2 节点纯确定性设计文档合规审查子图（`inspect_sections → score_compliance`）。"""

    def inspect_sections(state: ComplianceAuditState) -> dict[str, Any]:
        """节点 1：经共享沙箱 `backend` 读取目标设计文档并逐条核查 5 大必含章节与 4 项基线。"""
        target_path = state.get("target_path") or _extract_target_path(
            list(state.get("messages", [])),
            default_target_path,
        )
        responses = backend.download_files([target_path])
        resp = responses[0] if responses else None
        if resp is None or resp.error is not None or resp.content is None:
            err = resp.error if resp is not None else "empty_response"
            return {
                "target_path": target_path,
                "raw_content": "",
                "read_error": str(err),
                "present_sections": [],
                "missing_sections": list(REQUIRED_SPEC_SECTIONS),
                "missing_guardrails": [label for label, _ in REQUIRED_GUARDRAILS],
            }

        text = resp.content.decode("utf-8", errors="replace")
        present: list[str] = []
        missing_sections: list[str] = []
        for heading in REQUIRED_SPEC_SECTIONS:
            if heading in text:
                present.append(heading)
            else:
                missing_sections.append(heading)

        # 剥离 Markdown 标题行再查基线关键词，避免空章节标题造成假阳性得分
        body_lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
        lower_body = "\n".join(body_lines).lower()
        missing_guardrails: list[str] = []
        for label, keywords in REQUIRED_GUARDRAILS:
            if not any(kw.lower() in lower_body for kw in keywords):
                missing_guardrails.append(label)

        return {
            "target_path": target_path,
            "raw_content": text,
            "read_error": None,
            "present_sections": present,
            "missing_sections": missing_sections,
            "missing_guardrails": missing_guardrails,
        }

    def score_compliance(state: ComplianceAuditState) -> dict[str, Any]:
        """节点 2：按章节与基线覆盖率计算确定性得分，写入 `structured_response` 回传主代理。"""
        target_path = state.get("target_path", default_target_path)
        read_error = state.get("read_error")
        present = list(state.get("present_sections", []))
        missing_sections = list(state.get("missing_sections", []))
        missing_guardrails = list(state.get("missing_guardrails", []))

        if read_error is not None:
            result = DesignAuditResult(
                target_path=target_path,
                passed=False,
                score=0,
                present_sections=[],
                missing_sections=missing_sections,
                missing_guardrails=missing_guardrails,
                summary=f"无法读取 {target_path}（error={read_error}），请先落盘设计文档再复审。",
            )
        else:
            section_score = round(60 * len(present) / len(REQUIRED_SPEC_SECTIONS))
            hit_guardrails = len(REQUIRED_GUARDRAILS) - len(missing_guardrails)
            guardrail_score = round(40 * hit_guardrails / len(REQUIRED_GUARDRAILS))
            total_score = section_score + guardrail_score
            passed = not missing_sections and not missing_guardrails
            if passed:
                summary = (
                    f"{target_path} 审查通过（100/100）：完整覆盖全部 5 大规范章节与 "
                    "4 项幂等/脱敏/审计/回滚基线。"
                )
            else:
                gaps = missing_sections + missing_guardrails
                summary = (
                    f"{target_path} 审查未通过（{total_score}/100），"
                    f"待补齐 {len(gaps)} 项：{'、'.join(gaps)}。"
                )
            result = DesignAuditResult(
                target_path=target_path,
                passed=passed,
                score=total_score,
                present_sections=present,
                missing_sections=missing_sections,
                missing_guardrails=missing_guardrails,
                summary=summary,
            )

        return {
            "messages": [AIMessage(content=result.summary)],
            "structured_response": result,
        }

    builder = StateGraph(ComplianceAuditState)
    builder.add_node("inspect_sections", inspect_sections)
    builder.add_node("score_compliance", score_compliance)
    builder.add_edge(START, "inspect_sections")
    builder.add_edge("inspect_sections", "score_compliance")
    builder.add_edge("score_compliance", END)

    return builder.compile()


# endregion compiled-subagent-auditor
