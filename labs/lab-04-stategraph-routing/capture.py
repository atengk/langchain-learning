"""Lab 04 全自动视觉资产采集入口。

一键真实调用阿里云百炼运行 autofix 与 circuit-break 两大核心场景，
经视觉资产流水线自动脱敏并导出浅/暗双模 2x 无损 WebP 终端图。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python labs/lab-04-stategraph-routing/capture.py

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "scripts" / "visual_pipeline.py"
OUT_DIR = REPO_ROOT / "docs" / "public" / "images" / "lab-04"


def _run(args: list[str]) -> None:
    subprocess.run([sys.executable, str(PIPELINE), *args], cwd=REPO_ROOT, check=True)


def main() -> None:
    """按序产出 Lab 04 全部 2 组双模 CLI 终端视觉资产。"""
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-04-pr-review --scenario autofix --max-revisions 2 --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-04 · PR 变更审查与分级自动修复闭环",
            "--badge",
            "qwen3.8-flash · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "pr-review-autofix",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-04-pr-review --scenario circuit-break --max-revisions 2 --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-04 · 顽固高危漏洞循环熔断与人工升级",
            "--badge",
            "qwen3.8-flash · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "pr-review-circuit-break",
        ]
    )


if __name__ == "__main__":
    main()
