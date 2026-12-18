"""Lab 01 全自动视觉资产采集入口。

一键完成：
1. draw.io 分层架构源图校验并导出双模 2x 无损 WebP；
2. 真实调用阿里云百炼运行 normal 与 recovery 两大场景并渲染双模 2x 无损 WebP 终端图。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python labs/lab-01-structured-agent/capture.py

@author Ateng
@since 2026-12-18
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "scripts" / "visual_pipeline.py"
DIAGRAM_SRC = REPO_ROOT / "docs" / "diagrams" / "lab-01" / "triage-arch.drawio"
OUT_DIR = REPO_ROOT / "docs" / "public" / "images" / "lab-01"


def _run(args: list[str]) -> None:
    subprocess.run([sys.executable, str(PIPELINE), *args], cwd=REPO_ROOT, check=True)


def main() -> None:
    """按序产出 Lab 01 全部双模视觉资产。"""
    _run(
        [
            "drawio",
            str(DIAGRAM_SRC),
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "triage-arch",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-01-triage --scenario normal --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-01 · 正常多工具工单分诊",
            "--badge",
            "qwen3.8-flash · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "triage-normal",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-01-triage --scenario recovery --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-01 · 工具错误线索自主恢复",
            "--badge",
            "qwen3.8-flash · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "triage-recovery",
        ]
    )


if __name__ == "__main__":
    main()
