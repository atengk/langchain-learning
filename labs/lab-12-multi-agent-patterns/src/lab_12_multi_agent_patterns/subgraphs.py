"""拓扑 4：Subgraphs 状态隔离（私有中间草稿零泄漏至父图）。

将多步安全合规审查编译为持有独立私有状态字段（`internal_scratchpad`、`raw_audit_trace`）
的 2 节点子图（`analyze_checklist → score_risk`）：
- 父图 State Schema 严禁声明任何子图私有键；
- 父图通过显式入参映射与出参投影适配器节点调用编译子图，仅将公开 `ExpertAssessment`
  投影回父图，并在终态显式核验零私有键泄漏。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import operator
from collections.abc import Mapping
from typing import Annotated, Any, TypedDict

from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from lab_12_multi_agent_patterns.experts import invoke_expert_assessment, resolve_expert_model
from lab_12_multi_agent_patterns.schemas import (
    ExpertAssessment,
    ExpertRole,
    ModelTier,
    ProposalBrief,
    ReviewVerdict,
    TopologyMetrics,
    default_order_migration_proposal,
    synthesize_verdict_from_assessments,
)
from langchain_learning.config import Settings, get_settings

SUBGRAPH_PRIVATE_KEYS: tuple[str, ...] = ("internal_scratchpad", "raw_audit_trace")


# region subgraph-isolation
class SecuritySubgraphState(TypedDict, total=False):
    """安全审查独立子图状态（含绝不允许泄漏给父图的私有中间字段）。"""

    proposal: dict[str, Any]
    internal_scratchpad: list[str]
    raw_audit_trace: list[str]
    public_assessment: dict[str, Any]


class SubgraphParentState(TypedDict, total=False):
    """父图公开状态（刻意不包含 `internal_scratchpad` 与 `raw_audit_trace`）。"""

    proposal: dict[str, Any]
    assessments: Annotated[list[dict[str, Any]], operator.add]
    route_trace: Annotated[list[str], operator.add]
    verdict: dict[str, Any] | None


def build_security_audit_subgraph(
    *,
    model: BaseChatModel | None = None,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """构建 2 节点安全合规审查私有子图（`analyze_checklist → score_risk`）。"""
    cfg = settings or get_settings()
    sec_model = resolve_expert_model("security", model=model, tier=tier, settings=cfg)

    def analyze_checklist(state: SecuritySubgraphState) -> dict[str, Any]:
        """第 1 步：确定性合规清单初筛，把敏感中间推理草稿写入子图私有状态。"""
        proposal = ProposalBrief.model_validate(state["proposal"])
        scope = proposal.data_compliance_scope
        scratchpad: list[str] = []
        raw_trace: list[str] = ["[subgraph:analyze_checklist] 启动 PII 与跨境合规逐项自检"]

        if "手机号" in scope or "PII" in scope or "地址" in scope:
            scratchpad.append("CHK-PII-01: 检出收货人手机号/地址等个人敏感字段进入双写事件载荷")
            raw_trace.append("[private-hit] CHK-PII-01=TRIGGERED (field_masking_required)")
        else:
            scratchpad.append("CHK-PII-01: 未检出显式 PII 明文字段")
            raw_trace.append("[private-hit] CHK-PII-01=CLEAR")

        if "审计" in scope or "180" in scope:
            scratchpad.append("CHK-AUD-02: 方案已声明双写差异审计日志留存周期要求")
            raw_trace.append("[private-hit] CHK-AUD-02=DECLARED")
        else:
            scratchpad.append("CHK-AUD-02: 缺少审计日志留存周期承诺，需强制补齐")
            raw_trace.append("[private-hit] CHK-AUD-02=MISSING")

        if "跨可用区" in scope or "同步" in scope:
            scratchpad.append("CHK-NET-03: 跨可用区 CDC 同步需校验传输层 TLS 与字段加密水印")
            raw_trace.append("[private-hit] CHK-NET-03=VERIFY_TLS_AND_WATERMARK")

        return {
            "internal_scratchpad": scratchpad,
            "raw_audit_trace": raw_trace,
        }

    def score_risk(state: SecuritySubgraphState) -> dict[str, Any]:
        """第 2 步：消费私有草稿产出结构化公开评估 `public_assessment`。"""
        proposal = ProposalBrief.model_validate(state["proposal"])
        scratchpad = list(state.get("internal_scratchpad", []))
        raw_trace = list(state.get("raw_audit_trace", []))

        assessment = invoke_expert_assessment(
            "security",
            proposal,
            model=sec_model,
            extra_context="\n".join(scratchpad),
        )
        raw_trace.append(
            f"[subgraph:score_risk] 汇总 {len(scratchpad)} 条私有草稿 -> "
            f"score={assessment.score}, risk={assessment.risk_level}"
        )
        return {
            "raw_audit_trace": raw_trace,
            "public_assessment": assessment.model_dump(),
        }

    sub_builder = StateGraph(SecuritySubgraphState)
    sub_builder.add_node("analyze_checklist", analyze_checklist)
    sub_builder.add_node("score_risk", score_risk)
    sub_builder.add_edge(START, "analyze_checklist")
    sub_builder.add_edge("analyze_checklist", "score_risk")
    sub_builder.add_edge("score_risk", END)

    return sub_builder.compile()


def build_subgraph_isolated_graph(
    *,
    expert_models: Mapping[ExpertRole, BaseChatModel] | None = None,
    model: BaseChatModel | None = None,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """构建通过显式入参映射与出参投影隔离私有子图状态的父图。"""
    cfg = settings or get_settings()
    sec_model = resolve_expert_model(
        "security",
        model=model,
        expert_models=expert_models,
        tier=tier,
        settings=cfg,
    )
    arch_model = resolve_expert_model(
        "architecture",
        model=model,
        expert_models=expert_models,
        tier=tier,
        settings=cfg,
    )
    finops_model = resolve_expert_model(
        "finops",
        model=model,
        expert_models=expert_models,
        tier=tier,
        settings=cfg,
    )
    security_subgraph = build_security_audit_subgraph(model=sec_model, tier=tier, settings=cfg)

    def run_security_subgraph(state: SubgraphParentState) -> dict[str, Any]:
        """显式适配器节点：仅映射必要入参进子图，仅投影公开评估回父图，丢弃全部私有键。"""
        sub_result = security_subgraph.invoke(
            {
                "proposal": state["proposal"],
                "internal_scratchpad": [],
                "raw_audit_trace": [],
            }
        )
        public_assessment = ExpertAssessment.model_validate(sub_result["public_assessment"])
        private_item_count = len(sub_result.get("internal_scratchpad", [])) + len(
            sub_result.get("raw_audit_trace", [])
        )
        return {
            "assessments": [public_assessment.model_dump()],
            "route_trace": [
                f"subgraph[security] -> {public_assessment.score}/{public_assessment.risk_level}"
                f"(丢弃{private_item_count}条私有记录)"
            ],
        }

    def run_peer_reviews(state: SubgraphParentState) -> dict[str, Any]:
        """补充高可用架构与 FinOps 评审，使四拓扑输出口径完全对齐。"""
        proposal = ProposalBrief.model_validate(state["proposal"])
        arch_assessment = invoke_expert_assessment("architecture", proposal, model=arch_model)
        finops_assessment = invoke_expert_assessment("finops", proposal, model=finops_model)
        return {
            "assessments": [arch_assessment.model_dump(), finops_assessment.model_dump()],
            "route_trace": [
                f"parent[architecture] -> score={arch_assessment.score}",
                f"parent[finops] -> score={finops_assessment.score}",
            ],
        }

    def synthesize_verdict(state: SubgraphParentState) -> dict[str, Any]:
        leaked = [key for key in SUBGRAPH_PRIVATE_KEYS if key in state]
        parsed = [ExpertAssessment.model_validate(item) for item in state.get("assessments", [])]
        metrics = TopologyMetrics(
            control_flow="显式入参/出参适配器挂载独立子图",
            model_calls=len(parsed),
            parallel_branches=1,
            private_state_isolated=len(leaked) == 0,
            private_keys_leaked=leaked,
        )
        verdict = synthesize_verdict_from_assessments(
            topology="subgraphs",
            assessments=parsed,
            trace=list(state.get("route_trace", [])),
            metrics=metrics,
            summary=(
                "安全审查 2 节点私有子图已完成隔离运行并仅投影公开评估至父图，"
                f"私有键泄漏检测={leaked or '0 泄漏'}。"
            ),
        )
        return {"verdict": verdict.model_dump()}

    parent = StateGraph(SubgraphParentState)
    parent.add_node("run_security_subgraph", run_security_subgraph)
    parent.add_node("run_peer_reviews", run_peer_reviews)
    parent.add_node("synthesize_verdict", synthesize_verdict)

    parent.add_edge(START, "run_security_subgraph")
    parent.add_edge("run_security_subgraph", "run_peer_reviews")
    parent.add_edge("run_peer_reviews", "synthesize_verdict")
    parent.add_edge("synthesize_verdict", END)

    return parent.compile()


# endregion subgraph-isolation


def run_subgraph_isolated_review(
    *,
    proposal: ProposalBrief | None = None,
    expert_models: Mapping[ExpertRole, BaseChatModel] | None = None,
    model: BaseChatModel | None = None,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
) -> ReviewVerdict:
    """运行 Subgraphs 状态隔离拓扑并返回统一 `ReviewVerdict`。"""
    active_proposal = proposal or default_order_migration_proposal()
    graph = build_subgraph_isolated_graph(
        expert_models=expert_models,
        model=model,
        tier=tier,
        settings=settings,
    )
    final_state = graph.invoke(
        {
            "proposal": active_proposal.model_dump(),
            "assessments": [],
            "route_trace": [],
        }
    )
    return ReviewVerdict.model_validate(final_state["verdict"])
