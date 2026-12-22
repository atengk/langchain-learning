"""Lab 12 离线确定性回归测试与阿里云百炼真网冒烟测试。

严格面向最高公开接缝验证 4 种官方多智能体协作拓扑与横向对比器：
1. `build_subagents_tool_reviewer` / `run_subagents_review`（Subagents-as-Tools 上下文隔离）；
2. `build_handoffs_graph` / `run_handoffs_review`（控制权移交 Handoff 与 max_handoffs 熔断）；
3. `build_send_parallel_graph` / `run_send_parallel_review`（Router + Send 动态并行聚合）；
4. `build_subgraph_isolated_graph` / `run_subgraph_isolated_review`（Subgraphs 私有状态零泄漏）；
5. `run_topology_comparison`（同一 ProposalBrief 下四拓扑横向对比）。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import re

import pytest
from langchain_core.messages import AIMessage

from langchain_learning.testing import ScriptedToolChatModel


def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """隔离宿主机环境变量，确保默认离线单测不读取真实 API 密钥。"""
    for key in ("DASHSCOPE_API_KEY", "LLM_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)


def test_subagents_as_tools_aggregates_three_experts_into_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Subagents-as-Tools：Supervisor 通过 @tool 分发精简子任务并收敛 3 位专家摘要。"""
    from lab_12_multi_agent_patterns import (
        ExpertAssessment,
        default_order_migration_proposal,
        run_subagents_review,
    )

    _isolate_env(monkeypatch)
    proposal = default_order_migration_proposal()

    supervisor_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-sec",
                        "name": "review_security_compliance",
                        "args": {"focus": "检查拆库双写期 PII 脱敏与审计日志边界"},
                    },
                    {
                        "id": "call-arch",
                        "name": "review_architecture_resilience",
                        "args": {"focus": "检查分库键热点与事件总线幂等消费"},
                    },
                    {
                        "id": "call-finops",
                        "name": "review_finops_capacity",
                        "args": {"focus": "检查双写窗口 RDS 与消息队列增量预算"},
                    },
                ],
            ),
            AIMessage(
                content=(
                    "综合安全、架构与 FinOps 三位专家摘要，建议附条件放行："
                    "先补齐消费者幂等键、双写脱敏核验与 14 天旧实例下线计划。"
                )
            ),
        ]
    )
    expert_models = {
        "security": ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                ExpertAssessment(
                    expert="security",
                    score=76,
                    risk_level="medium",
                    findings=["双写同步链路包含手机号与收货地址明文字段"],
                    recommendations=["在 CDC 同步层开启字段级加密与审计水印"],
                )
            ],
        ),
        "architecture": ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                ExpertAssessment(
                    expert="architecture",
                    score=82,
                    risk_level="medium",
                    findings=["按 user_id 分 16 库存在头部商户写入倾斜风险"],
                    recommendations=["引入订单号哈希路由并落地 Outbox 幂等投递"],
                )
            ],
        ),
        "finops": ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                ExpertAssessment(
                    expert="finops",
                    score=86,
                    risk_level="low",
                    findings=["双写过渡期 21 天叠加实例月增预算约 18%"],
                    recommendations=["压降过渡期至 14 天并开启冷归档分层"],
                )
            ],
        ),
    }

    verdict = run_subagents_review(
        proposal=proposal,
        supervisor_model=supervisor_model,
        expert_models=expert_models,
    )

    assert verdict.topology == "subagents"
    assert verdict.decision == "approve_with_conditions"
    assert verdict.overall_score == 81
    assert {item.expert for item in verdict.assessments} == {"security", "architecture", "finops"}
    assert len(verdict.handoff_or_route_trace) == 3
    assert verdict.metrics.model_calls == 5
    assert verdict.metrics.parallel_branches == 1
    assert verdict.metrics.private_state_isolated is True


