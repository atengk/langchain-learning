"""Lab 03 全自动视觉资产采集入口。

一键真实调用阿里云百炼运行 simple-viewer、complex-sre 与 rbac-denied 三大场景，
经视觉资产流水线自动脱敏并导出浅/暗双模 2x 无损 WebP 终端图。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python labs/lab-03-dynamic-tools-routing/capture.py

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "scripts" / "visual_pipeline.py"
OUT_DIR = REPO_ROOT / "docs" / "public" / "images" / "lab-03"


def _run(args: list[str]) -> None:
    subprocess.run([sys.executable, str(PIPELINE), *args], cwd=REPO_ROOT, check=True)


def main() -> None:
    """按序产出 Lab 03 全部 3 组双模 CLI 终端视觉资产。"""
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-03-ops-router --scenario simple-viewer",
            "--prepend-cmd",
            "--title",
            "lab-03 · Viewer 简单账单查询（fast 路由 + 省 Token）",
            "--badge",
            "qwen3.8-flash · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "router-simple-viewer",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-03-ops-router --scenario complex-sre",
            "--prepend-cmd",
            "--title",
            "lab-03 · SRE 跨域复杂故障排查（smart 升档路由）",
            "--badge",
            "qwen4-max · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "router-complex-sre",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-03-ops-router --scenario rbac-denied",
            "--prepend-cmd",
            "--title",
            "lab-03 · Viewer 诱导高危写操作三层 RBAC 拦截",
            "--badge",
            "RBAC 3-Layer · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "router-rbac-denied",
        ]
    )


if __name__ == "__main__":
    main()
