"""Lab 14 全自动视觉资产采集入口。

一键真实调用阿里云百炼运行 Lab 14 发布巡检诊断场景，经视觉资产流水线产出两组 2x 无损 WebP：
1. `trace-diagnose-{light,dark}.webp`：脱敏后的真实百炼 Rich CLI 诊断报表；
2. `phoenix-trace-{light,dark}.webp`：真实 Arize Phoenix（OpenInference）亮/暗双模 Trace 瀑布图。

说明：若当前 `.env` 未配置 `PHOENIX_COLLECTOR_ENDPOINT` 或目标实例启用了登录鉴权（401），
本脚本会自动通过 `uv run --with arize-phoenix` 在临时随机端口拉起零登录单进程本地 Phoenix，
完成真实百炼 Trace 上报与双模截屏后立即清理进程与临时目录。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python labs/lab-14-observability-tracing/capture.py

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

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

from lab_14_observability_tracing.tools import SLOW_MIGRATION_TOOL_NAME
from langchain_learning import get_settings, resolve_observability_config

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "scripts" / "visual_pipeline.py"
OUT_DIR = REPO_ROOT / "docs" / "public" / "images" / "lab-14"


def _allocate_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _is_zero_login_phoenix_ready(base_url: str) -> bool:
    opener = _http_opener()
    try:
        with opener.open(f"{base_url.rstrip('/')}/v1/projects", timeout=2.5) as resp:
            return int(resp.status) == 200
    except Exception:
        return False


def _wait_for_phoenix(base_url: str, timeout_s: float = 90.0) -> None:
    opener = _http_opener()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with opener.open(f"{base_url.rstrip('/')}/healthz", timeout=2.0) as resp:
                if int(resp.status) == 200:
                    return
        except Exception:
            time.sleep(0.5)
    raise TimeoutError(f"本地 Arize Phoenix 未在 {timeout_s}s 内就绪：{base_url}")


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        with suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=5)
    else:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def _query_phoenix_trace_url(base_url: str, *, timeout_s: float = 20.0) -> str:
    """轮询 Phoenix v1 REST API 获取包含慢节点 `profile_db_migration_lock` 的 Trace 详情页 URL。"""
    opener = _http_opener()
    root = base_url.rstrip("/")
    deadline = time.monotonic() + timeout_s

    while time.monotonic() < deadline:
        try:
            with opener.open(f"{root}/v1/projects", timeout=4.0) as resp:
                proj_data: dict[str, Any] = json.loads(resp.read().decode("utf-8"))
            projects = proj_data.get("data", [])
            for proj in projects:
                project_id = str(proj.get("id") or "").strip()
                project_name = str(proj.get("name") or "default").strip()
                if not project_id:
                    continue
                encoded_name = urllib.parse.quote(project_name, safe="")
                with opener.open(f"{root}/v1/projects/{encoded_name}/spans", timeout=4.0) as s_resp:
                    span_data: dict[str, Any] = json.loads(s_resp.read().decode("utf-8"))
                spans = span_data.get("data", [])
                if not spans:
                    continue

                target_trace_id: str | None = None
                for sp in spans:
                    if sp.get("name") == SLOW_MIGRATION_TOOL_NAME:
                        ctx = sp.get("context") or {}
                        target_trace_id = str(ctx.get("trace_id") or ctx.get("traceId") or "")
                        if target_trace_id:
                            break
                if not target_trace_id:
                    ctx = spans[0].get("context") or {}
                    target_trace_id = str(ctx.get("trace_id") or ctx.get("traceId") or "")
                if target_trace_id:
                    enc_pid = urllib.parse.quote(project_id, safe="")
                    enc_tid = urllib.parse.quote(target_trace_id, safe="")
                    return f"{root}/projects/{enc_pid}/traces/{enc_tid}"
        except Exception:
            pass
        time.sleep(0.5)

    return f"{root}/projects"


def _run_pipeline(args: list[str], *, env: dict[str, str] | None = None) -> None:
    subprocess.run(
        [sys.executable, str(PIPELINE), *args],
        cwd=REPO_ROOT,
        env=env,
        check=True,
    )


def main() -> None:
    """产出 Lab 14 真实百炼 CLI 双模诊断图与 Arize Phoenix Trace 双模网页截图。"""
    cfg = get_settings()
    obs = resolve_observability_config(cfg)

    phoenix_proc: subprocess.Popen[bytes] | None = None
    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    phoenix_base_url = ""

    if obs.phoenix_enabled and obs.phoenix_endpoint:
        candidate = obs.phoenix_endpoint.removesuffix("/v1/traces")
        if _is_zero_login_phoenix_ready(candidate):
            phoenix_base_url = candidate

    try:
        if not phoenix_base_url:
            http_port = _allocate_free_port()
            grpc_port = _allocate_free_port()
            tmp_ctx = tempfile.TemporaryDirectory(
                prefix="lc-lab14-phoenix-",
                ignore_cleanup_errors=True,
            )
            uv_exe = shutil.which("uv") or "uv"
            px_env = {
                **os.environ,
                "PHOENIX_HOST": "127.0.0.1",
                "PHOENIX_PORT": str(http_port),
                "PHOENIX_GRPC_PORT": str(grpc_port),
                "PHOENIX_WORKING_DIR": tmp_ctx.name,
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
            phoenix_base_url = f"http://127.0.0.1:{http_port}"
            _wait_for_phoenix(phoenix_base_url)

        cli_env = {
            **os.environ,
            "PHOENIX_COLLECTOR_ENDPOINT": f"{phoenix_base_url}/v1/traces",
        }
        _run_pipeline(
            [
                "cli",
                "--cmd",
                "uv run lab-14-trace --scenario diagnose --tier fast --slow-ms 250",
                "--prepend-cmd",
                "--title",
                "lab-14 · 发布前变更巡检慢节点与跨中断 Trace 诊断",
                "--badge",
                "qwen3.8-flash · Live",
                "--out-dir",
                str(OUT_DIR),
                "--name",
                "trace-diagnose",
            ],
            env=cli_env,
        )

        trace_url = _query_phoenix_trace_url(phoenix_base_url)
        print(f"[lab-14 capture] Phoenix trace URL: {trace_url}")
        web_args = [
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
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "phoenix-trace",
        ]
        if "/traces/" in trace_url:
            web_args.extend(["--wait-selector", f"text={SLOW_MIGRATION_TOOL_NAME}"])
        _run_pipeline(web_args)
    finally:
        if phoenix_proc is not None:
            _kill_process_tree(phoenix_proc)
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    main()