def test_handoffs_relays_across_experts_and_triggers_max_handoffs_fuse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """控制权移交（Handoff）：跨专家 Command.PARENT 接力正常收口，且超限时由 max_handoffs 熔断。"""
    from lab_12_multi_agent_patterns import (
        build_handoffs_graph,
        default_order_migration_proposal,
        run_handoffs_review,
    )

    _isolate_env(monkeypatch)
    proposal = default_order_migration_proposal()

    # 1) 正常去中心化接力：security -> architecture -> finops -> finalize
    relay_models = {
        "security": ScriptedToolChatModel.from_messages(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "ho-1",
                            "name": "handoff_to_expert",
                            "args": {
                                "target_expert": "architecture",
                                "score": 78,
                                "risk_level": "medium",
                                "findings": ["CDC 同步通道含收货人手机号与地址明文"],
                                "recommendations": ["在同步链路落盘前启用字段脱敏与审计水印"],
                                "reason": "需架构专家核查脱敏后对分库键路由与吞吐的影响",
                            },
                        }
                    ],
                )
            ]
        ),
        "architecture": ScriptedToolChatModel.from_messages(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "ho-2",
                            "name": "handoff_to_expert",
                            "args": {
                                "target_expert": "finops",
                                "score": 80,
                                "risk_level": "medium",
                                "findings": ["user_id 哈希分片存在大商户写入倾斜"],
                                "recommendations": ["改用订单号哈希并落 Outbox 幂等表"],
                                "reason": "需 FinOps 核算 21 天双写与新增 Outbox 实例预算",
                            },
                        }
                    ],
                )
            ]
        ),
        "finops": ScriptedToolChatModel.from_messages(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "ho-3",
                            "name": "complete_handoff_review",
                            "args": {
                                "score": 85,
                                "risk_level": "low",
                                "findings": ["双写过渡期预算增幅可控在 18% 内"],
                                "recommendations": ["将过渡期压至 14 天并启用历史冷归档"],
                            },
                        }
                    ],
                )
            ]
        ),
    }

    verdict = run_handoffs_review(
        proposal=proposal,
        expert_models=relay_models,
        max_handoffs=4,
    )

    assert verdict.topology == "handoffs"
    assert verdict.decision == "approve_with_conditions"
    assert verdict.overall_score == 81
    assert [item.expert for item in verdict.assessments] == ["security", "architecture", "finops"]
    assert any("security->architecture" in entry for entry in verdict.handoff_or_route_trace)
    assert any("architecture->finops" in entry for entry in verdict.handoff_or_route_trace)

    # 2) 循环互相移交：达到 max_handoffs=2 时精准熔断进入 finalize
    loop_models = {
        "security": ScriptedToolChatModel.from_messages(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "loop-1",
                            "name": "handoff_to_expert",
                            "args": {
                                "target_expert": "architecture",
                                "score": 70,
                                "risk_level": "medium",
                                "findings": ["首轮安全风险"],
                                "recommendations": ["补充脱敏"],
                                "reason": "转架构确认",
                            },
                        }
                    ],
                ),
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "loop-3",
                            "name": "handoff_to_expert",
                            "args": {
                                "target_expert": "architecture",
                                "score": 72,
                                "risk_level": "medium",
                                "findings": ["二次安全确认"],
                                "recommendations": ["再次核验"],
                                "reason": "继续互踢应触发熔断",
                            },
                        }
                    ],
                ),
            ]
        ),
        "architecture": ScriptedToolChatModel.from_messages(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "loop-2",
                            "name": "handoff_to_expert",
                            "args": {
                                "target_expert": "security",
                                "score": 75,
                                "risk_level": "medium",
                                "findings": ["需安全复核加密性能"],
                                "recommendations": ["安全再评"],
                                "reason": "踢回安全复查",
                            },
                        }
                    ],
                )
            ]
        ),
        "finops": ScriptedToolChatModel.from_messages([]),
    }

    graph = build_handoffs_graph(expert_models=loop_models, max_handoffs=2)
    raw_state = graph.invoke(
        {
            "messages": [{"role": "user", "content": f"评审方案：{proposal.title}"}],
            "proposal": proposal.model_dump(),
            "active_agent": "security_agent",
            "assessments": [],
            "handoff_log": [],
            "handoff_count": 0,
            "max_handoffs": 2,
            "fuse_triggered": False,
        }
    )

    assert raw_state["fuse_triggered"] is True
    assert raw_state["handoff_count"] == 2
    assert any("FUSE" in item for item in raw_state["handoff_log"])
    assert raw_state["verdict"] is not None

    # 3) 自环守卫：专家误把自身作为移交目标时自动收敛收口，不发生无限自循环
    self_loop_models = {
        "security": ScriptedToolChatModel.from_messages(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "self-1",
                            "name": "handoff_to_expert",
                            "args": {
                                "target_expert": "security",
                                "score": 80,
                                "risk_level": "medium",
                                "findings": ["自环边界测试"],
                                "recommendations": ["自动收口"],
                                "reason": "误填自身目标",
                            },
                        }
                    ],
                )
            ]
        ),
        "architecture": ScriptedToolChatModel.from_messages([]),
        "finops": ScriptedToolChatModel.from_messages([]),
    }
    self_verdict = run_handoffs_review(
        proposal=proposal,
        expert_models=self_loop_models,
        max_handoffs=4,
    )
    assert self_verdict.metrics.model_calls == 1
    assert any("security->finalize_handoff" in item for item in self_verdict.handoff_or_route_trace)


