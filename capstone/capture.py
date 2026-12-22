"""OpsPilot 综合实战视觉资产全自动采集入口（按工单渐进扩充）。

当前已支持阶段：
- `foundation`（#38）：`opspilot-arch` 架构图与 `foundation-probe` 底座探活终端图；
- `orchestration`（#39）：`opspilot-graph` 主图拓扑图与 `orchestration-plan` 排障规划终端图。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python capstone/capture.py --stage orchestration

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PIPELINE = REPO_ROOT / "scripts" / "visual_pipeline.py"
DIAGRAM_DIR = REPO_ROOT / "docs" / "diagrams" / "capstone"
OUT_DIR = REPO_ROOT / "docs" / "public" / "images" / "capstone"


def _run(args: list[str], *, extra_env: dict[str, str] | None = None) -> None:
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    subprocess.run([sys.executable, str(PIPELINE), *args], cwd=REPO_ROOT, env=env, check=True)


def capture_foundation(*, offline: bool = False) -> None:
    """采集 Ticket 1 架构图与底座探活 CLI 双模视觉资产。"""
    _run(
        [
            "drawio",
            str(DIAGRAM_DIR / "opspilot-arch.drawio"),
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "opspilot-arch",
        ]
    )

    cmd = (
        "uv run opspilot-cli --mode probe --offline"
        if offline
        else "uv run opspilot-cli --mode probe"
    )
    badge = "Python 3.13 · Offline" if offline else "Milvus + FastMCP · Live"
    _run(
        [
            "cli",
            "--cmd",
            cmd,
            "--prepend-cmd",
            "--title",
            "capstone · OpsPilot 领域底座与双传输 MCP 闭环探活",
            "--badge",
            badge,
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "foundation-probe",
        ]
    )


def capture_orchestration(*, offline: bool = False) -> None:
    """采集 Ticket 2 主图与双隔离子图拓扑图及并行排障规划 CLI 双模视觉资产。"""
    _run(
        [
            "drawio",
            str(DIAGRAM_DIR / "opspilot-graph.drawio"),
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "opspilot-graph",
        ]
    )

    cmd = (
        "uv run opspilot-cli --mode plan --scenario standard-rollback --offline"
        if offline
        else "uv run opspilot-cli --mode plan --scenario standard-rollback"
    )
    badge = "Python 3.13 · Offline" if offline else "qwen3.8-flash + qwen4-max · Live"
    _run(
        [
            "cli",
            "--cmd",
            cmd,
            "--prepend-cmd",
            "--title",
            "capstone · OpsPilot 5 节点主图与 Send 双隔离子图并行规划",
            "--badge",
            badge,
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "orchestration-plan",
        ]
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="OpsPilot 综合实战视觉资产全自动采集入口")
    parser.add_argument(
        "--stage",
        choices=("foundation", "orchestration", "all"),
        default="orchestration",
        help="采集阶段（默认 orchestration 采集 Ticket 2 资产）",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="CLI 实跑图使用离线测试替身（默认优先实跑真实阿里云百炼模型）",
    )
    args = parser.parse_args(argv)
    if args.stage in ("foundation", "all"):
        capture_foundation(offline=args.offline)
    if args.stage in ("orchestration", "all"):
        capture_orchestration(offline=args.offline)


if __name__ == "__main__":
    main()
