"""Lab 09 自反思 Agentic RAG 状态机与零幻觉拒答强类型数据模型。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import operator
from typing import Annotated, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field


# region agentic-rag-schemas
class EvidenceItem(BaseModel):
    """单条带确定性证据编号（C1/C2/...）与相关性评级的检索片段。"""

    model_config = ConfigDict(frozen=True)

    evidence_id: str
    chunk_id: str
    doc_id: str
    domain: str
    severity: str
    section: str
    rerank_score: float
    text: str
    relevant: bool = False
    grade_reason: str = ""


class DocumentGradeDecision(BaseModel):
    """单条候选证据的相关性判定结构化输出。"""

    evidence_id: str = Field(description="候选证据编号，例如 C1、C2。")
    relevant: bool = Field(description="该证据是否能够直接回答原始工程问题的核心条款。")
    reason: str = Field(description="简明中文判定理由（不超过 40 字）。")


class RelevanceGradeBatch(BaseModel):
    """相关性评分节点的批量结构化输出。"""

    decisions: list[DocumentGradeDecision] = Field(
        default_factory=list,
        description="按候选证据逐条给出的相关性判定列表。",
    )
    gap_note: str = Field(
        default="",
        description="当相关证据不足时，明确说明缺失的合规/故障条款线索供下一步查询改写。",
    )


class QueryRewriteOutput(BaseModel):
    """查询改写节点的结构化输出。"""

    rewritten_query: str = Field(description="改写后更精准的企业合规/生产故障专业检索词。")
    rationale: str = Field(description="简述改写思路与补充的专业关键词。")


class GroundedDraftOutput(BaseModel):
    """溯源生成节点的结构化输出，强制显式声明全部引用编号。"""

    answer: str = Field(
        description=(
            "仅依据已通过评分的证据生成的精准中文解答，关键结论末尾须标注 [C1]/[C2] 等证据编号。"
        )
    )
    cited_ids: list[str] = Field(
        default_factory=list,
        description="回答正文中实际标注的全部证据编号列表，例如 ['C1', 'C2']。",
    )


class AgenticRAGReport(BaseModel):
    """Lab 09 自反思 Agentic RAG 状态机最终结构化交付报告。"""

    model_config = ConfigDict(frozen=True)

    status: Literal["grounded", "refused"]
    original_query: str
    final_query: str
    query_history: list[str]
    rewrite_count: int
    max_rewrites: int
    citation_retry_count: int
    citation_errors: list[str] = Field(default_factory=list)
    answer: str
    cited_evidence: list[EvidenceItem] = Field(default_factory=list)
    graded_evidence: list[EvidenceItem] = Field(default_factory=list)
    refusal_reason: str = ""
    escalation_guidance: str = ""
    audit_trace: list[str] = Field(default_factory=list)


class AgenticRAGState(TypedDict, total=False):
    """6 节点自反思 Agentic RAG 的 LangGraph 显式状态定义。"""

    original_query: str
    current_query: str
    query_history: Annotated[list[str], operator.add]
    retrieved_docs: list[EvidenceItem]
    graded_docs: list[EvidenceItem]
    all_graded_snapshot: list[EvidenceItem]
    gap_note: str
    rewrite_count: int
    max_rewrites: int
    draft_answer: str
    cited_ids: list[str]
    citation_errors: list[str]
    citation_retry_count: int
    max_citation_retries: int
    status: Literal["grounded", "refused"]
    final_report: AgenticRAGReport
    audit_trace: Annotated[list[str], operator.add]


# endregion agentic-rag-schemas
