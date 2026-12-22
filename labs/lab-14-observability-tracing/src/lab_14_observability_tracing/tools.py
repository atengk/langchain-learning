"""发布前变更巡检确定性工具集（含可控慢节点与受控瞬态故障重试）。

三个工具均经 `@tool` 暴露为标准 LangChain 工具节点，天然产出独立 OpenInference / Langfuse Span：
- `check_release_manifest`：毫秒级配置与制品校验基线；
- `profile_db_migration_lock`：支持 `slow_delay_ms` 可控延迟的慢诊断工具，用于实证火焰图慢节点归因；
- `probe_canary_health`：确定性触发 `canary_fail_times` 次瞬态超时后自动重试恢复，
  用于在 Trace 树中清晰区分瞬态故障 Span 与重试成功 Span。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

from langchain_core.tools import BaseTool, tool

MANIFEST_TOOL_NAME = "check_release_manifest"
SLOW_MIGRATION_TOOL_NAME = "profile_db_migration_lock"
CANARY_TOOL_NAME = "probe_canary_health"
KNOWN_AUDIT_TOOL_NAMES = frozenset(
    {
        MANIFEST_TOOL_NAME,
        SLOW_MIGRATION_TOOL_NAME,
        CANARY_TOOL_NAME,
    }
)


class TransientCanaryError(RuntimeError):
    """金丝雀健康探针可重试瞬态故障异常（供 LangGraph RetryPolicy 精准匹配）。"""


@dataclass
class CanaryProbeTracker:
    """记录单次发布巡检中金丝雀探针的真实尝试与重试次数。"""

    canary_attempts: int = 0
    canary_retries: int = 0


# region lab14-tools
def create_release_audit_tools(
    *,
    slow_delay_ms: float = 250.0,
    canary_fail_times: int = 1,
) -> tuple[BaseTool, BaseTool, BaseTool, CanaryProbeTracker]:
    """构造绑定可控慢延迟与瞬态故障次数的三件套巡检工具。

    Args:
        slow_delay_ms: `profile_db_migration_lock` 注入的可控延迟（毫秒，CLI 默认 250ms）。
        canary_fail_times: `probe_canary_health` 首次成功前触发瞬态故障的次数（默认 1 次）。

    Returns:
        `(check_release_manifest, profile_db_migration_lock, probe_canary_health, tracker)` 四元组。
    """
    if slow_delay_ms < 0:
        raise ValueError("slow_delay_ms 不能为负数。")
    if canary_fail_times < 0:
        raise ValueError("canary_fail_times 不能为负数。")

    tracker = CanaryProbeTracker()

    @tool
    def check_release_manifest(service: str, version: str) -> str:
        """校验目标服务发布清单、制品摘要与配置变更差异（快速只读工具）。"""
        t0 = time.perf_counter()
        payload: dict[str, Any] = {
            "service": service,
            "version": version,
            "checksum_ok": True,
            "image_digest": f"sha256:9f4c2a1b-{version.replace('.', '')}",
            "config_diff_keys": ["DB_POOL_MAX_SIZE", "SQL_STATEMENT_TIMEOUT_MS"],
            "has_db_migration": True,
            "measured_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        return json.dumps(payload, ensure_ascii=False)

    @tool
    def profile_db_migration_lock(service: str, version: str) -> str:
        """评估数据库 DDL 迁移对核心业务表的元数据锁耗时与影响面（可控慢诊断工具）。"""
        t0 = time.perf_counter()
        if slow_delay_ms > 0:
            time.sleep(slow_delay_ms / 1000.0)
        measured_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        payload: dict[str, Any] = {
            "service": service,
            "version": version,
            "target_table": "orders_shard_01",
            "lock_mode": "SHARE_UPDATE_EXCLUSIVE",
            "estimated_rows": 1_850_000,
            "risk_level": "medium",
            "recommendation": "建议开启 lock_timeout=2s 并安排在低峰维护窗口执行",
            "measured_ms": measured_ms,
        }
        return json.dumps(payload, ensure_ascii=False)

    @tool
    def probe_canary_health(service: str, version: str) -> str:
        """探测金丝雀实例错误率与 P99 延迟（前 canary_fail_times 次触发受控瞬态超时）。"""
        tracker.canary_attempts += 1
        if tracker.canary_attempts <= canary_fail_times:
            tracker.canary_retries += 1
            raise TransientCanaryError(
                f"金丝雀指标采集器短暂超时（service={service}, version={version}, "
                f"attempt={tracker.canary_attempts}/{canary_fail_times + 1}）"
            )
        payload: dict[str, Any] = {
            "service": service,
            "version": version,
            "healthy": True,
            "attempt": tracker.canary_attempts,
            "retries": tracker.canary_retries,
            "error_rate_pct": 0.02,
            "p99_latency_ms": 48.5,
        }
        return json.dumps(payload, ensure_ascii=False)

    return check_release_manifest, profile_db_migration_lock, probe_canary_health, tracker


# endregion lab14-tools