def test_send_parallel_routes_by_risk_tags_and_reduces_assessments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Router + Send：按风险标签动态筛选专家并行扇出并经 operator.add Reducer 聚合。"""
    from lab_12_multi_agent_patterns import (
        ExpertAssessment,
        default_order_migration_proposal,
        run_send_parallel_review,
    )

    _isolate_env(monkeypatch)
    full_proposal = default_order_migration_proposal()
    full_models = {
        "security": ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                ExpertAssessment(
                    expert="security",
                    score=79,
                    risk_level="medium",
                    findings=["跨区同步需字段级脱敏"],
                    recommendations=["启用加密与审计水印"],
                )
            ],
        ),
        "architecture": ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                ExpertAssessment(
                    expert="architecture",
                    score=84,
                    risk_level="medium",
                    findings=["分库热点需分散"],
                    recommendations=["使用订单号哈希 + Outbox 幂等"],
                )
            ],
        ),
        "finops": ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                ExpertAssessment(
                    expert="finops",
                    score=88,
                    risk_level="low",
                    findings=["预算增幅 18% 在红线内"],
                    recommendations=["缩短双写窗口至 14 天"],
                )
            ],
        ),
    }

    full_verdict = run_send_parallel_review(proposal=full_proposal, expert_models=full_models)
    assert full_verdict.topology == "send"
    assert full_verdict.decision == "approve_with_conditions"
    assert full_verdict.overall_score == 84
    assert full_verdict.metrics.parallel_branches == 3
    assert {item.expert for item in full_verdict.assessments} == {
        "security",
        "architecture",
        "finops",
    }

    # 裁剪风险标签：仅涉及安全与架构，动态扇出 2 分支且跳过 finops（不注入模型也不触发工厂）
    narrow_proposal = full_proposal.model_copy(update={"risk_tags": ["pii", "sharding"]})
    narrow_models = {
        "security": ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                ExpertAssessment(
                    expert="security",
                    score=88,
                    risk_level="low",
                    findings=["脱敏方案清晰"],
                    recommendations=["定期密钥轮换"],
                )
            ],
        ),
        "architecture": ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                ExpertAssessment(
                    expert="architecture",
                    score=90,
                    risk_level="low",
                    findings=["分库策略合理"],
                    recommendations=["补齐压测基线"],
                )
            ],
        ),
    }
    narrow_verdict = run_send_parallel_review(proposal=narrow_proposal, expert_models=narrow_models)
    assert narrow_verdict.metrics.parallel_branches == 2
    assert {item.expert for item in narrow_verdict.assessments} == {"security", "architecture"}
    assert narrow_verdict.decision == "approve"


def test_subgraph_isolation_keeps_private_scratchpad_out_of_parent_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Subgraphs 状态隔离：子图产生私有草稿与审计轨迹，但父图终态零泄漏任何私有键。"""
    from lab_12_multi_agent_patterns import (
        SUBGRAPH_PRIVATE_KEYS,
        ExpertAssessment,
        ReviewVerdict,
        build_security_audit_subgraph,
        build_subgraph_isolated_graph,
        default_order_migration_proposal,
    )

    _isolate_env(monkeypatch)
    proposal = default_order_migration_proposal()

    # 1) 直接验证子图内部确实产生了非空私有状态
    sec_sub_model = ScriptedToolChatModel.from_messages(
        [],
        structured_responses=[
            ExpertAssessment(
                expert="security",
                score=77,
                risk_level="medium",
                findings=["存在 PII 同步明文风险"],
                recommendations=["落库前完成字段脱敏"],
            )
        ],
    )
    subgraph = build_security_audit_subgraph(model=sec_sub_model)
    sub_out = subgraph.invoke(
        {
            "proposal": proposal.model_dump(),
            "internal_scratchpad": [],
            "raw_audit_trace": [],
        }
    )
    assert len(sub_out["internal_scratchpad"]) >= 2
    assert len(sub_out["raw_audit_trace"]) >= 2
    assert sub_out["public_assessment"]["expert"] == "security"

    # 2) 通过父图适配器调用，显式断言父图终态完全不包含私有键
    parent_models = {
        "security": ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                ExpertAssessment(
                    expert="security",
                    score=77,
                    risk_level="medium",
                    findings=["PII 跨区同步需加密"],
                    recommendations=["引入字段级加密与审计留存"],
                )
            ],
        ),
        "architecture": ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                ExpertAssessment(
                    expert="architecture",
                    score=83,
                    risk_level="medium",
                    findings=["头部商户存在分片倾斜"],
                    recommendations=["订单号哈希 + Outbox 幂等"],
                )
            ],
        ),
        "finops": ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                ExpertAssessment(
                    expert="finops",
                    score=87,
                    risk_level="low",
                    findings=["增量预算处于季度红线内"],
                    recommendations=["缩短双写周期至 14 天"],
                )
            ],
        ),
    }

    parent_graph = build_subgraph_isolated_graph(expert_models=parent_models)
    parent_state = parent_graph.invoke(
        {
            "proposal": proposal.model_dump(),
            "assessments": [],
            "route_trace": [],
        }
    )

    for private_key in SUBGRAPH_PRIVATE_KEYS:
        assert private_key not in parent_state

    verdict = ReviewVerdict.model_validate(parent_state["verdict"])
    assert verdict.topology == "subgraphs"
    assert verdict.metrics.private_state_isolated is True
    assert verdict.metrics.private_keys_leaked == []
    assert {item.expert for item in verdict.assessments} == {"security", "architecture", "finops"}


