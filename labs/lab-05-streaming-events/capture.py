"""Lab 05 全自动视觉资产采集入口。

一键真实调用阿里云百炼运行 incident 与 tool-error 两大流式排障场景，
经视觉资产流水线自动脱敏并导出浅/暗双模 2x 无损 WebP 终端图。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python labs/lab-05-streaming-events/capture.py

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "scripts" / "visual_pipeline.py"
OUT_DIR = REPO_ROOT / "docs" / "public" / "images" / "lab-05"


def _run(args: list[str]) -> None:
    subprocess.run([sys.executable, str(PIPELINE), *args], cwd=REPO_ROOT, check=True)


def main() -> None:
    """按序产出 Lab 05 全部 2 组双模 CLI 终端视觉资产。"""
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-05-stream-diag --scenario incident --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-05 · 四通道实时进度与日志排障终端",
            "--badge",
            "qwen3.8-flash · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "stream-incident",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-05-stream-diag --scenario tool-error --async-mode --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-05 · 异步流工具异常捕获与降级排障",
            "--badge",
            "qwen3.8-flash · Async Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "stream-tool-error",
        ]
    )


if __name__ == "__main__":
    main()
