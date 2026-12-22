"""四大官方多智能体协作拓扑同输入横向对比入口。

在同一份 `ProposalBrief` 上顺序运行选定或全部四种拓扑（`subagents`、`handoffs`、
`send`、`subgraphs`），输出统一结构化对比报告供 CLI 表格与自动化断言复用。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from collections.abc import Mapping

from langchain_core.language_models.chat_models import BaseChatModel

from lab_12_multi_agent_patterns.handoffs import run_handoffs_review
from lab_12_multi_agent_patterns.schemas import (
    ExpertRole,
    ModelTier,
    ProposalBrief,
    ReviewVerdict,
    TopologyChoice,
    TopologyComparisonReport,
    TopologyName,
    default_order_migration_proposal,
)
from lab_12_multi_agent_patterns.send_parallel import run_send_parallel_review
from lab_12_multi_agent_patterns.subagents import run_subagents_review
from lab_12_multi_agent_patterns.subgraphs import run_subgraph_isolated_review
from langchain_learning.config import Settings

ALL_TOPOLOGIES: tuple[TopologyName, ...] = ("subagents", "handoffs", "send", "subgraphs")


def run_topology_comparison(
    *,
    proposal: ProposalBrief | None = None,
    topology: TopologyChoice = "all",
    supervisor_model: BaseChatModel | None = None,
    expert_models: Mapping[ExpertRole, BaseChatModel] | None = None,
    handoff_models: Mapping[ExpertRole, BaseChatModel] | None = None,
    model: BaseChatModel | None = None,
    max_handoffs: int = 4,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
) -> TopologyComparisonReport:
    """在同一技术方案输入下运行一种或全部四种协作拓扑并汇总对比报告。"""
    active_proposal = proposal or default_order_migration_proposal()
    targets: tuple[TopologyName, ...] = ALL_TOPOLOGIES if topology == "all" else (topology,)
    verdicts: list[ReviewVerdict] = []

    for item in targets:
        if item == "subagents":
            verdicts.append(
                run_subagents_review(
                    proposal=active_proposal,
                    supervisor_model=supervisor_model,
                    expert_models=expert_models,
                    model=model,
                    tier=tier,
                    settings=settings,
                )
            )
        elif item == "handoffs":
            verdicts.append(
                run_handoffs_review(
                    proposal=active_proposal,
                    expert_models=handoff_models or expert_models,
                    model=model,
                    max_handoffs=max_handoffs,
                    tier=tier,
                    settings=settings,
                )
            )
        elif item == "send":
            verdicts.append(
                run_send_parallel_review(
                    proposal=active_proposal,
                    expert_models=expert_models,
                    model=model,
                    tier=tier,
                    settings=settings,
                )
            )
        else:
            verdicts.append(
                run_subgraph_isolated_review(
                    proposal=active_proposal,
                    expert_models=expert_models,
                    model=model,
                    tier=tier,
                    settings=settings,
                )
            )

    return TopologyComparisonReport(proposal=active_proposal, verdicts=verdicts)
