"""Lab 06 全自动视觉资产采集入口。

一键完成：
1. 串行导出 draw.io 时间线架构图双模 2x 无损 WebP；
2. 真实调用阿里云百炼运行 crash-resume、time-travel 与 functional-compare 三大场景，
   经视觉资产流水线自动脱敏并导出浅/暗双模 2x 无损 WebP 终端图。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python labs/lab-06-checkpoints-time-travel/capture.py

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "scripts" / "visual_pipeline.py"
DIAGRAM_SRC = REPO_ROOT / "docs" / "diagrams" / "lab-06" / "time-travel-timeline.drawio"
OUT_DIR = REPO_ROOT / "docs" / "public" / "images" / "lab-06"


def _run(args: list[str]) -> None:
    subprocess.run([sys.executable, str(PIPELINE), *args], cwd=REPO_ROOT, check=True)


def main() -> None:
    """按序产出 Lab 06 全部双模视觉资产（1 组 draw.io + 3 组真实百炼 CLI 终端图）。"""
    _run(
        [
            "drawio",
            str(DIAGRAM_SRC),
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "time-travel-timeline",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-06-time-travel --scenario crash-resume --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-06 · Durability sync vs exit 硬崩溃续跑对照",
            "--badge",
            "qwen3.8-flash · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "crash-resume",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-06-time-travel --scenario time-travel --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-06 · 检查点时间线与历史分叉重放",
            "--badge",
            "qwen3.8-flash · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "time-travel",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-06-time-travel --scenario functional-compare --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-06 · Functional API 任务缓存续跑与选型对照",
            "--badge",
            "qwen3.8-flash · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "functional-compare",
        ]
    )


if __name__ == "__main__":
    main()
