"""Lab 10 本地 stdio 只读 SQLite 服务资产库 FastMCP 服务端（lab-10-cmdb-stdio）。

通过 SQLite URI 只读模式（`mode=ro`）与 `PRAGMA query_only = ON` 强制锁定只读查询边界，
暴露服务画像与值班联系人查询工具，并返回结构化字典以驱动 `MCPToolArtifact["structured_content"]`。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

CMDB_STDIO_SCRIPT = Path(__file__).resolve()
DEFAULT_CMDB_DB_PATH = (
    Path(__file__).resolve().parents[4] / ".local-data" / "lab-10" / "cmdb_readonly.sqlite"
)

_SEED_SERVICES: tuple[tuple[str, str, str, float, int, str, str, str], ...] = (
    (
        "payment-gateway",
        "核心支付清结算网关",
        "Tier-0",
        99.99,
        400,
        "支付核心架构组",
        "fin-payment-gateway",
        "auth-token-center,settlement-ledger",
    ),
    (
        "order-dispatch",
        "全渠道订单调度引擎",
        "Tier-1",
        99.95,
        800,
        "交易履约平台组",
        "trade-order-dispatch",
        "payment-gateway,inventory-allocator",
    ),
    (
        "auth-token-center",
        "统一身份令牌签发中心",
        "Tier-0",
        99.99,
        150,
        "基础安全与网关组",
        "sec-auth-token-center",
        "redis-session-cluster",
    ),
    (
        "settlement-ledger",
        "实时资金对账总账服务",
        "Tier-0",
        99.995,
        500,
        "清结算数据工程组",
        "fin-settlement-ledger",
        "pg-ledger-primary",
    ),
)

_SEED_ONCALL: tuple[tuple[str, str, str, str, str, str], ...] = (
    ("payment-gateway", "primary", "林致远", "@lin.zhiyuan", "#inc-payment-p0", "Asia/Shanghai"),
    ("payment-gateway", "backup", "周明哲", "@zhou.mingzhe", "#inc-payment-p0", "Asia/Shanghai"),
    ("order-dispatch", "primary", "陈思琪", "@chen.siqi", "#inc-order-ops", "Asia/Shanghai"),
    ("order-dispatch", "backup", "赵宇航", "@zhao.yuhang", "#inc-order-ops", "Asia/Shanghai"),
    (
        "auth-token-center",
        "primary",
        "沈清歌",
        "@shen.qingge",
        "#inc-security-core",
        "Asia/Shanghai",
    ),
    ("settlement-ledger", "primary", "陆承安", "@lu.chengan", "#inc-ledger-p0", "Asia/Shanghai"),
)


def init_demo_cmdb_db(db_path: Path | None = None, *, overwrite: bool = False) -> Path:
    """幂等初始化只读演示服务资产 SQLite 数据库（服务元数据、SLO 与值班表）。"""
    target = (db_path or DEFAULT_CMDB_DB_PATH).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if overwrite and target.exists():
        target.unlink()

    with sqlite3.connect(target) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS services (
                service_id TEXT PRIMARY KEY,
                service_name TEXT NOT NULL,
                tier TEXT NOT NULL,
                slo_target REAL NOT NULL,
                p99_budget_ms INTEGER NOT NULL,
                owner_team TEXT NOT NULL,
                repo_name TEXT NOT NULL,
                upstream_deps TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS oncall_contacts (
                service_id TEXT NOT NULL,
                role TEXT NOT NULL,
                engineer_name TEXT NOT NULL,
                handle TEXT NOT NULL,
                escalation_channel TEXT NOT NULL,
                timezone TEXT NOT NULL,
                PRIMARY KEY (service_id, role)
            );
            """
        )
        conn.executemany(
            """
            INSERT OR REPLACE INTO services (
                service_id, service_name, tier, slo_target,
                p99_budget_ms, owner_team, repo_name, upstream_deps
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            _SEED_SERVICES,
        )
        conn.executemany(
            """
            INSERT OR REPLACE INTO oncall_contacts (
                service_id, role, engineer_name, handle, escalation_channel, timezone
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            _SEED_ONCALL,
        )
        conn.commit()
    return target


# region cmdb-readonly-stdio
@contextmanager
def open_readonly_cmdb_connection(db_path: Path) -> Iterator[sqlite3.Connection]:
    """以 SQLite URI mode=ro 与 query_only=ON 强制打开只读资产库连接。"""
    resolved = db_path.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"只读资产库文件不存在：{resolved}")
    uri = f"file:{resolved.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only = ON;")
        yield conn
    finally:
        conn.close()


