"""Lab 12 全自动视觉资产采集入口。

一键完成两类视觉产物导出（全部产出浅/暗双模 2x 无损 WebP）：
1. draw.io 四大多智能体协作拓扑全景对比图串行导出（`multi-agent-topologies-{light,dark}.webp`）；
2. 真实百炼 `all` 四拓扑同输入横向对比 CLI 终端图（`multi-agent-compare-{light,dark}.webp`）。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python labs/lab-12-multi-agent-patterns/capture.py

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "scripts" / "visual_pipeline.py"
DIAGRAM = REPO_ROOT / "docs" / "diagrams" / "lab-12" / "multi-agent-topologies.drawio"
OUT_DIR = REPO_ROOT / "docs" / "public" / "images" / "lab-12"


def _run(args: list[str]) -> None:
    subprocess.run([sys.executable, str(PIPELINE), *args], cwd=REPO_ROOT, check=True)


def main() -> None:
    """按序产出 Lab 12 的 1 组 draw.io 双模全景图与 1 组真实百炼四拓扑对比终端图。"""
    _run(
        [
            "drawio",
            str(DIAGRAM),
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "multi-agent-topologies",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-12-multi-agent --topology all --tier fast",
            "--timeout",
            "240",
            "--prepend-cmd",
            "--title",
            "lab-12 · 四大官方多智能体协作拓扑同输入横向对比",
            "--badge",
            "qwen3.8-flash · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "multi-agent-compare",
        ]
    )


if __name__ == "__main__":
    main()
