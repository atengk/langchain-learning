"""OpsPilot 只读遥测 Streamable HTTP FastMCP 服务端（opspilot-telemetry-mcp）。

共享本地 WAL SQLite 运行态，通过 Streamable HTTP (`/mcp`) 暴露指标、错误日志、
近期发布记录与实时健康状态探针；可由统一运行时默认自举，也支持命令行独立启动。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import socket
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import uvicorn
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from opspilot.ops_store import DEFAULT_OPS_DB_PATH, SharedOpsStateStore


# region telemetry-http-mcp
def build_telemetry_mcp_server(db_path: Path | None = None) -> FastMCP:
    """构建基于共享 WAL SQLite 的只读遥测 Streamable HTTP FastMCP 服务端。"""
    store = SharedOpsStateStore(db_path=db_path)
    mcp = FastMCP(name="opspilot-telemetry-http")

    @mcp.tool
    def get_service_metrics(service: str) -> dict[str, Any]:
        """只读查询指定微服务的实时 P99 延迟、错误率、连接池与副本指标。"""
        try:
            return store.get_service_metrics(service)
        except ValueError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool
    def query_error_logs(service: str, limit: int = 5) -> dict[str, Any]:
        """只读查询指定微服务近期关键错误日志与错误码。"""
        try:
            return store.query_error_logs(service, limit=limit)
        except ValueError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool
    def list_recent_deployments(service: str, limit: int = 5) -> dict[str, Any]:
        """只读查询指定微服务近期上线与基线版本发布流水。"""
        try:
            return store.list_recent_deployments(service, limit=limit)
        except ValueError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool
    def get_service_health(service: str) -> dict[str, Any]:
        """只读探活指定微服务的实时健康状态、活跃版本与核心配置快照。"""
        try:
            return store.get_service_health(service)
        except ValueError as exc:
            raise ToolError(str(exc)) from None

    return mcp


@contextlib.asynccontextmanager
async def run_telemetry_http_server(
    *,
    db_path: Path | None = None,
    host: str = "127.0.0.1",
    port: int = 0,
    startup_timeout: float = 10.0,
) -> AsyncIterator[str]:
    """在本地回环随机或指定端口自举 Streamable HTTP 遥测 MCP 服务端并优雅闭环退出。"""
    mcp_server = build_telemetry_mcp_server(db_path=db_path)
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
                raise RuntimeError(f"OpsPilot 遥测 MCP 服务启动失败：{exc}") from exc
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError("等待 OpsPilot 遥测 MCP 服务就绪超时。")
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


# endregion telemetry-http-mcp


def main(argv: list[str] | None = None) -> None:
    """独立启动 OpsPilot 只读遥测 Streamable HTTP FastMCP 服务端。"""
    logging.getLogger("fastmcp").setLevel(logging.INFO)
    parser = argparse.ArgumentParser(
        prog="opspilot-telemetry-mcp",
        description="OpsPilot 只读遥测 Streamable HTTP FastMCP 服务端",
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听主机（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8781, help="监听端口（默认 8781）")
    parser.add_argument(
        "--db-path",
        type=Path,
        default=DEFAULT_OPS_DB_PATH,
        help="共享 WAL SQLite 运行态数据库路径",
    )
    args = parser.parse_args(argv)
    mcp_server = build_telemetry_mcp_server(db_path=args.db_path)
    app = mcp_server.http_app(path="/mcp", transport="streamable-http")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
