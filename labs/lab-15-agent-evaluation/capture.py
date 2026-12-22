"""Lab 15 全自动视觉资产采集入口。

一键真实调用阿里云百炼运行全矩阵四维基准评测（qwen4-max vs qwen3.8-flash × Prompt v1/v2，
固定由 qwen4-max 担任 Rubric 评测裁判），经视觉资产流水线自动脱敏并导出浅/暗双模 2x 无损 WebP。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python labs/lab-15-agent-evaluation/capture.py

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "scripts" / "visual_pipeline.py"
OUT_DIR = REPO_ROOT / "docs" / "public" / "images" / "lab-15"


def main() -> None:
    """产出 Lab 15 真实百炼 Rich 四维基准对比报表双模 2x 无损 WebP 图。"""
    subprocess.run(
        [
            sys.executable,
            str(PIPELINE),
            "cli",
            "--cmd",
            "uv run lab-15-eval --mode full --min-pass-rate 0.65",
            "--prepend-cmd",
            "--title",
            "lab-15 · qwen4-max ↔ qwen3.8-flash 与 Prompt A/B 四维基准",
            "--badge",
            "Bailian Live · Judge: qwen4-max",
            "--timeout",
            "360",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "eval-benchmark",
        ],
        cwd=REPO_ROOT,
        check=True,
    )


if __name__ == "__main__":
    main()
