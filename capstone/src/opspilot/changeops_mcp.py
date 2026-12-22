"""OpsPilot 受控变更执行本地 stdio FastMCP 服务端（opspilot-changeops-mcp）。

严格限制在 4 类声明式受控变更动作白名单内（rollback_release / scale_replicas /
update_pool_config / drain_canary），通过共享 WAL SQLite 持久幂等账本保证相同
idempotency_key 严格只执行一次真实副作用，并实时翻转目标服务健康状态。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from opspilot.ops_store import DEFAULT_OPS_DB_PATH, SharedOpsStateStore

CHANGEOPS_STDIO_SCRIPT = Path(__file__).resolve()


# region changeops-stdio-mcp
def build_changeops_mcp_server(db_path: Path | None = None) -> FastMCP:
    """构建本地 stdio 受控变更执行与幂等账本 FastMCP 服务端。"""
    store = SharedOpsStateStore(db_path=db_path)
    mcp = FastMCP(name="opspilot-changeops-stdio")

    @mcp.tool
    def execute_controlled_change(
        incident_id: str,
        idempotency_key: str,
        service: str,
        action: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """按幂等键执行受控白名单生产变更；重复键返回去重回执，越权动作直接拒绝。"""
        try:
            return store.apply_controlled_change(
                incident_id=incident_id,
                idempotency_key=idempotency_key,
                service=service,
                action=action,
                params=params,
            )
        except (ValueError, TypeError) as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool
    def get_change_ledger_entry(idempotency_key: str) -> dict[str, Any]:
        """按幂等键查询已落盘的变更执行账本审计记录。"""
        entry = store.get_ledger_entry(idempotency_key)
        if entry is None:
            raise ToolError(f"未找到幂等键 {idempotency_key!r} 对应的变更账本记录。")
        return entry

    return mcp


def main(argv: list[str] | None = None) -> None:
    """启动本地 stdio 受控变更执行 FastMCP 服务端（静默 stderr 杂讯并强制 UTF-8）。"""
    for logger_name in ("fastmcp", "fastmcp.server", "mcp"):
        logging.getLogger(logger_name).setLevel(logging.CRITICAL)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        prog="opspilot-changeops-mcp",
        description="OpsPilot 本地 stdio 受控变更执行与幂等账本 FastMCP 服务端",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=DEFAULT_OPS_DB_PATH,
        help="共享 WAL SQLite 运行态数据库路径",
    )
    args = parser.parse_args(argv)
    server = build_changeops_mcp_server(db_path=args.db_path)
    server.run(transport="stdio", show_banner=False, log_level="CRITICAL")


# endregion changeops-stdio-mcp

if __name__ == "__main__":
    main()
