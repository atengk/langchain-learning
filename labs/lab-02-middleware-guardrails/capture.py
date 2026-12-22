"""Lab 02 全自动视觉资产采集入口。

一键真实调用阿里云百炼运行 pii-audit、resilience 与 context-budget 三大场景，
经视觉资产流水线自动脱敏并导出浅/暗双模 2x 无损 WebP 终端图。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python labs/lab-02-middleware-guardrails/capture.py

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "scripts" / "visual_pipeline.py"
OUT_DIR = REPO_ROOT / "docs" / "public" / "images" / "lab-02"


def _run(args: list[str]) -> None:
    subprocess.run([sys.executable, str(PIPELINE), *args], cwd=REPO_ROOT, check=True)


def main() -> None:
    """按序产出 Lab 02 全部 3 组双模 CLI 终端视觉资产。"""
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-02-guardrails --scenario pii-audit --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-02 · 敏感工单全链路 PII 脱敏审计",
            "--badge",
            "qwen3.8-flash · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "guardrails-pii",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-02-guardrails --scenario resilience --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-02 · 工具重试与主模型故障降级",
            "--badge",
            "Fallback -> qwen3.8-flash · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "guardrails-resilience",
        ]
    )
    _run(
        [
            "cli",
            "--cmd",
            "uv run lab-02-guardrails --scenario context-budget --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-02 · 长对话摘要与交易流水裁剪",
            "--badge",
            "qwen3.8-flash · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "guardrails-context",
        ]
    )


if __name__ == "__main__":
    main()
