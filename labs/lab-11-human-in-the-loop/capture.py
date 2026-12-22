"""Lab 11 全自动视觉资产采集入口。

一键真实调用阿里云百炼运行双轨场景，经视觉资产流水线自动脱敏并导出浅/暗双模 2x 无损 WebP：
1. `native`：LangGraph 1.3 `interrupt(response_schema)` 强校验重填、驳回重拟、修正与幂等重放；
2. `middleware`：LangChain 1.7 `HumanInTheLoopMiddleware(interrupt_mode="per_call", when=...)`
   只读/预发零中断自动放行与生产高危 `edit` / `reject` 条件门控。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python labs/lab-11-human-in-the-loop/capture.py

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "scripts" / "visual_pipeline.py"
OUT_DIR = REPO_ROOT / "docs" / "public" / "images" / "lab-11"


def _run(args: list[str]) -> None:
    subprocess.run([sys.executable, str(PIPELINE), *args], cwd=REPO_ROOT, check=True)


def main() -> None:
    """产出 Lab 11 两组真实百炼双模 CLI 终端图（主轨原生 interrupt + 对照轨 Middleware）。"""
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-11-hitl --scenario native --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-11 · 原生 interrupt(response_schema) 与幂等执行",
            "--badge",
            "qwen3.8-flash · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "hitl-native",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-11-hitl --scenario middleware --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-11 · HumanInTheLoopMiddleware 条件门控对照",
            "--badge",
            "qwen3.8-flash · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "hitl-middleware",
        ]
    )


if __name__ == "__main__":
    main()
