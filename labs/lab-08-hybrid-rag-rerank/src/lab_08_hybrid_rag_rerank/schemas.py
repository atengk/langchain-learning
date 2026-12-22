"""Lab 08 多版本 API 混合检索与二阶段精排强类型数据模型。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from langchain_learning import MilvusSearchHit


# region rag-schemas
class ModeComparisonReport(BaseModel):
    """同一查询下纯稠密、纯稀疏与原生 RRF 混合检索的对照结果。"""

    model_config = ConfigDict(frozen=True)

    query: str
    api_version: str | None = None
    filter_expr: str | None = None
    dense_hits: list[MilvusSearchHit] = Field(default_factory=list)
    sparse_hits: list[MilvusSearchHit] = Field(default_factory=list)
    hybrid_hits: list[MilvusSearchHit] = Field(default_factory=list)


class RerankShiftRecord(BaseModel):
    """二阶段精排前后的名次与分数跃迁记录。"""

    model_config = ConfigDict(frozen=True)

    chunk_id: str
    doc_id: str
    api_version: str
    section: str
    coarse_rank: int = Field(ge=1)
    rerank_rank: int = Field(ge=1)
    rank_delta: int
    coarse_score: float
    rerank_score: float
    excerpt: str


class HybridRAGAnswer(BaseModel):
    """基于精排证据合成的带 `[doc_id#section]` 溯源引用强类型回答。"""

    summary: str = Field(
        description="面向工程开发者的精准中文解答，关键结论末尾须以 [doc_id#section] 标明证据出处。"
    )
    citations: list[str] = Field(
        default_factory=list,
        description="实际引用到的证据标识列表，格式严格为 'doc_id#section'。",
    )
    api_version: str = Field(
        default="v2",
        description="本回答所依据的 API 规范版本（如 v2 或 all）。",
    )


class HybridRAGResult(BaseModel):
    """Lab 08 单程高精度检索、精排与溯源合成全流程交付结果。"""

    model_config = ConfigDict(frozen=True)

    query: str
    api_version: str | None
    collection_name: str
    indexed_chunk_count: int
    comparison: ModeComparisonReport
    rerank_backend: str
    rerank_shifts: list[RerankShiftRecord]
    answer: HybridRAGAnswer


# endregion rag-schemas
