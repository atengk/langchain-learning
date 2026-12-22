"""OpsPilot 综合实战视觉资产全自动采集入口（按工单渐进扩充）。

当前已支持阶段：
- `foundation`（#38）：`opspilot-arch` 架构图与 `foundation-probe` 底座探活终端图；
- `orchestration`（#39）：`opspilot-graph` 主图拓扑图与 `orchestration-plan` 排障规划终端图；
- `serving`（#41）：`hitl-cli-run` Rich 审批闭环终端图与 `web-console` 双模内嵌控制台浏览器实态图。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python capstone/capture.py --stage serving

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import suppress
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]
PIPELINE = REPO_ROOT / "scripts" / "visual_pipeline.py"
DIAGRAM_DIR = REPO_ROOT / "docs" / "diagrams" / "capstone"
OUT_DIR = REPO_ROOT / "docs" / "public" / "images" / "capstone"


def _run(args: list[str], *, extra_env: dict[str, str] | None = None) -> None:
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    subprocess.run([sys.executable, str(PIPELINE), *args], cwd=REPO_ROOT, env=env, check=True)


def _allocate_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_ready(url: str, timeout_s: float = 45.0) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with opener.open(url, timeout=2.0) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.4)
    raise TimeoutError(f"OpsPilot 网关未在 {timeout_s}s 内就绪：{url}")


def _kill_proc_tree(proc: subprocess.Popen[bytes]) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        with suppress(Exception):
            proc.wait(timeout=5)
        time.sleep(0.3)
    else:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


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


def capture_serving(*, offline: bool = False) -> None:
    """采集工单 #41 Rich 审批闭环 CLI 与内嵌双模 Web 控制台浏览器实态双模图。"""
    with tempfile.TemporaryDirectory(
        prefix="opspilot-capture-",
        ignore_cleanup_errors=True,
    ) as tmp_str:
        tmp_dir = Path(tmp_str)
        cli_env = {
            "STORAGE_BACKEND_MODE": "local",
            "STORAGE_LOCAL_DIR": str(tmp_dir / "cli-local"),
        }
        cmd = (
            "uv run opspilot-cli --mode run --scenario standard-rollback --offline"
            if offline
            else "uv run opspilot-cli --mode run --scenario standard-rollback"
        )
        badge = "Python 3.13 · Offline" if offline else "HITL + Idempotent · Live"
        _run(
            [
                "cli",
                "--cmd",
                cmd,
                "--prepend-cmd",
                "--title",
                "capstone · OpsPilot 三态审批、双重幂等执行与防污染记忆闭环",
                "--badge",
                badge,
                "--out-dir",
                str(OUT_DIR),
                "--name",
                "hitl-cli-run",
            ],
            extra_env=cli_env,
        )

        # 启动临时 opspilot-serve，发起真实首段 SSE 抵达审批门控后自动截取双模控制台实态
        port = _allocate_free_port()
        srv_env = {
            **os.environ,
            "STORAGE_BACKEND_MODE": "local",
            "STORAGE_LOCAL_DIR": str(tmp_dir / "srv-local"),
        }
        # 通过 opspilot-serve 入口脚本直接启动
        srv_cmd = [
            "uv",
            "run",
            "opspilot-serve",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--data-dir",
            str(tmp_dir / "srv-data"),
        ]
        if offline:
            srv_cmd.append("--offline")

        proc = subprocess.Popen(
            srv_cmd,
            cwd=REPO_ROOT,
            env=srv_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            base_url = f"http://127.0.0.1:{port}"
            _wait_ready(f"{base_url}/readyz")

            # 发起标准支付网关应急请求至首段 SSE 命中 interrupt 优雅收束
            with httpx.Client(trust_env=False, timeout=90.0) as client:
                resp = client.post(
                    f"{base_url}/api/v1/incidents/stream",
                    headers={"X-API-Key": "opspilot-demo-key"},
                    json={
                        "incident_id": "INC-2026-0101",
                        "service": "payment-gateway",
                        "alert_summary": (
                            "payment-gateway 发布 v2.18.4 后 P99 飙升至 1920ms，"
                            "报 ERR_PG_POOL_EXHAUSTED"
                        ),
                        "severity": "P0",
                    },
                )
                resp.raise_for_status()
                if "event: interrupt" not in resp.text:
                    raise RuntimeError(
                        f"首段 SSE 未按预期停靠审批门控（响应片段：{resp.text[:300]}）"
                    )

            _run(
                [
                    "web",
                    "--url",
                    f"{base_url}/?thread_id=opspilot:INC-2026-0101",
                    "--wait-selector",
                    "#approval-panel:not(.hidden)",
                    "--width",
                    "1280",
                    "--height",
                    "920",
                    "--full-page",
                    "--no-proxy",
                    "--out-dir",
                    str(OUT_DIR),
                    "--name",
                    "web-console",
                ]
            )
        finally:
            _kill_proc_tree(proc)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="OpsPilot 综合实战视觉资产全自动采集入口")
    parser.add_argument(
        "--stage",
        choices=("foundation", "orchestration", "serving", "all"),
        default="serving",
        help="采集阶段（默认 serving 采集工单 #41 资产）",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="CLI 与网关实跑图使用离线测试替身（默认优先实跑真实阿里云百炼模型）",
    )
    args = parser.parse_args(argv)
    if args.stage in ("foundation", "all"):
        capture_foundation(offline=args.offline)
    if args.stage in ("orchestration", "all"):
        capture_orchestration(offline=args.offline)
    if args.stage in ("serving", "all"):
        capture_serving(offline=args.offline)


if __name__ == "__main__":
    main()
