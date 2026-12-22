"""OpsPilot 共享 WAL SQLite 运行态仓储（双传输 MCP 闭环数据底座）。

`telemetry-mcp`（Streamable HTTP 只读遥测）与 `changeops-mcp`（本地 `stdio` 受控变更）
共享同一份开启 WAL 模式的 SQLite 数据库，从而实现“遥测告警 → 幂等变更 → 健康翻转复验”
的真实跨进程状态闭环。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from opspilot.schemas import ALLOWED_CHANGE_ACTIONS, ALLOWED_SERVICES

DEFAULT_OPS_DB_PATH = (
    Path(__file__).resolve().parents[3] / ".local-data" / "opspilot" / "ops_state.sqlite"
)

_ACTION_ALLOWED_PARAM_KEYS: dict[str, frozenset[str]] = {
    "rollback_release": frozenset({"target_version"}),
    "scale_replicas": frozenset({"replicas", "canary_percent"}),
    "update_pool_config": frozenset({"pool_size", "rate_limit_rps"}),
    "drain_canary": frozenset({"canary_percent"}),
}

_SEED_SERVICES: tuple[tuple[Any, ...], ...] = (
    (
        "payment-gateway",
        "核心支付清结算网关",
        "Tier-0",
        "critical",
        "v2.18.4",
        "v2.18.3",
        6,
        0,
        80,
        1000,
        1920,
        14.8,
        "支付核心架构组",
    ),
    (
        "order-dispatch",
        "全渠道订单调度引擎",
        "Tier-1",
        "degraded",
        "v4.5.2",
        "v4.5.1",
        4,
        40,
        100,
        1500,
        980,
        4.6,
        "交易履约平台组",
    ),
    (
        "inventory-service",
        "热点库存缓存服务",
        "Tier-1",
        "degraded",
        "v1.9.1",
        "v1.9.0",
        4,
        0,
        60,
        1200,
        640,
        2.1,
        "供应链库存组",
    ),
)

_SEED_DEPLOYMENTS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "payment-gateway",
        "v2.18.4",
        "2026-12-22T09:42:00Z",
        "ci-release-bot",
        "重构异步支付回调连接复用路径（上线后 P99 与池耗尽报错激增）",
    ),
    (
        "payment-gateway",
        "v2.18.3",
        "2026-12-18T06:15:00Z",
        "ci-release-bot",
        "长期稳定基线版本（连续稳定运行 96h，P99 均值 185ms）",
    ),
    (
        "order-dispatch",
        "v4.5.2",
        "2026-12-22T09:10:00Z",
        "ci-release-bot",
        "大促分片调度策略灰度（40% 流量切换后消费积压上升）",
    ),
    (
        "order-dispatch",
        "v4.5.1",
        "2026-12-19T03:30:00Z",
        "ci-release-bot",
        "稳定生产基线版本",
    ),
    (
        "inventory-service",
        "v1.9.1",
        "2026-12-20T08:00:00Z",
        "ci-release-bot",
        "热点 SKU 预热脚本更新（无主干代码变更）",
    ),
)

_SEED_ERROR_LOGS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "payment-gateway",
        "2026-12-22T09:51:04Z",
        "ERROR",
        "ERR_PG_POOL_EXHAUSTED",
        "TimeoutError: connection pool exhausted (active=80/80, wait=1840ms, release=v2.18.4)",
    ),
    (
        "payment-gateway",
        "2026-12-22T09:51:12Z",
        "ERROR",
        "ERR_PG_POOL_EXHAUSTED",
        "Acquire connection timeout on pg-payment-primary after release v2.18.4",
    ),
    (
        "order-dispatch",
        "2026-12-22T09:48:20Z",
        "WARN",
        "ERR_QUEUE_LAG_HIGH",
        "partition consumer lag exceeded 18400 messages on topic order.dispatch.v4",
    ),
    (
        "order-dispatch",
        "2026-12-22T09:49:05Z",
        "ERROR",
        "ERR_QUEUE_LAG_HIGH",
        "canary group (40%) dispatch latency p99=980ms, worker saturation=96%",
    ),
    (
        "inventory-service",
        "2026-12-22T09:45:11Z",
        "WARN",
        "ERR_CACHE_STAMPEDE",
        "singleflight wait timeout for hot sku cluster, fallback db reads spiking",
    ),
)


# region shared-wal-store
def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextmanager
def _open_wal_connection(db_path: Path, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
    """以 WAL + busy_timeout 打开短生命周期连接，确保双 MCP 跨进程实时可见。"""
    resolved = db_path.resolve()
    if readonly:
        if not resolved.is_file():
            raise FileNotFoundError(f"共享运行态数据库不存在：{resolved}")
        uri = f"file:{resolved.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA query_only=ON;")
            yield conn
        finally:
            conn.close()
        return

    resolved.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(resolved, timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        yield conn
    finally:
        conn.close()


def init_shared_ops_db(
    db_path: Path | None = None,
    *,
    overwrite: bool = False,
) -> Path:
    """幂等初始化共享 WAL SQLite 运行态数据库（服务状态、发布流水、日志与幂等账本）。"""
    target = (db_path or DEFAULT_OPS_DB_PATH).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if overwrite:
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(f"{target}{suffix}")
            if candidate.exists():
                candidate.unlink()

    now = _utc_now()
    with _open_wal_connection(target, readonly=False) as conn:
        conn.execute("BEGIN IMMEDIATE;")
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS service_runtime (
                    service TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    health_status TEXT NOT NULL,
                    active_version TEXT NOT NULL,
                    stable_version TEXT NOT NULL,
                    replicas INTEGER NOT NULL,
                    canary_percent INTEGER NOT NULL,
                    pool_size INTEGER NOT NULL,
                    rate_limit_rps INTEGER NOT NULL,
                    p99_latency_ms INTEGER NOT NULL,
                    error_rate_pct REAL NOT NULL,
                    owner_team TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS deployment_history (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    service TEXT NOT NULL,
                    version TEXT NOT NULL,
                    deployed_at TEXT NOT NULL,
                    operator TEXT NOT NULL,
                    notes TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS error_logs (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    service TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    level TEXT NOT NULL,
                    error_code TEXT NOT NULL,
                    message TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS change_ledger (
                    idempotency_key TEXT PRIMARY KEY,
                    incident_id TEXT NOT NULL,
                    service TEXT NOT NULL,
                    action TEXT NOT NULL,
                    applied_params_json TEXT NOT NULL,
                    execution_count INTEGER NOT NULL,
                    before_status TEXT NOT NULL,
                    after_status TEXT NOT NULL,
                    note TEXT NOT NULL,
                    executed_at TEXT NOT NULL
                )
                """
            )
            existing_count = int(conn.execute("SELECT COUNT(*) FROM service_runtime").fetchone()[0])
            if existing_count == 0:
                conn.executemany(
                    """
                    INSERT INTO service_runtime (
                        service, display_name, tier, health_status, active_version,
                        stable_version, replicas, canary_percent, pool_size, rate_limit_rps,
                        p99_latency_ms, error_rate_pct, owner_team, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [(*row, now) for row in _SEED_SERVICES],
                )
                conn.executemany(
                    """
                    INSERT INTO deployment_history (
                        service, version, deployed_at, operator, notes
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    _SEED_DEPLOYMENTS,
                )
                conn.executemany(
                    """
                    INSERT INTO error_logs (
                        service, timestamp, level, error_code, message
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    _SEED_ERROR_LOGS,
                )
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
    return target


class SharedOpsStateStore:
    """跨双传输 MCP 共享的 WAL SQLite 仿真运行态与幂等变更账本。"""

    def __init__(self, db_path: Path | None = None, *, overwrite: bool = False) -> None:
        self.db_path = init_shared_ops_db(db_path=db_path, overwrite=overwrite)

    @staticmethod
    def _validate_service(service: str) -> str:
        cleaned = service.strip()
        if cleaned not in ALLOWED_SERVICES:
            allowed = ", ".join(ALLOWED_SERVICES)
            raise ValueError(f"未知微服务 {service!r}：仅支持 {allowed}。")
        return cleaned

    def get_service_health(self, service: str) -> dict[str, Any]:
        """只读查询目标服务实时健康状态与核心运行参数。"""
        target = self._validate_service(service)
        with _open_wal_connection(self.db_path, readonly=True) as conn:
            row = conn.execute(
                "SELECT * FROM service_runtime WHERE service = ?",
                (target,),
            ).fetchone()
        if row is None:
            raise ValueError(f"运行态表中未找到服务 {target!r}。")
        return {
            "service": row["service"],
            "display_name": row["display_name"],
            "tier": row["tier"],
            "health_status": row["health_status"],
            "active_version": row["active_version"],
            "stable_version": row["stable_version"],
            "replicas": int(row["replicas"]),
            "canary_percent": int(row["canary_percent"]),
            "pool_size": int(row["pool_size"]),
            "rate_limit_rps": int(row["rate_limit_rps"]),
            "p99_latency_ms": int(row["p99_latency_ms"]),
            "error_rate_pct": float(row["error_rate_pct"]),
            "owner_team": row["owner_team"],
            "updated_at": row["updated_at"],
            "transport": "streamable-http",
        }

    def get_service_metrics(self, service: str) -> dict[str, Any]:
        """只读查询目标服务 P99 延迟、错误率、连接池与副本饱和度指标。"""
        snapshot = self.get_service_health(service)
        return {
            "service": snapshot["service"],
            "health_status": snapshot["health_status"],
            "p99_latency_ms": snapshot["p99_latency_ms"],
            "error_rate_pct": snapshot["error_rate_pct"],
            "replicas": snapshot["replicas"],
            "canary_percent": snapshot["canary_percent"],
            "pool_size": snapshot["pool_size"],
            "rate_limit_rps": snapshot["rate_limit_rps"],
            "active_version": snapshot["active_version"],
            "transport": "streamable-http",
        }

    def query_error_logs(self, service: str, *, limit: int = 5) -> dict[str, Any]:
        """只读查询目标服务近期关键错误日志。"""
        target = self._validate_service(service)
        capped = max(1, min(limit, 20))
        with _open_wal_connection(self.db_path, readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT timestamp, level, error_code, message
                FROM error_logs
                WHERE service = ?
                ORDER BY timestamp DESC, seq DESC
                LIMIT ?
                """,
                (target, capped),
            ).fetchall()
        return {
            "service": target,
            "count": len(rows),
            "logs": [dict(r) for r in rows],
            "transport": "streamable-http",
        }

    def list_recent_deployments(self, service: str, *, limit: int = 5) -> dict[str, Any]:
        """只读查询目标服务近期发布流水记录。"""
        target = self._validate_service(service)
        capped = max(1, min(limit, 20))
        with _open_wal_connection(self.db_path, readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT version, deployed_at, operator, notes
                FROM deployment_history
                WHERE service = ?
                ORDER BY deployed_at DESC, seq DESC
                LIMIT ?
                """,
                (target, capped),
            ).fetchall()
        return {
            "service": target,
            "count": len(rows),
            "deployments": [dict(r) for r in rows],
            "transport": "streamable-http",
        }

    @staticmethod
    def _ledger_row_to_dict(
        row: sqlite3.Row,
        *,
        deduplicated: bool | None = None,
        note_prefix: str = "",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "incident_id": row["incident_id"],
            "idempotency_key": row["idempotency_key"],
            "service": row["service"],
            "action": row["action"],
            "applied_params": json.loads(row["applied_params_json"]),
            "execution_count": int(row["execution_count"]),
            "before_status": row["before_status"],
            "after_status": row["after_status"],
            "note": f"{note_prefix}{row['note']}",
            "executed_at": row["executed_at"],
            "transport": "stdio",
        }
        if deduplicated is not None:
            payload["deduplicated"] = deduplicated
        return payload

    def get_ledger_entry(self, idempotency_key: str) -> dict[str, Any] | None:
        """按幂等键查询已落盘的变更执行账本记录。"""
        cleaned = idempotency_key.strip()
        if not cleaned:
            return None
        with _open_wal_connection(self.db_path, readonly=True) as conn:
            row = conn.execute(
                "SELECT * FROM change_ledger WHERE idempotency_key = ?",
                (cleaned,),
            ).fetchone()
        return self._ledger_row_to_dict(row) if row is not None else None

    def apply_controlled_change(
        self,
        *,
        incident_id: str,
        idempotency_key: str,
        service: str,
        action: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """在单写事务中校验白名单与幂等键，原子翻转运行态并落盘持久账本。"""
        target = self._validate_service(service)
        cleaned_incident = incident_id.strip()
        cleaned_key = idempotency_key.strip()
        cleaned_action = action.strip()
        if not cleaned_incident or not cleaned_key:
            raise ValueError("incident_id 与 idempotency_key 均不能为空。")
        if cleaned_action not in ALLOWED_CHANGE_ACTIONS:
            allowed = ", ".join(ALLOWED_CHANGE_ACTIONS)
            raise ValueError(f"拒绝非白名单变更动作 {action!r}：仅允许受控动作 {allowed}。")

        raw_params = dict(params or {})
        allowed_keys = _ACTION_ALLOWED_PARAM_KEYS[cleaned_action]
        illegal_keys = set(raw_params) - allowed_keys
        if illegal_keys:
            bad = ", ".join(sorted(illegal_keys))
            ok = ", ".join(sorted(allowed_keys))
            raise ValueError(
                f"受控动作 {cleaned_action!r} 拒绝非白名单参数键：{bad}（仅允许 {ok}）。"
            )
        now = _utc_now()

        with _open_wal_connection(self.db_path, readonly=False) as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                existing = conn.execute(
                    "SELECT * FROM change_ledger WHERE idempotency_key = ?",
                    (cleaned_key,),
                ).fetchone()
                if existing is not None:
                    conn.execute("COMMIT;")
                    return self._ledger_row_to_dict(
                        existing,
                        deduplicated=True,
                        note_prefix="命中 SQLite 幂等账本去重缓存：",
                    )

                row = conn.execute(
                    "SELECT * FROM service_runtime WHERE service = ?",
                    (target,),
                ).fetchone()
                if row is None:
                    raise ValueError(f"运行态表中未找到服务 {target!r}。")

                before_status = str(row["health_status"])
                active_version = str(row["active_version"])
                stable_version = str(row["stable_version"])
                replicas = int(row["replicas"])
                canary_percent = int(row["canary_percent"])
                pool_size = int(row["pool_size"])
                rate_limit_rps = int(row["rate_limit_rps"])
                p99_latency_ms = int(row["p99_latency_ms"])
                error_rate_pct = float(row["error_rate_pct"])

                applied_params: dict[str, Any] = {}
                if cleaned_action == "rollback_release":
                    target_version = str(raw_params.get("target_version") or stable_version).strip()
                    if not target_version.startswith("v"):
                        raise ValueError(
                            f"target_version 格式非法（须以 v 开头）：{target_version!r}。"
                        )
                    active_version = target_version
                    canary_percent = 0
                    after_status = "healthy"
                    p99_latency_ms = 185
                    error_rate_pct = 0.12
                    applied_params = {"target_version": target_version}
                    note = f"已将 {target} 回滚至稳定版本 {target_version}，指标收敛至健康阈值内"
                elif cleaned_action == "scale_replicas":
                    next_replicas = int(raw_params.get("replicas", replicas + 4))
                    next_canary = int(raw_params.get("canary_percent", 20))
                    if not (1 <= next_replicas <= 20):
                        raise ValueError("scale_replicas 参数越界：replicas 须在 1–20 之间。")
                    if not (0 <= next_canary <= 100):
                        raise ValueError(
                            "scale_replicas 参数越界：canary_percent 须在 0–100 之间。"
                        )
                    replicas = next_replicas
                    canary_percent = next_canary
                    after_status = (
                        "healthy" if next_replicas <= 12 and next_canary <= 30 else "degraded"
                    )
                    p99_latency_ms = 210 if after_status == "healthy" else 760
                    error_rate_pct = 0.25 if after_status == "healthy" else 2.8
                    applied_params = {
                        "replicas": next_replicas,
                        "canary_percent": next_canary,
                    }
                    note = (
                        f"已将 {target} 调整为 {next_replicas} 副本（灰度 {next_canary}%），"
                        f"服务状态更新为 {after_status}"
                    )
                elif cleaned_action == "update_pool_config":
                    next_pool = int(raw_params.get("pool_size", 120))
                    next_rps = int(raw_params.get("rate_limit_rps", rate_limit_rps))
                    if not (10 <= next_pool <= 500):
                        raise ValueError(
                            "update_pool_config 参数越界：pool_size 须在 10–500 之间。"
                        )
                    if not (100 <= next_rps <= 10000):
                        raise ValueError(
                            "update_pool_config 参数越界：rate_limit_rps 须在 100–10000 之间。"
                        )
                    pool_size = next_pool
                    rate_limit_rps = next_rps
                    after_status = "healthy"
                    p99_latency_ms = 220
                    error_rate_pct = 0.18
                    applied_params = {
                        "pool_size": next_pool,
                        "rate_limit_rps": next_rps,
                    }
                    note = (
                        f"已热调 {target} 连接池至 {next_pool}、限流至 {next_rps} RPS，"
                        "服务状态恢复 healthy"
                    )
                else:  # drain_canary
                    requested_canary = int(raw_params.get("canary_percent", 0))
                    if requested_canary != 0:
                        raise ValueError("drain_canary 参数非法：canary_percent 仅允许设为 0。")
                    canary_percent = 0
                    after_status = "healthy"
                    p99_latency_ms = 230
                    error_rate_pct = 0.2
                    applied_params = {"canary_percent": 0}
                    note = f"已摘除 {target} 全部异常灰度实例流量，状态恢复 healthy"

                conn.execute(
                    """
                    UPDATE service_runtime
                    SET health_status = ?,
                        active_version = ?,
                        replicas = ?,
                        canary_percent = ?,
                        pool_size = ?,
                        rate_limit_rps = ?,
                        p99_latency_ms = ?,
                        error_rate_pct = ?,
                        updated_at = ?
                    WHERE service = ?
                    """,
                    (
                        after_status,
                        active_version,
                        replicas,
                        canary_percent,
                        pool_size,
                        rate_limit_rps,
                        p99_latency_ms,
                        error_rate_pct,
                        now,
                        target,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO change_ledger (
                        idempotency_key, incident_id, service, action,
                        applied_params_json, execution_count, before_status,
                        after_status, note, executed_at
                    ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
                    """,
                    (
                        cleaned_key,
                        cleaned_incident,
                        target,
                        cleaned_action,
                        json.dumps(applied_params, ensure_ascii=False, sort_keys=True),
                        before_status,
                        after_status,
                        note,
                        now,
                    ),
                )
                conn.execute("COMMIT;")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                raise

        return {
            "incident_id": cleaned_incident,
            "idempotency_key": cleaned_key,
            "service": target,
            "action": cleaned_action,
            "applied_params": applied_params,
            "execution_count": 1,
            "deduplicated": False,
            "before_status": before_status,
            "after_status": after_status,
            "note": note,
            "executed_at": now,
            "transport": "stdio",
        }


# endregion shared-wal-store
