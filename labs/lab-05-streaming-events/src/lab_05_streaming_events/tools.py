"""Lab 05 支持 LangGraph 1.3 ToolRuntime.emit_output_delta 增量输出的仿真排障工具集。

所有工具均为零外网确定性内存实现，通过工厂闭包隔离故障开关（无可变全局状态），
供 `stream_mode="tools"` 完整观测 `tool-started`、`tool-output-delta`、
`tool-finished` 与 `tool-error` 全生命周期。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json

from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime


# region diag-tools
def build_diag_tools(*, fail_metrics: bool = False) -> list[BaseTool]:
    """构造带独立故障开关的排障工具列表。

    Args:
        fail_metrics: 为 True 时 `fetch_pool_metrics` 在输出首个增量片段后抛出超时异常，
            用于确定性验证 `tools` 通道的 `tool-error` 事件与主图降级分析能力。

    Returns:
        可直接绑定给模型并挂载至 LangGraph `ToolNode` 的工具列表。
    """

    @tool
    def scan_service_logs(service: str, runtime: ToolRuntime) -> str:
        """扫描目标微服务最近 5 分钟的 WARN/ERROR 应用日志并逐批流式上报关键行。"""
        log_batches = [
            f"[09:41:02] WARN {service} db_pool_active=96/100 queue_depth=41",
            f"[09:41:05] ERROR {service} acquire_conn_timeout=3000ms (hits=184)",
            f"[09:41:08] WARN {service} p99_latency=4820ms status_503=6.4%",
        ]
        for idx, line in enumerate(log_batches, start=1):
            runtime.emit_output_delta({"batch": idx, "line": line})
        return json.dumps(
            {
                "service": service,
                "error_count": 184,
                "dominant_error": "acquire_conn_timeout=3000ms",
                "p99_latency_ms": 4820,
            },
            ensure_ascii=False,
        )

    @tool
    def inspect_slow_queries(service: str, runtime: ToolRuntime) -> str:
        """检索目标服务关联数据库的 Top 慢查询并流式上报执行计划摘要。"""
        slow_hits = [
            "SQL#1 SELECT * FROM orders WHERE status=? ORDER BY created_at DESC (2410ms, 全表扫描)",
            "SQL#2 UPDATE inventory SET reserved=reserved+? WHERE sku=? (1180ms, 行锁等待)",
        ]
        for idx, hit in enumerate(slow_hits, start=1):
            runtime.emit_output_delta({"rank": idx, "query": hit})
        return json.dumps(
            {
                "service": service,
                "top_slow_sql": "orders_by_status_full_scan",
                "missing_index": "idx_orders_status_created",
                "avg_ms": 2410,
            },
            ensure_ascii=False,
        )

    @tool
    def fetch_pool_metrics(service: str, runtime: ToolRuntime) -> str:
        """拉取连接池与主机水线监控指标；在故障演练模式下触发受控 504 异常。"""
        runtime.emit_output_delta(
            {"step": "connect", "detail": f"查询 {service} Prometheus 连接池水线"}
        )
        if fail_metrics:
            raise RuntimeError("Prometheus 指标端点响应超时（504 Gateway Timeout），已触发降级排障")
        runtime.emit_output_delta(
            {"step": "snapshot", "detail": "pool_active=98/100, wait_queue=64, cpu=42%"}
        )
        return json.dumps(
            {
                "service": service,
                "pool_active": 98,
                "pool_max": 100,
                "wait_queue": 64,
                "cpu_percent": 42,
            },
            ensure_ascii=False,
        )

    return [scan_service_logs, inspect_slow_queries, fetch_pool_metrics]


# endregion diag-tools
