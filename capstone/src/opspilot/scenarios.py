"""OpsPilot 内置故障演练剧本元数据与离线确定性模型集（单一信源）。

统一供以下入口复用，杜绝 CLI、FastAPI 网关与 `langgraph dev` 各自复制测试剧本：
- `opspilot-cli`（`--mode plan` / `--mode run`）；
- `opspilot-serve`（`GET /api/v1/scenarios` 与 `--offline` 无外网交互演示）；
- `make_langgraph_dev_graph`（离线 CI 实例化校验）。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
from typing import Any, Literal

from langchain_core.messages import AIMessage

from langchain_learning import ScriptedToolChatModel
from opspilot.schemas import IncidentAlert, ServiceId, TelemetryFinding, TriageBrief
from opspilot.subgraphs import RunbookGradeDecision, RunbookQueryRewrite

ScenarioName = Literal["standard-rollback", "replan-and-edit", "memory-and-escalate"]

BUILTIN_SCENARIOS: dict[ScenarioName, IncidentAlert] = {
    "standard-rollback": IncidentAlert(
        incident_id="INC-2026-0101",
        service="payment-gateway",
        alert_summary="payment-gateway 发布 v2.18.4 后 P99 飙升至 1920ms，报 ERR_PG_POOL_EXHAUSTED",
        severity="P0",
    ),
    "replan-and-edit": IncidentAlert(
        incident_id="INC-2026-0102",
        service="order-dispatch",
        alert_summary="order-dispatch 大促消费积压，报 ERR_QUEUE_LAG_HIGH，灰度组延迟达 980ms",
        severity="P1",
    ),
    "memory-and-escalate": IncidentAlert(
        incident_id="INC-2026-0103",
        service="inventory-service",
        alert_summary="inventory-service 出现未知跨机房时钟漂移与第三方证书错配告警",
        severity="P1",
    ),
}

SCENARIO_METADATA: tuple[dict[str, str], ...] = (
    {
        "scenario": "standard-rollback",
        "title": "剧本 1 · 支付网关回滚闭环",
        "highlight": "历史复盘回忆 -> 审批放行 -> 双重幂等回滚 v2.18.3 -> 健康翻转与记忆沉淀",
    },
    {
        "scenario": "replan-and-edit",
        "title": "剧本 2 · 驳回重规划与参数微调",
        "highlight": "首版激进扩容驳回 -> 重规划 v2 -> 白名单编辑 8 副本/20% 灰度放行",
    },
    {
        "scenario": "memory-and-escalate",
        "title": "剧本 3 · 证据不足只读升级",
        "highlight": "Runbook 自反思仍 grounded=False -> 跳过审批变更直转 escalated 禁写记忆",
    },
)


def list_scenario_catalog() -> list[dict[str, Any]]:
    """返回供 Web 控制台与 API 展示的 3 条内置演练剧本完整清单。"""
    items: list[dict[str, Any]] = []
    for meta in SCENARIO_METADATA:
        name: ScenarioName = meta["scenario"]  # type: ignore[assignment]
        alert = BUILTIN_SCENARIOS[name]
        items.append(
            {
                "scenario": name,
                "title": meta["title"],
                "highlight": meta["highlight"],
                "incident_id": alert.incident_id,
                "service": alert.service,
                "severity": alert.severity,
                "alert_summary": alert.alert_summary,
            }
        )
    return items


def resolve_scenario_for_service(service: ServiceId) -> ScenarioName:
    """将目标微服务 ID 映射至默认离线演练剧本。"""
    if service == "payment-gateway":
        return "standard-rollback"
    if service == "order-dispatch":
        return "replan-and-edit"
    return "memory-and-escalate"


def build_offline_scenario_models(
    scenario: ScenarioName,
    alert: IncidentAlert,
    *,
    planner_rounds: int = 1,
) -> tuple[
    ScriptedToolChatModel,
    ScriptedToolChatModel,
    ScriptedToolChatModel,
    ScriptedToolChatModel,
]:
    """为离线测试替身模式构造覆盖 3 条剧本及多轮重规划的确定性对话模型集。"""
    if scenario == "standard-rollback":
        triage_model = ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                TriageBrief(
                    incident_id=alert.incident_id,
                    service=alert.service,
                    severity=alert.severity,
                    suspected_domain="database-connection-pool",
                    recalled_postmortems=[],
                    investigation_focus=["核查近期发布版本与错误日志", "匹配连接池耗尽回滚手册"],
                )
            ],
        )
        telemetry_model = ScriptedToolChatModel.from_messages(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "telemetry_get_service_health",
                            "args": {"service": "payment-gateway"},
                            "id": "offline_h1",
                            "type": "tool_call",
                        },
                        {
                            "name": "telemetry_query_error_logs",
                            "args": {"service": "payment-gateway", "limit": 3},
                            "id": "offline_l1",
                            "type": "tool_call",
                        },
                    ],
                ),
                AIMessage(content="遥测核实 payment-gateway v2.18.4 状态 critical，P99=1920ms。"),
            ],
            structured_responses=[
                TelemetryFinding(
                    service="payment-gateway",
                    health_status="critical",
                    p99_latency_ms=1920,
                    error_rate_pct=14.8,
                    active_version="v2.18.4",
                    recent_deployment="v2.18.4",
                    key_errors=["ERR_PG_POOL_EXHAUSTED"],
                    summary="上线 v2.18.4 后连接池耗尽，P99 延迟 1920ms，错误率 14.8%。",
                )
            ],
            stream_chunk_size=16,
        )
        runbook_model = ScriptedToolChatModel.from_messages(
            [
                AIMessage(
                    content=RunbookGradeDecision(
                        relevant=True,
                        confidence=0.95,
                        gap_note="",
                        recommended_action="rollback_release",
                        key_steps=["优先执行 rollback_release 回滚至稳定版本 v2.18.3"],
                        summary="命中支付网关连接池耗尽应急手册，建议回滚至 v2.18.3。",
                    ).model_dump_json()
                )
            ]
        )
        draft = {
            "action": "rollback_release",
            "params": {"target_version": "v2.18.3"},
            "risk_level": "high",
            "requires_execution": True,
            "rationale": "结合遥测 v2.18.4 连接池耗尽与 Runbook，首选回滚稳定版 v2.18.3。",
            "rollback_steps": ["若回滚后指标未收敛，保留现场并升级支付核心主值班人"],
        }
        draft_json = json.dumps(draft, ensure_ascii=False)
        planner_model = ScriptedToolChatModel.from_messages(
            [AIMessage(content=draft_json) for _ in range(planner_rounds)]
        )
        return triage_model, telemetry_model, runbook_model, planner_model

    if scenario == "replan-and-edit":
        triage_model = ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                TriageBrief(
                    incident_id=alert.incident_id,
                    service=alert.service,
                    severity=alert.severity,
                    suspected_domain="queue-consumer-lag",
                    recalled_postmortems=[],
                    investigation_focus=["核查消费积压日志与灰度占比", "检索渐进扩缩容 Runbook"],
                )
            ],
        )
        telemetry_model = ScriptedToolChatModel.from_messages(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "telemetry_get_service_health",
                            "args": {"service": "order-dispatch"},
                            "id": "offline_h2",
                            "type": "tool_call",
                        }
                    ],
                ),
                AIMessage(content="order-dispatch 状态 degraded，灰度 40%，P99=980ms。"),
            ],
            structured_responses=[
                TelemetryFinding(
                    service="order-dispatch",
                    health_status="degraded",
                    p99_latency_ms=980,
                    error_rate_pct=4.6,
                    active_version="v4.5.2",
                    recent_deployment="v4.5.2",
                    key_errors=["ERR_QUEUE_LAG_HIGH"],
                    summary="大促流量叠加 40% 灰度导致消费积压，状态 degraded。",
                )
            ],
            stream_chunk_size=16,
        )
        runbook_model = ScriptedToolChatModel.from_messages(
            [
                AIMessage(
                    content=RunbookGradeDecision(
                        relevant=True,
                        confidence=0.91,
                        gap_note="",
                        recommended_action="scale_replicas",
                        key_steps=["平滑扩容至 6–12 副本并将灰度收敛至 20%–30%"],
                        summary="命中订单调度大促积压手册，建议执行 scale_replicas。",
                    ).model_dump_json()
                )
            ]
        )
        drafts = [
            {
                "action": "scale_replicas",
                "params": {"replicas": 16, "canary_percent": 50},
                "risk_level": "high",
                "requires_execution": True,
                "rationale": "首次草案拟快速扩至 16 副本、50% 灰度消化大促积压。",
                "rollback_steps": ["若下游库存连接告急，立即执行 drain_canary 摘除灰度"],
            },
            {
                "action": "scale_replicas",
                "params": {"replicas": 10, "canary_percent": 30},
                "risk_level": "medium",
                "requires_execution": True,
                "rationale": "根据驳回意见收敛至 10 副本与 30% 灰度，等待审批放行或微调。",
                "rollback_steps": ["若下游库存连接告急，立即执行 drain_canary 摘除灰度"],
            },
            {
                "action": "scale_replicas",
                "params": {"replicas": 8, "canary_percent": 20},
                "risk_level": "low",
                "requires_execution": True,
                "rationale": "再次收敛至保守 8 副本与 20% 灰度。",
                "rollback_steps": ["异常时立即 drain_canary"],
            },
        ]
        planner_model = ScriptedToolChatModel.from_messages(
            [
                AIMessage(content=json.dumps(drafts[min(i, len(drafts) - 1)], ensure_ascii=False))
                for i in range(max(planner_rounds, 2))
            ]
        )
        return triage_model, telemetry_model, runbook_model, planner_model

    # memory-and-escalate（低置信只读升级演示）
    triage_model = ScriptedToolChatModel.from_messages(
        [],
        structured_responses=[
            TriageBrief(
                incident_id=alert.incident_id,
                service=alert.service,
                severity=alert.severity,
                suspected_domain="unknown-clock-and-cert",
                recalled_postmortems=[],
                investigation_focus=["核查库存服务健康", "确认是否存在对应 Runbook"],
            )
        ],
    )
    telemetry_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "telemetry_get_service_health",
                        "args": {"service": "inventory-service"},
                        "id": "offline_h3",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="inventory-service 呈 degraded，无新版本代码变更。"),
        ],
        structured_responses=[
            TelemetryFinding(
                service="inventory-service",
                health_status="degraded",
                p99_latency_ms=640,
                error_rate_pct=2.1,
                active_version="v1.9.1",
                recent_deployment="v1.9.1",
                key_errors=["ERR_UNKNOWN_CLOCK_DRIFT"],
                summary="出现未收录的时钟漂移与证书异常，无代码变更。",
            )
        ],
        stream_chunk_size=16,
    )
    runbook_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content=RunbookGradeDecision(
                    relevant=False,
                    confidence=0.22,
                    gap_note="Runbook 未收录跨机房时钟漂移处理方案",
                    recommended_action=None,
                    key_steps=[],
                    summary="未命中权威自动处置手册。",
                ).model_dump_json()
            ),
            AIMessage(
                content=RunbookQueryRewrite(
                    rewritten_query="inventory-service 未知异常升级准则",
                    reason="二次核验升级规范",
                ).model_dump_json()
            ),
            AIMessage(
                content=RunbookGradeDecision(
                    relevant=False,
                    confidence=0.25,
                    gap_note="按规范严禁猜测性变更",
                    recommended_action=None,
                    key_steps=[],
                    summary="证据不足，转交人工只读升级。",
                ).model_dump_json()
            ),
        ]
    )
    planner_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content=json.dumps(
                    {
                        "action": None,
                        "params": {},
                        "risk_level": "medium",
                        "requires_execution": False,
                        "rationale": "证据不足且属未知外部异常，转交人工只读升级排查。",
                        "rollback_steps": [],
                    },
                    ensure_ascii=False,
                )
            )
        ]
    )
    return triage_model, telemetry_model, runbook_model, planner_model
