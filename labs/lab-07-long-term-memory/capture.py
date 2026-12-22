"""Lab 07 全自动视觉资产采集入口。

一键真实调用阿里云百炼（qwen3.8-flash + text-embedding-v4）运行 cross-thread 与 isolation
两大核心场景，经视觉资产流水线自动脱敏并导出浅/暗双模 2x 无损 WebP 终端图。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python labs/lab-07-long-term-memory/capture.py

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "scripts" / "visual_pipeline.py"
OUT_DIR = REPO_ROOT / "docs" / "public" / "images" / "lab-07"


def _run(args: list[str]) -> None:
    subprocess.run([sys.executable, str(PIPELINE), *args], cwd=REPO_ROOT, check=True)


def main() -> None:
    """按序产出 Lab 07 全部 2 组双模 CLI 终端视觉资产。"""
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-07-memory-assistant --scenario cross-thread --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-07 · 跨线程语义回忆与同 Key 幂等覆写",
            "--badge",
            "qwen3.8-flash + text-embedding-v4 · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "memory-cross-thread",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-07-memory-assistant --scenario isolation --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-07 · 三层命名空间团队共享与个人隔离",
            "--badge",
            "qwen3.8-flash + text-embedding-v4 · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "memory-isolation",
        ]
    )


if __name__ == "__main__":
    main()
