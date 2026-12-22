"""Lab 13 全自动视觉资产采集入口。

一键完成两类视觉产物导出（全部产出浅/暗双模 2x 无损 WebP）：
1. draw.io 深度智能体分层架构图串行导出（`deep-agent-arch-{light,dark}.webp`）；
2. 真实百炼（主代理 smart + 子代理 fast）多文件设计文档生成 CLI 双模终端图
   （`deep-agent-run-{light,dark}.webp`）。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python labs/lab-13-deep-agents/capture.py

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "scripts" / "visual_pipeline.py"
DIAGRAM = REPO_ROOT / "docs" / "diagrams" / "lab-13" / "deep-agent-arch.drawio"
OUT_DIR = REPO_ROOT / "docs" / "public" / "images" / "lab-13"


def _run(args: list[str]) -> None:
    subprocess.run([sys.executable, str(PIPELINE), *args], cwd=REPO_ROOT, check=True)


def main() -> None:
    """按序产出 Lab 13 的 1 组 draw.io 双模分层架构图与 1 组真实百炼 CLI 双模终端图。"""
    _run(
        [
            "drawio",
            str(DIAGRAM),
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "deep-agent-arch",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-13-deep-agent --tier smart",
            "--timeout",
            "300",
            "--prepend-cmd",
            "--title",
            "lab-13 · Deep Agents 0.7 多文件需求分析与设计文档生成",
            "--badge",
            "qwen4-max + qwen3.8-flash · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "deep-agent-run",
        ]
    )


if __name__ == "__main__":
    main()
