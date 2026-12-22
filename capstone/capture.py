"""OpsPilot 综合实战视觉资产全自动采集入口（按工单渐进扩充）。

支持全部 4 个阶段：
- `foundation`（#38）：`opspilot-arch` 架构图与 `foundation-probe` 底座探活终端图；
- `orchestration`（#39）：`opspilot-graph` 主图拓扑图与 `orchestration-plan` 排障规划终端图；
- `serving`（#41）：`hitl-cli-run` Rich 审批闭环终端图与 `web-console` 双模内嵌控制台浏览器实态图；
- `delivery`（#42）：`eval-report` 六用例四维评测门禁终端图与
  `trace-observability` 跨中断追踪双模实证图。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python capstone/capture.py --stage delivery

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from contextlib import suppress
from pathlib import Path
from typing import Any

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


def _query_phoenix_trace_url(base_url: str, *, timeout_s: float = 25.0) -> str | None:
    """轮询本地 Arize Phoenix v1 REST API 获取包含最完整 OpsPilot Span 树的 Trace 详情页 URL。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    root = base_url.rstrip("/")
    deadline = time.monotonic() + timeout_s

    while time.monotonic() < deadline:
        try:
            with opener.open(f"{root}/v1/projects", timeout=4.0) as resp:
                proj_data: dict[str, Any] = json.loads(resp.read().decode("utf-8"))
            projects = proj_data.get("data", [])
            best_url: str | None = None
            best_count = 0
            for proj in projects:
                project_id = str(proj.get("id") or "").strip()
                project_name = str(proj.get("name") or "default").strip()
                if not project_id:
                    continue
                encoded_name = urllib.parse.quote(project_name, safe="")
                with opener.open(
                    f"{root}/v1/projects/{encoded_name}/spans?limit=200",
                    timeout=4.0,
                ) as s_resp:
                    span_data: dict[str, Any] = json.loads(s_resp.read().decode("utf-8"))
                spans = span_data.get("data", [])
                if not spans:
                    continue
                by_trace: dict[str, list[dict[str, Any]]] = {}
                for sp in spans:
                    ctx = sp.get("context") or {}
                    tid = str(ctx.get("trace_id") or ctx.get("traceId") or "").strip()
                    if tid:
                        by_trace.setdefault(tid, []).append(sp)
                for tid, trace_spans in by_trace.items():
                    has_triage = any(
                        "triage" in str(sp.get("name", "")).lower() for sp in trace_spans
                    )
                    score = len(trace_spans) + (50 if has_triage else 0)
                    if score > best_count:
                        best_count = score
                        enc_pid = urllib.parse.quote(project_id, safe="")
                        enc_tid = urllib.parse.quote(tid, safe="")
                        best_url = f"{root}/projects/{enc_pid}/traces/{enc_tid}"
            if best_url is not None:
                return best_url
        except Exception:
            pass
        time.sleep(0.5)
    return None


def capture_eval_report(*, offline: bool = False) -> None:
    """采集工单 #42 六用例四维评测 CI 门禁终端双模图（eval-report-{light,dark}.webp）。"""
    with tempfile.TemporaryDirectory(
        prefix="opspilot-eval-cap-",
        ignore_cleanup_errors=True,
    ) as tmp_str:
        tmp_dir = Path(tmp_str)
        eval_cmd = (
            "uv run opspilot-eval --offline --min-pass-rate 0.85"
            if offline
            else "uv run opspilot-eval --min-pass-rate 0.85"
        )
        eval_badge = "Python 3.13 · Offline" if offline else "DashScope + qwen4-max Judge · Live"
        _run(
            [
                "cli",
                "--cmd",
                eval_cmd,
                "--timeout",
                "600",
                "--prepend-cmd",
                "--title",
                "capstone · OpsPilot 6 用例四维自动化评测与 CI 门禁",
                "--badge",
                eval_badge,
                "--out-dir",
                str(OUT_DIR),
                "--name",
                "eval-report",
            ],
            extra_env={
                "STORAGE_BACKEND_MODE": "local",
                "STORAGE_LOCAL_DIR": str(tmp_dir / "eval-local"),
            },
        )


