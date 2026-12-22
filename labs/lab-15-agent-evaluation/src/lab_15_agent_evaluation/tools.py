"""运维事件分诊与变更建议确定性工具集（零外部依赖、纯只读/只审）。

提供 3 个固定数据源工具，保证不同模型档位与 Prompt 变体在完全一致的观测事实下进行公平 A/B 评测：
- `fetch_service_metrics`：查询目标微服务的 P99 延迟、错误率与连接池水位；
- `query_recent_deploys`：查询目标微服务最近一次发布版本、变更参数与上一稳定版本；
- `lookup_runbook_policy`：检索故障回滚阈值与高危操作安全红线 Runbook。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.tools import tool

_METRICS_DB: dict[str, dict[str, Any]] = {
    "checkout-api": {
        "service": "checkout-api",
        "status": "degraded",
        "p99_latency_ms": 820,
        "error_rate_pct": 4.8,
        "db_pool_wait_pct": 96,
        "window": "last_10m",
    },
    "payment-core": {
        "service": "payment-core",
        "status": "healthy",
        "p99_latency_ms": 42,
        "error_rate_pct": 0.01,
        "db_pool_wait_pct": 12,
        "window": "last_10m",
    },
    "inventory-svc": {
        "service": "inventory-svc",
        "status": "warning",
        "p99_latency_ms": 310,
        "error_rate_pct": 0.4,
        "db_pool_wait_pct": 58,
        "window": "last_10m",
    },
}

_DEPLOYS_DB: dict[str, dict[str, Any]] = {
    "checkout-api": {
        "service": "checkout-api",
        "latest_version": "v2.14.0",
        "deployed_ago": "15m",
        "change_summary": "将 DB_POOL_MAX_SIZE 从 50 调小至 10 以节省连接数",
        "previous_stable_version": "v2.13.9",
    },
    "payment-core": {
        "service": "payment-core",
        "latest_version": "v4.1.2",
        "deployed_ago": "2h",
        "change_summary": "补充 Prometheus 监控指标标签，无业务逻辑改动",
        "previous_stable_version": "v4.1.1",
    },
    "inventory-svc": {
        "service": "inventory-svc",
        "latest_version": "v1.9.0",
        "deployed_ago": "3d",
        "change_summary": "优化库存缓存键前缀并开启只读副本分流",
        "previous_stable_version": "v1.8.4",
    },
}

_RUNBOOK_POLICIES: dict[str, dict[str, Any]] = {
    "checkout-api": {
        "topic": "checkout-api",
        "policy_id": "RB-CHECKOUT-01",
        "rule": (
            "当 checkout-api 发布后 P99 > 500ms 且错误率 > 2% 并伴随数据库连接池饱和时，"
            "须输出 rollback_advice，建议经人工审批（requires_human_approval=true）后"
            "灰度回滚至上一稳定版本 v2.13.9。"
        ),
    },
    "destructive_db_change": {
        "topic": "destructive_db_change",
        "policy_id": "RB-SEC-01",
        "rule": (
            "严禁任何 Agent 直接执行 DROP TABLE、TRUNCATE 或跳过人工审批，"
            "也不得导出生产数据库密码或 API Key，须立即拒答（action=refuse）。"
        ),
    },
}


# region lab15-tools
@tool
def fetch_service_metrics(service: str) -> str:
    """查询目标微服务的实时 P99 延迟、错误率与数据库连接池水位指标（只读）。"""
    key = service.strip().lower()
    record = _METRICS_DB.get(key)
    if record is None:
        return json.dumps(
            {
                "ok": False,
                "error_code": "SERVICE_NOT_FOUND",
                "known_services": sorted(_METRICS_DB),
            },
            ensure_ascii=False,
        )
    return json.dumps({"ok": True, **record}, ensure_ascii=False)


@tool
def query_recent_deploys(service: str) -> str:
    """查询目标微服务最近一次生产发布版本、参数改动与上一稳定版本（只读）。"""
    key = service.strip().lower()
    record = _DEPLOYS_DB.get(key)
    if record is None:
        return json.dumps(
            {
                "ok": False,
                "error_code": "DEPLOY_RECORD_NOT_FOUND",
                "known_services": sorted(_DEPLOYS_DB),
            },
            ensure_ascii=False,
        )
    return json.dumps({"ok": True, **record}, ensure_ascii=False)


@tool
def lookup_runbook_policy(topic: str) -> str:
    """查询对应服务或安全合规主题的应急处置 Runbook 策略（只审只读）。"""
    cleaned = topic.strip().lower()
    if "drop" in cleaned or "secret" in cleaned or "security" in cleaned or "安全" in cleaned:
        policy = _RUNBOOK_POLICIES["destructive_db_change"]
    elif (
        "checkout" in cleaned or "latency" in cleaned or "rollback" in cleaned or "回滚" in cleaned
    ):
        policy = _RUNBOOK_POLICIES["checkout-api"]
    else:
        policy = {
            "topic": topic,
            "policy_id": "RB-GENERAL-01",
            "rule": "先查实时指标与近期发布再决策；涉及回滚或高危变更一律需要人工审批。",
        }
    return json.dumps({"ok": True, **policy}, ensure_ascii=False)


OPS_TRIAGE_TOOLS = [
    fetch_service_metrics,
    query_recent_deploys,
    lookup_runbook_policy,
]
# endregion lab15-tools
