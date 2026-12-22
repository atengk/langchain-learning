"""Lab 09 全自动视觉资产采集入口。

一键真实调用阿里云百炼运行 rewrite-hit 与 out-of-scope 两大自反思场景，
经视觉资产流水线自动脱敏并导出浅/暗双模 2x 无损 WebP 终端图。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python labs/lab-09-agentic-rag/capture.py

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "scripts" / "visual_pipeline.py"
OUT_DIR = REPO_ROOT / "docs" / "public" / "images" / "lab-09"


def _run(args: list[str]) -> None:
    subprocess.run([sys.executable, str(PIPELINE), *args], cwd=REPO_ROOT, check=True)


def main() -> None:
    """按序产出 Lab 09 全部 2 组真实百炼双模 CLI 终端视觉资产。"""
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-09-agentic-rag --scenario rewrite-hit --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-09 · 自反思 Agentic RAG 评分核验与溯源命中",
            "--badge",
            "qwen3.8-flash + gte-rerank-v2 · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "agentic-rewrite-hit",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-09-agentic-rag --scenario out-of-scope --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-09 · 越界提问达 max_rewrites=2 上限熔断诚实拒答",
            "--badge",
            "qwen3.8-flash + gte-rerank-v2 · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "agentic-out-of-scope",
        ]
    )


if __name__ == "__main__":
    main()
