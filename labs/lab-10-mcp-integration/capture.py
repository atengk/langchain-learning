"""Lab 10 全自动视觉资产采集入口。

一键完成三项视觉产物导出（全部产出浅/暗双模 2x 无损 WebP）：
1. draw.io 双传输 MCP 架构图串行导出（`mcp-dual-transport-{light,dark}.webp`）；
2. 真实百炼 `bridge` 双传输异步联动 + `MCPToolArtifact` 提取 + `MCPConfig` 前缀对照终端图；
3. 真实百炼 `error-resilience` 协议级工具错误自愈重试终端图。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python labs/lab-10-mcp-integration/capture.py

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "scripts" / "visual_pipeline.py"
DIAGRAM = REPO_ROOT / "docs" / "diagrams" / "lab-10" / "mcp-dual-transport.drawio"
OUT_DIR = REPO_ROOT / "docs" / "public" / "images" / "lab-10"


def _run(args: list[str]) -> None:
    subprocess.run([sys.executable, str(PIPELINE), *args], cwd=REPO_ROOT, check=True)


def main() -> None:
    """按序产出 Lab 10 全部 1 组 draw.io 双模架构图与 2 组真实百炼 CLI 双模终端图。"""
    _run(
        [
            "drawio",
            str(DIAGRAM),
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "mcp-dual-transport",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-10-mcp-bridge --scenario bridge --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-10 · 内置 langchain[mcp] 双传输异步联动与前缀隔离",
            "--badge",
            "qwen3.8-flash + FastMCP · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "mcp-bridge",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-10-mcp-bridge --scenario error-resilience --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-10 · MCP 工具错误 (status=error) 协议容错与自愈重试",
            "--badge",
            "qwen3.8-flash + FastMCP · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "mcp-error-resilience",
        ]
    )


if __name__ == "__main__":
    main()
