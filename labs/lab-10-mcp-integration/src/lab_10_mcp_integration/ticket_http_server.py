"""Lab 10 网络 Streamable HTTP 故障工单 FastMCP 服务端（lab-10-ticket-http）。

通过 FastMCP `http_app(path="/mcp", transport="streamable-http")` 提供故障工单创建与查询工具，
内置受控业务校验错误（`ToolError` → MCP `isError=True`）及进程内随机空闲端口异步上下文管理器。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import socket
import sqlite3
import threading
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import uvicorn
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

VALID_SEVERITIES = ("P0", "P1", "P2", "P3")
DEFAULT_TICKET_DB_PATH = (
    Path(__file__).resolve().parents[4] / ".local-data" / "lab-10" / "incident_tickets.sqlite"
)


class TicketRepository:
    """线程安全的轻量 SQLite 故障工单仓储（支持临时文件或进程内内存库）。"""

    def __init__(self, db_path: Path | None = None) -> None:
        self._lock = threading.Lock()
        if db_path is None:
            self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        else:
            resolved = db_path.resolve()
            resolved.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(resolved, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS incident_tickets (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticket_id TEXT UNIQUE NOT NULL,
                    service_id TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    title TEXT NOT NULL,
                    assignee TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            self._conn.commit()

    def create_ticket(
        self,
        *,
        service_id: str,
        severity: str,
        title: str,
        assignee: str,
        summary: str,
    ) -> dict[str, Any]:
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO incident_tickets (
                    ticket_id, service_id, severity, title, assignee, summary, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'OPEN', ?)
                """,
                (f"TMP-{uuid.uuid4().hex}", service_id, severity, title, assignee, summary, now),
            )
            seq = int(cur.lastrowid or 1)
            ticket_id = f"INC-2026-{seq:04d}"
            self._conn.execute(
                "UPDATE incident_tickets SET ticket_id = ? WHERE seq = ?",
                (ticket_id, seq),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM incident_tickets WHERE seq = ?",
                (seq,),
            ).fetchone()
        return self._row_to_dict(row)

    def list_tickets(self, service_id: str = "") -> list[dict[str, Any]]:
        normalized = service_id.strip()
        with self._lock:
            if normalized:
                rows = self._conn.execute(
                    "SELECT * FROM incident_tickets WHERE service_id = ? ORDER BY seq DESC",
                    (normalized,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM incident_tickets ORDER BY seq DESC"
                ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def get_ticket(self, ticket_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM incident_tickets WHERE ticket_id = ?",
                (ticket_id.strip(),),
            ).fetchone()
        return self._row_to_dict(row) if row is not None else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "ticket_id": row["ticket_id"],
            "service_id": row["service_id"],
            "severity": row["severity"],
            "title": row["title"],
            "assignee": row["assignee"],
            "summary": row["summary"],
            "status": row["status"],
            "created_at": row["created_at"],
            "transport": "streamable-http",
        }


# region ticket-streamable-http
def build_ticket_mcp_server(
    db_path: Path | None = None,
) -> tuple[FastMCP, TicketRepository]:
    """构建网络 Streamable HTTP 故障工单 FastMCP 服务端及关联仓储。"""
    repo = TicketRepository(db_path=db_path)
    mcp = FastMCP(name="incident-ticket-http")

    @mcp.tool
    def create_incident_ticket(
        service_id: str,
        severity: str,
        title: str,
        assignee: str,
        summary: str,
        simulate_error: str = "",
    ) -> dict[str, Any]:
        """在工单中心创建故障单；非法严重级别或受控故障参数会抛出 MCP ToolError 供 Agent 自愈。"""
        if simulate_error.strip():
            raise ToolError(
                f"工单中心受控错误（{simulate_error.strip()}）："
                "请移除 simulate_error 参数后以标准参数重试。"
            )
        normalized_sev = severity.strip().upper()
        if normalized_sev not in VALID_SEVERITIES:
            allowed = "/".join(VALID_SEVERITIES)
            raise ToolError(
                f"工单严重级别非法：仅允许 {allowed}，收到 {severity!r}。"
                "请将 severity 修正为 P0/P1/P2/P3 后重新调用 create_incident_ticket。"
            )
        if not service_id.strip() or not title.strip() or not assignee.strip():
            raise ToolError("service_id、title 与 assignee 均为必填字段，不能为空。")
        return repo.create_ticket(
            service_id=service_id.strip(),
            severity=normalized_sev,
            title=title.strip(),
            assignee=assignee.strip(),
            summary=summary.strip(),
        )

    @mcp.tool
    def list_incident_tickets(service_id: str = "") -> dict[str, Any]:
        """按可选服务 ID 查询已创建的故障工单列表。"""
        tickets = repo.list_tickets(service_id=service_id)
        return {
            "count": len(tickets),
            "service_filter": service_id.strip() or "ALL",
            "tickets": tickets,
            "transport": "streamable-http",
        }

    @mcp.tool
    def get_ticket_detail(ticket_id: str) -> dict[str, Any]:
        """按工单编号查询单个故障单详情。"""
        record = repo.get_ticket(ticket_id)
        if record is None:
            raise ToolError(f"未找到编号为 {ticket_id!r} 的故障工单。")
        return record

    return mcp, repo


@contextlib.asynccontextmanager
async def run_ticket_http_server(
    *,
    db_path: Path | None = None,
    host: str = "127.0.0.1",
    port: int = 0,
    startup_timeout: float = 10.0,
) -> AsyncIterator[str]:
    """在本地回环随机空闲端口启动进程内 Streamable HTTP 工单 MCP 服务端并优雅闭环退出。"""
    mcp_server, repo = build_ticket_mcp_server(db_path=db_path)
    app = mcp_server.http_app(path="/mcp", transport="streamable-http")

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    serve_task: asyncio.Task[None] | None = None
    uv_server: uvicorn.Server | None = None
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.listen(128)
        bound_port = int(sock.getsockname()[1])

        config = uvicorn.Config(
            app,
            host=host,
            port=bound_port,
            log_level="critical",
            access_log=False,
        )
        uv_server = uvicorn.Server(config)
        uv_server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        serve_task = asyncio.create_task(uv_server.serve(sockets=[sock]))

        deadline = asyncio.get_running_loop().time() + startup_timeout
        while not uv_server.started:
            if serve_task.done():
                exc = serve_task.exception()
                raise RuntimeError(f"Streamable HTTP 工单 MCP 服务端启动失败：{exc}") from exc
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError("等待 Streamable HTTP 工单 MCP 服务端就绪超时。")
            await asyncio.sleep(0.02)
        yield f"http://{host}:{bound_port}/mcp"
    finally:
        if uv_server is not None:
            uv_server.should_exit = True
        if serve_task is not None:
            with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(serve_task, timeout=5.0)
            if not serve_task.done():
                serve_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await serve_task
        sock.close()
        repo.close()


# endregion ticket-streamable-http


def main(argv: list[str] | None = None) -> None:
    """独立启动网络 Streamable HTTP 工单 FastMCP 服务端。"""
    logging.getLogger("fastmcp").setLevel(logging.INFO)
    parser = argparse.ArgumentParser(
        prog="lab-10-ticket-http",
        description="Lab 10 网络 Streamable HTTP 故障工单 FastMCP 服务端",
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听主机（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    parser.add_argument(
        "--db-path",
        type=Path,
        default=DEFAULT_TICKET_DB_PATH,
        help="工单持久化 SQLite 文件路径",
    )
    args = parser.parse_args(argv)
    mcp_server, repo = build_ticket_mcp_server(db_path=args.db_path)
    app = mcp_server.http_app(path="/mcp", transport="streamable-http")
    try:
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    finally:
        repo.close()


if __name__ == "__main__":
    main()