def test_run_topology_comparison_runs_all_four_topologies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run_topology_comparison 在同一 ProposalBrief 下返回 4 种拓扑的统一横向对比报告。"""
    from lab_12_multi_agent_patterns import (
        ExpertAssessment,
        ExpertRole,
        RiskLevel,
        default_order_migration_proposal,
        run_topology_comparison,
    )

    _isolate_env(monkeypatch)
    proposal = default_order_migration_proposal()

    def _make_expert(role: ExpertRole, score: int, risk: RiskLevel) -> ExpertAssessment:
        return ExpertAssessment(
            expert=role,
            score=score,
            risk_level=risk,
            findings=[f"{role} 核心风险发现"],
            recommendations=[f"{role} 整改建议"],
        )

    supervisor_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "s1", "name": "review_security_compliance", "args": {"focus": "PII"}},
                    {"id": "s2", "name": "review_architecture_resilience", "args": {"focus": "HA"}},
                    {"id": "s3", "name": "review_finops_capacity", "args": {"focus": "Cost"}},
                ],
            ),
            AIMessage(content="附条件通过，补齐脱敏与幂等。"),
        ]
    )
    handoff_models = {
        "security": ScriptedToolChatModel.from_messages(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "h1",
                            "name": "handoff_to_expert",
                            "args": {
                                "target_expert": "architecture",
                                "score": 78,
                                "risk_level": "medium",
                                "findings": ["PII 脱敏风险"],
                                "recommendations": ["开启加密"],
                                "reason": "转架构",
                            },
                        }
                    ],
                )
            ]
        ),
        "architecture": ScriptedToolChatModel.from_messages(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "h2",
                            "name": "handoff_to_expert",
                            "args": {
                                "target_expert": "finops",
                                "score": 82,
                                "risk_level": "medium",
                                "findings": ["分库热点"],
                                "recommendations": ["订单号哈希"],
                                "reason": "转 FinOps",
                            },
                        }
                    ],
                )
            ]
        ),
        "finops": ScriptedToolChatModel.from_messages(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "h3",
                            "name": "complete_handoff_review",
                            "args": {
                                "score": 86,
                                "risk_level": "low",
                                "findings": ["预算可控"],
                                "recommendations": ["缩短双写期"],
                            },
                        }
                    ],
                )
            ]
        ),
    }

    # subagents / send / subgraphs 各自消费 1 轮三专家结构化输出，合并提供 3 次回复
    shared_experts = {
        "security": ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[_make_expert("security", 78, "medium")] * 3,
        ),
        "architecture": ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[_make_expert("architecture", 82, "medium")] * 3,
        ),
        "finops": ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[_make_expert("finops", 86, "low")] * 3,
        ),
    }

    report = run_topology_comparison(
        proposal=proposal,
        topology="all",
        supervisor_model=supervisor_model,
        expert_models=shared_experts,
        handoff_models=handoff_models,
    )

    assert [v.topology for v in report.verdicts] == ["subagents", "handoffs", "send", "subgraphs"]
    assert all(v.decision == "approve_with_conditions" for v in report.verdicts)
    assert report.verdicts[2].metrics.parallel_branches == 3
    assert report.verdicts[3].metrics.private_state_isolated is True


def test_cli_renders_comparison_table_offline(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """验证 lab-12-multi-agent CLI 入口解析参数并输出横向对比表与动态汇总。"""
    from lab_12_multi_agent_patterns import (
        ExpertAssessment,
        ReviewVerdict,
        TopologyComparisonReport,
        TopologyMetrics,
        cli,
        default_order_migration_proposal,
    )

    _isolate_env(monkeypatch)
    proposal = default_order_migration_proposal()
    fake_report = TopologyComparisonReport(
        proposal=proposal,
        verdicts=[
            ReviewVerdict(
                topology="send",
                decision="approve_with_conditions",
                overall_score=84,
                assessments=[
                    ExpertAssessment(
                        expert="security",
                        score=84,
                        risk_level="medium",
                        findings=["脱敏需补齐"],
                        recommendations=["开启字段加密"],
                    )
                ],
                handoff_or_route_trace=["router -> fanout(3): security, architecture, finops"],
                metrics=TopologyMetrics(
                    control_flow="Router 筛选 + Send 并行扇出 + Reducer 聚合",
                    model_calls=3,
                    parallel_branches=3,
                    private_state_isolated=True,
                    private_keys_leaked=[],
                ),
                summary="动态并行聚合完成。",
            )
        ],
    )
    monkeypatch.setattr(cli, "run_topology_comparison", lambda **_kwargs: fake_report)

    cli.main(["--topology", "send", "--tier", "fast"])
    output = re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out)
    assert "RFC-2026-ORDER-012" in output
    assert "Router + Send" in output
    assert "3x" in output
    assert "0 泄漏" in output


@pytest.mark.live
def test_live_four_topologies_comparison() -> None:
    """阿里云百炼真网四拓扑端到端冒烟测试：按 ADR-0001 中立解析密钥，缺失则自动跳过。"""
    from lab_12_multi_agent_patterns import run_topology_comparison
    from langchain_learning.config import get_settings

    settings = get_settings()
    if settings.resolve_llm_api_key() is None:
        pytest.skip("未配置对话模型鉴权密钥（LLM_API_KEY / DASHSCOPE_API_KEY），跳过真网冒烟测试。")

    report = run_topology_comparison(topology="all", tier="fast", settings=settings)
    assert [v.topology for v in report.verdicts] == ["subagents", "handoffs", "send", "subgraphs"]
    for verdict in report.verdicts:
        assert len(verdict.assessments) >= 2
        assert 0 <= verdict.overall_score <= 100
    assert report.verdicts[2].metrics.parallel_branches == 3
    assert report.verdicts[3].metrics.private_state_isolated is True
    assert report.verdicts[3].metrics.private_keys_leaked == []
