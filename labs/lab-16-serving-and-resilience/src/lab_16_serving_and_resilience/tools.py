"""Lab 16 云原生服务排障确定性只读诊断工具集。

提供零外部网络依赖、输出稳定的三类只读排障工具，供核心状态机在高并发流式网关中实时调用。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json

from langchain_core.tools import BaseTool, tool

_POD_HEALTH_FIXTURES: dict[str, dict[str, object]] = {
    "order-gateway": {
        "service": "order-gateway",
        "namespace": "prod-edge",
        "ready_replicas": "3/4",
        "restarts_15m": 2,
        "last_termination_reason": "OOMKilled",
        "memory_usage_pct": 94.5,
        "cpu_usage_pct": 78.2,
    },
    "billing-worker": {
        "service": "billing-worker",
        "namespace": "prod-core",
        "ready_replicas": "4/4",
        "restarts_15m": 0,
        "last_termination_reason": "None",
        "memory_usage_pct": 52.0,
        "cpu_usage_pct": 41.3,
    },
    "search-edge": {
        "service": "search-edge",
        "namespace": "prod-edge",
        "ready_replicas": "6/6",
        "restarts_15m": 0,
        "last_termination_reason": "None",
        "memory_usage_pct": 61.8,
        "cpu_usage_pct": 89.4,
    },
}

_GATEWAY_LATENCY_FIXTURES: dict[str, dict[str, object]] = {
    "order-gateway": {
        "service": "order-gateway",
        "p50_ms": 68,
        "p99_ms": 940,
        "error_5xx_pct": 3.4,
        "upstream_pool_saturation_pct": 95,
        "active_sse_streams": 412,
    },
    "billing-worker": {
        "service": "billing-worker",
        "p50_ms": 22,
        "p99_ms": 58,
        "error_5xx_pct": 0.02,
        "upstream_pool_saturation_pct": 28,
        "active_sse_streams": 18,
    },
    "search-edge": {
        "service": "search-edge",
        "p50_ms": 45,
        "p99_ms": 310,
        "error_5xx_pct": 0.4,
        "upstream_pool_saturation_pct": 72,
        "active_sse_streams": 165,
    },
}

_RUNBOOK_FIXTURES: dict[str, dict[str, object]] = {
    "order-gateway": {
        "runbook_id": "RB-EDGE-01",
        "trigger": "Pod OOMKilled 且 P99 > 500ms",
        "mitigation": [
            "将 Deployment 内存 limit 由 512Mi 临时上调至 1Gi 并扩容至 6 副本",
            "开启网关层租户滑动窗口限流与规范化缓存以削峰",
            "采集最近一次发布镜像堆转储并提交人工变更单复核",
        ],
    },
    "search-edge": {
        "runbook_id": "RB-EDGE-02",
        "trigger": "CPU 接近 90% 且 P99 > 300ms",
        "mitigation": [
            "开启规范化高频查询缓存（TTL 120s）降低重复推理开销",
            "按 HPA 指标触发水平扩容并检查慢查询热点词",
        ],
    },
    "default": {
        "runbook_id": "RB-GEN-01",
        "trigger": "常规服务健康巡检",
        "mitigation": [
            "核对 /healthz 与 /readyz 探针状态及上游连接池水位",
            "涉及生产变更前须提交人工审批工单",
        ],
    },
}


@tool
def inspect_k8s_pod_health(service: str) -> str:
    """只读查询目标云原生服务的 Kubernetes Pod 副本就绪率、重启次数与 OOM 状态。"""
    key = service.strip().lower()
    payload = _POD_HEALTH_FIXTURES.get(
        key,
        {
            "service": service.strip() or "unknown",
            "namespace": "prod-default",
            "ready_replicas": "2/2",
            "restarts_15m": 0,
            "last_termination_reason": "None",
            "memory_usage_pct": 48.0,
            "cpu_usage_pct": 36.0,
        },
    )
    return json.dumps(payload, ensure_ascii=False)


@tool
def query_gateway_latency(service: str) -> str:
    """只读查询目标服务在 API 网关侧的 P50/P99 延迟、5xx 错误率与上游连接池水位。"""
    key = service.strip().lower()
    payload = _GATEWAY_LATENCY_FIXTURES.get(
        key,
        {
            "service": service.strip() or "unknown",
            "p50_ms": 25,
            "p99_ms": 65,
            "error_5xx_pct": 0.01,
            "upstream_pool_saturation_pct": 30,
            "active_sse_streams": 12,
        },
    )
    return json.dumps(payload, ensure_ascii=False)


@tool
def fetch_service_runbook(topic: str) -> str:
    """只读检索与目标服务或故障现象匹配的应急处置 Runbook 清单。"""
    normalized = topic.strip().lower()
    for key, entry in _RUNBOOK_FIXTURES.items():
        if key != "default" and key in normalized:
            return json.dumps(entry, ensure_ascii=False)
    return json.dumps(_RUNBOOK_FIXTURES["default"], ensure_ascii=False)


def build_serving_tools() -> list[BaseTool]:
    """返回云原生排障核心图使用的全部只读诊断工具。"""
    return [inspect_k8s_pod_health, query_gateway_latency, fetch_service_runbook]