def build_cmdb_mcp_server(db_path: Path | None = None) -> FastMCP:
    """构建本地 stdio 只读 SQLite 服务资产 FastMCP 服务端。"""
    resolved_db = init_demo_cmdb_db(db_path)
    mcp = FastMCP(name="cmdb-readonly-sqlite")

    @mcp.tool
    def get_service_profile(service_id: str) -> dict[str, Any]:
        """按服务 ID 只读查询核心服务画像、SLO 阈值与上游依赖拓扑。"""
        normalized = service_id.strip()
        if not normalized:
            raise ToolError("service_id 不能为空。")
        with open_readonly_cmdb_connection(resolved_db) as conn:
            row = conn.execute(
                "SELECT * FROM services WHERE service_id = ?",
                (normalized,),
            ).fetchone()
        if row is None:
            raise ToolError(
                f"资产库中未找到服务：{normalized}（请先调用 list_monitored_services 查询）。"
            )
        deps = [d.strip() for d in str(row["upstream_deps"]).split(",") if d.strip()]
        return {
            "service_id": row["service_id"],
            "service_name": row["service_name"],
            "tier": row["tier"],
            "slo_target": row["slo_target"],
            "p99_budget_ms": row["p99_budget_ms"],
            "owner_team": row["owner_team"],
            "repo_name": row["repo_name"],
            "upstream_deps": deps,
            "readonly_mode": True,
            "transport": "stdio",
        }

    @mcp.tool
    def list_oncall_contacts(service_id: str) -> dict[str, Any]:
        """查询指定服务的主/备值班工程师与应急升级频道。"""
        normalized = service_id.strip()
        if not normalized:
            raise ToolError("service_id 不能为空。")
        with open_readonly_cmdb_connection(resolved_db) as conn:
            rows = conn.execute(
                """
                SELECT role, engineer_name, handle, escalation_channel, timezone
                FROM oncall_contacts
                WHERE service_id = ?
                ORDER BY CASE role WHEN 'primary' THEN 0 ELSE 1 END
                """,
                (normalized,),
            ).fetchall()
        if not rows:
            raise ToolError(f"未找到服务 {normalized} 的值班联系人记录。")
        contacts = [dict(r) for r in rows]
        return {
            "service_id": normalized,
            "contacts": contacts,
            "readonly_mode": True,
            "transport": "stdio",
        }

    @mcp.tool
    def list_monitored_services() -> dict[str, Any]:
        """列出当前资产库纳管的全部核心微服务 ID 与等级。"""
        with open_readonly_cmdb_connection(resolved_db) as conn:
            rows = conn.execute(
                "SELECT service_id, service_name, tier, owner_team "
                "FROM services ORDER BY service_id"
            ).fetchall()
        return {
            "count": len(rows),
            "services": [dict(r) for r in rows],
            "readonly_mode": True,
            "transport": "stdio",
        }

    return mcp


def main(argv: list[str] | None = None) -> None:
    """启动本地 stdio 只读 SQLite FastMCP 服务端（静默 stderr 杂讯）。"""
    for logger_name in ("fastmcp", "fastmcp.server", "mcp"):
        logging.getLogger(logger_name).setLevel(logging.CRITICAL)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        prog="lab-10-cmdb-stdio",
        description="Lab 10 本地 stdio 只读 SQLite 服务资产 FastMCP 服务端",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=None,
        help="可选自定义 SQLite 资产库路径（默认 .local-data/lab-10/cmdb_readonly.sqlite）",
    )
    args = parser.parse_args(argv)
    server = build_cmdb_mcp_server(db_path=args.db_path)
    server.run(transport="stdio", show_banner=False, log_level="CRITICAL")


# endregion cmdb-readonly-stdio

if __name__ == "__main__":
    main()
