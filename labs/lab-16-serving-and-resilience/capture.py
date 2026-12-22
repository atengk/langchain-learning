"""Lab 16 全自动视觉资产采集入口。

一键产出三组亮/暗双模 2x 无损 WebP 资产至 `docs/public/images/lab-16/`：
1. `serving-resilience-arch-{light,dark}.webp`：经 `validate.py` 校验导出的 draw.io 架构图；
2. `openapi-docs-{light,dark}.webp`：在随机空闲端口启动本地网关并截取 `/docs` OpenAPI 页面；
3. `gateway-demo-{light,dark}.webp`：真实调用百炼与当前后端执行 `lab-16-demo` 的脱敏 CLI 报表。

运行方式：
    uv run --with rich --with playwright --with pillow \\
        python labs/lab-16-serving-and-resilience/capture.py

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from contextlib import suppress
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "scripts" / "visual_pipeline.py"
DIAGRAM_SRC = REPO_ROOT / "docs" / "diagrams" / "lab-16" / "serving-resilience-arch.drawio"
OUT_DIR = REPO_ROOT / "docs" / "public" / "images" / "lab-16"


def _allocate_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for_healthz(base_url: str, timeout_s: float = 30.0) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with opener.open(f"{base_url}/healthz", timeout=2.0) as resp:
                if int(resp.status) == 200:
                    return
        except Exception:
            time.sleep(0.3)
    raise TimeoutError(f"本地 FastAPI 网关未在 {timeout_s}s 内就绪：{base_url}")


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


def _run_pipeline(args: list[str], *, env: dict[str, str] | None = None) -> None:
    subprocess.run(
        [sys.executable, str(PIPELINE), *args],
        cwd=REPO_ROOT,
        env=env,
        check=True,
    )


def main() -> None:
    """串行产出 Lab 16 draw.io 架构图、OpenAPI /docs 双模截图与真实百炼 CLI 双模图。"""
    # 1. draw.io 源图校验与串行双模导出
    _run_pipeline(
        [
            "drawio",
            str(DIAGRAM_SRC),
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "serving-resilience-arch",
        ]
    )

    # 2. 启动本地临时端口 FastAPI 网关并抓取 /docs OpenAPI 双模网页截图
    port = _allocate_free_port()
    base_url = f"http://127.0.0.1:{port}"
    uv_exe = shutil.which("uv") or "uv"
    srv_env = {
        **os.environ,
        "STORAGE_BACKEND_MODE": "local",
        "PYTHONUTF8": "1",
    }
    srv_env.pop("VIRTUAL_ENV", None)
    srv_proc = subprocess.Popen(
        [uv_exe, "run", "lab-16-serve", "--host", "127.0.0.1", "--port", str(port)],
        cwd=REPO_ROOT,
        env=srv_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for_healthz(base_url)
        # Swagger UI 5 默认经公网 CDN 加载静态资源；Chromium 本机回环天然直连，
        # 因此此处不传 --no-proxy 以便代理环境下仍能加载 CDN 资源
        _run_pipeline(
            [
                "web",
                "--url",
                f"{base_url}/docs",
                "--wait-selector",
                ".swagger-ui .opblock",
                "--width",
                "1280",
                "--height",
                "900",
                "--full-page",
                "--timeout-ms",
                "30000",
                "--out-dir",
                str(OUT_DIR),
                "--name",
                "openapi-docs",
            ]
        )
    finally:
        _kill_process_tree(srv_proc)

    # 3. 真实调用阿里云百炼与当前后端执行 lab-16-demo 并采集双模 CLI 实证图
    # 置空远端 Phoenix 端点避免未认证实例 401 日志污染 CLI 教学截图
    cli_env = {**os.environ, "PHOENIX_COLLECTOR_ENDPOINT": ""}
    _run_pipeline(
        [
            "cli",
            "--cmd",
            "uv run lab-16-demo --tier fast",
            "--prepend-cmd",
            "--title",
            "lab-16 · FastAPI 原生 SSE 网关与 Redis 8 弹性护栏",
            "--badge",
            "qwen3.8-flash · Live",
            "--out-dir",
            str(OUT_DIR),
            "--name",
            "gateway-demo",
        ],
        env=cli_env,
    )


if __name__ == "__main__":
    main()