def capture_trace_observability(*, offline: bool = False) -> None:
    """采集工单 #42 跨中断追踪双模实证（优先临时零登录 Arize Phoenix 页，失败回退 CLI 审计表）。"""
    with tempfile.TemporaryDirectory(
        prefix="opspilot-trace-cap-",
        ignore_cleanup_errors=True,
    ) as tmp_str:
        tmp_dir = Path(tmp_str)
        phoenix_captured = False
        if not offline:
            phoenix_proc: subprocess.Popen[bytes] | None = None
            try:
                http_port = _allocate_free_port()
                grpc_port = _allocate_free_port()
                uv_exe = shutil.which("uv") or "uv"
                px_env = {
                    **os.environ,
                    "PHOENIX_HOST": "127.0.0.1",
                    "PHOENIX_PORT": str(http_port),
                    "PHOENIX_GRPC_PORT": str(grpc_port),
                    "PHOENIX_WORKING_DIR": str(tmp_dir / "phoenix-data"),
                    "PHOENIX_ENABLE_AUTH": "false",
                    "DO_NOT_TRACK": "1",
                    "PYTHONUTF8": "1",
                }
                px_env.pop("VIRTUAL_ENV", None)
                phoenix_proc = subprocess.Popen(
                    [
                        uv_exe,
                        "run",
                        "--with",
                        "arize-phoenix",
                        "python",
                        "-m",
                        "phoenix.server.main",
                        "serve",
                    ],
                    cwd=REPO_ROOT,
                    env=px_env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                phoenix_base = f"http://127.0.0.1:{http_port}"
                _wait_ready(f"{phoenix_base}/healthz", timeout_s=150.0)

                trace_run_env = {
                    **os.environ,
                    "STORAGE_BACKEND_MODE": "local",
                    "STORAGE_LOCAL_DIR": str(tmp_dir / "trace-local"),
                    "PHOENIX_COLLECTOR_ENDPOINT": f"{phoenix_base}/v1/traces",
                    "LANGFUSE_BASE_URL": "",
                    "LANGFUSE_PUBLIC_KEY": "",
                    "LANGFUSE_SECRET_KEY": "",
                    "PYTHONUTF8": "1",
                }
                trace_run_env.pop("VIRTUAL_ENV", None)
                subprocess.run(
                    [
                        uv_exe,
                        "run",
                        "opspilot-cli",
                        "--mode",
                        "run",
                        "--scenario",
                        "standard-rollback",
                        "--trace-report",
                    ],
                    cwd=REPO_ROOT,
                    env=trace_run_env,
                    check=True,
                    timeout=240,
                )

                trace_url = _query_phoenix_trace_url(phoenix_base, timeout_s=25.0)
                if trace_url is not None:
                    print(f"[capstone delivery] Phoenix trace URL: {trace_url}")
                    _run(
                        [
                            "web",
                            "--url",
                            trace_url,
                            "--no-proxy",
                            "--width",
                            "1440",
                            "--height",
                            "860",
                            "--timeout-ms",
                            "30000",
                            "--wait-selector",
                            "text=triage_supervisor",
                            "--out-dir",
                            str(OUT_DIR),
                            "--name",
                            "trace-observability",
                        ]
                    )
                    phoenix_captured = True
            except Exception as exc:
                print(
                    "[capstone delivery] 本地 Arize Phoenix 截屏不可用，"
                    f"回退 CLI 跨中断追踪审计表：{exc}",
                    file=sys.stderr,
                )
            finally:
                if phoenix_proc is not None:
                    _kill_proc_tree(phoenix_proc)

        if not phoenix_captured:
            trace_cmd = (
                "uv run opspilot-cli --mode run --scenario standard-rollback "
                "--trace-report --offline"
                if offline
                else "uv run opspilot-cli --mode run --scenario standard-rollback --trace-report"
            )
            trace_badge = (
                "OpenInference + Langfuse · Offline"
                if offline
                else "OpenInference + Langfuse · Live"
            )
            _run(
                [
                    "cli",
                    "--cmd",
                    trace_cmd,
                    "--timeout",
                    "240",
                    "--prepend-cmd",
                    "--title",
                    "capstone · OpsPilot 跨中断双隔离观测串联与慢节点审计",
                    "--badge",
                    trace_badge,
                    "--out-dir",
                    str(OUT_DIR),
                    "--name",
                    "trace-observability",
                ],
                extra_env={
                    "STORAGE_BACKEND_MODE": "local",
                    "STORAGE_LOCAL_DIR": str(tmp_dir / "trace-fallback-local"),
                    "PHOENIX_COLLECTOR_ENDPOINT": "",
                    "LANGFUSE_BASE_URL": "",
                    "LANGFUSE_PUBLIC_KEY": "",
                    "LANGFUSE_SECRET_KEY": "",
                },
            )


def capture_delivery(*, offline: bool = False) -> None:
    """采集工单 #42 全部交付资产（四维评测 CI 门禁终端图 + 跨中断追踪双模实证图）。"""
    capture_eval_report(offline=offline)
    capture_trace_observability(offline=offline)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="OpsPilot 综合实战视觉资产全自动采集入口")
    parser.add_argument(
        "--stage",
        choices=("foundation", "orchestration", "serving", "eval", "trace", "delivery", "all"),
        default="delivery",
        help="采集阶段（默认 delivery 采集工单 #42 资产）",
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
    if args.stage == "eval":
        capture_eval_report(offline=args.offline)
    if args.stage == "trace":
        capture_trace_observability(offline=args.offline)
    if args.stage in ("delivery", "all"):
        capture_delivery(offline=args.offline)


if __name__ == "__main__":
    main()
