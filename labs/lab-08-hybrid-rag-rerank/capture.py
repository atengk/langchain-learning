"""Lab 08 全自动视觉资产采集入口。

一键完成：
1. 串行导出 draw.io 混合检索重排架构图双模 2x 无损 WebP；
2. 真实调用阿里云百炼（text-embedding-v4 + gte-rerank-v2 + qwen3.8-flash）运行
   compare 与 version-filter 两大核心场景，经视觉资产流水线自动脱敏并导出双模 2x 无损 WebP。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python labs/lab-08-hybrid-rag-rerank/capture.py

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "scripts" / "visual_pipeline.py"
DIAGRAM_SRC = REPO_ROOT / "docs" / "diagrams" / "lab-08" / "hybrid-rag-rerank-arch.drawio"
OUT_DIR = REPO_ROOT / "docs" / "public" / "images" / "lab-08"


def _run(args: list[str]) -> None:
    subprocess.run([sys.executable, str(PIPELINE), *args], cwd=REPO_ROOT, check=True)


def main() -> None:
    """按序产出 Lab 08 全部双模视觉资产（1 组 draw.io + 2 组真实百炼 CLI 终端图）。"""
    _run(
        [
            "drawio",
            str(DIAGRAM_SRC),
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "hybrid-rag-rerank-arch",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-08-hybrid-rag --scenario compare --api-version v2 --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-08 · Milvus 混合检索（RRF）与百炼二阶段精排对照",
            "--badge",
            "text-embedding-v4 + gte-rerank-v2 · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "hybrid-compare",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-08-hybrid-rag --scenario version-filter --api-version v2 --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-08 · 多版本标量过滤（api_version == v2）防污染实证",
            "--badge",
            "text-embedding-v4 + gte-rerank-v2 · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "version-filter",
        ]
    )


if __name__ == "__main__":
    main()
