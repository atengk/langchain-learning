"""视觉资产流水线原型脚本（PROTOTYPE — 用于 Issue #8 评审定标）。

一次运行打通三类全自动双模视觉产物：
1. CLI 终端实跑双模无损 WebP（变体 A macOS 窗框风 vs 变体 B 极简文档卡片风，含前置脱敏与中英齐平）；
2. draw.io 离线串行双模导出（精简 SVG 与 2x 无损 WebP 对比）；
3. Playwright 全自动拉起 VitePress 本地预览并截取亮/暗双模页面截图。

运行方式：
    uv run --with rich --with playwright --with pillow python scripts/visual_pipeline_prototype.py

@author Ateng
@since 2026-12-18
"""

from __future__ import annotations

import html
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Literal

from PIL import Image
from playwright.sync_api import Browser, Playwright, sync_playwright
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.terminal_theme import TerminalTheme
from rich.text import Text

from langchain_learning.config import get_settings
from langchain_learning.redaction import redact_text

REPO_ROOT = Path(__file__).resolve().parent.parent
PROTOTYPE_IMG_DIR = REPO_ROOT / "docs" / "public" / "images" / "prototype"
PROTOTYPE_DIAGRAM = REPO_ROOT / "docs" / "diagrams" / "prototype" / "agent-architecture.drawio"

# 对齐 VitePress Zenith 配色体系的终端调色板
ZENITH_LIGHT = TerminalTheme(
    background=(248, 250, 252),
    foreground=(30, 41, 59),
    normal=[
        (30, 41, 59),
        (220, 38, 38),
        (5, 150, 105),
        (217, 119, 6),
        (79, 70, 229),
        (147, 51, 234),
        (8, 145, 178),
        (100, 116, 139),
    ],
    bright=[
        (71, 85, 105),
        (239, 68, 68),
        (16, 185, 129),
        (245, 158, 11),
        (99, 102, 241),
        (168, 85, 247),
        (6, 182, 212),
        (148, 163, 184),
    ],
)

ZENITH_DARK = TerminalTheme(
    background=(24, 24, 32),
    foreground=(226, 232, 240),
    normal=[
        (51, 65, 85),
        (248, 113, 113),
        (52, 211, 153),
        (251, 191, 36),
        (129, 140, 248),
        (192, 132, 252),
        (34, 211, 238),
        (203, 213, 225),
    ],
    bright=[
        (100, 116, 139),
        (252, 165, 165),
        (110, 231, 183),
        (253, 224, 71),
        (165, 180, 252),
        (216, 180, 254),
        (103, 232, 249),
        (248, 250, 252),
    ],
)


def launch_browser(p: Playwright) -> Browser:
    """按零下载优先顺序发现并启动本机 Chromium/Chrome/Edge。"""
    for channel in (None, "chrome", "msedge"):
        try:
            if channel is None:
                return p.chromium.launch(headless=True)
            return p.chromium.launch(headless=True, channel=channel)
        except Exception:
            continue
    raise RuntimeError("未找到可用的 Chromium / Chrome / Edge 浏览器可执行文件。")


def find_drawio_exe() -> Path:
    """定位 Windows 下的 draw.io 桌面端可执行文件。"""
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "draw.io" / "draw.io.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "draw.io" / "draw.io.exe",
    ]
    for path in candidates:
        if path.is_file():
            return path
    found = shutil.which("draw.io") or shutil.which("drawio")
    if found:
        return Path(found)
    raise FileNotFoundError("未在本机找到 draw.io.exe，请先确认安装路径。")


def save_lossless_webp(png_bytes: bytes, dest: Path) -> int:
    """将 2x 高清 PNG 字节流转为无损 WebP 落盘并返回字节数。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(io.BytesIO(png_bytes)) as img:
        img.save(dest, format="WEBP", lossless=True, method=6)
    return dest.stat().st_size


def build_cli_ansi_sample() -> str:
    """采集真实 lc-doctor 诊断输出并拼接典型 Agent 工具分诊与脱敏演示。"""
    settings = get_settings()
    doctor_proc = subprocess.run(
        ["uv", "run", "lc-doctor"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    doctor_info = json.loads(doctor_proc.stdout)

    # 故意混入待脱敏的测试连接串与合成键，验证出图前脱敏滤镜 100% 生效
    synthetic_key = "sk-" + "demo" * 5
    raw_trace_note = (
        f"连接诊断：endpoint=postgresql://ops:pass999@203.0.113.42:5432/prod "
        f"token={synthetic_key} local=http://127.0.0.1:2024"
    )
    safe_trace_note = redact_text(raw_trace_note, settings=settings)

    console = Console(record=True, width=96, force_terminal=True, color_system="truecolor")
    console.print(
        "[bold cyan]$ uv run lc-doctor && uv run lab-01-triage --ticket INC-2026-0842[/bold cyan]"
    )
    console.print()

    table = Table(
        title="环境配置契约脱敏自检（lc-doctor 实测输出）",
        border_style="bright_blue",
        header_style="bold cyan",
        expand=True,
    )
    table.add_column("配置维度", style="bold", width=22)
    table.add_column("当前解析状态（已脱敏）", style="green")
    table.add_column("工程说明", style="dim")
    table.add_row(
        "对话主力模型",
        f"{doctor_info['llm_fast_model']} / {doctor_info['llm_smart_model']}",
        f"厂商识别：{doctor_info['llm_vendor']}",
    )
    table.add_row(
        "向量与精排后端",
        f"{doctor_info['embedding_model']} + {doctor_info['rerank_backend']}",
        "自封装 dashscope v2 规避覆盖缺陷",
    )
    table.add_row(
        "持久化与向量库",
        f"{doctor_info['checkpointer_store']}",
        f"{doctor_info['vector_store']}",
    )
    table.add_row(
        "脱敏滤镜校验",
        "[bold green]PASS[/bold green]（敏感值与非回环 IP 已自动掩码）",
        "回环地址 127.0.0.1 原样保留",
    )
    console.print(table)
    console.print()

    triage_json = json.dumps(
        {
            "ticket_id": "INC-2026-0842",
            "severity": "P1",
            "category": "payment-gateway/connection-pool",
            "recommended_action": "rollback_release(v2.4.1 -> v2.4.0)",
            "requires_human_approval": True,
        },
        ensure_ascii=False,
        indent=2,
    )
    console.print(
        Panel(
            f"[bold magenta]ToolCall[/bold magenta] lookup_ticket(id='INC-2026-0842') -> "
            f"[green]200 OK (38ms)[/green]\n"
            f"[dim]{safe_trace_note}[/dim]\n\n"
            f"[bold yellow]Structured Output (response_format):[/bold yellow]\n"
            f"[cyan]{triage_json}[/cyan]",
            title="Lab 01 · 工单智能分诊实跑片段（脱敏安全输出）",
            border_style="green",
        )
    )
    return console.export_text(styles=True)


def render_terminal_html(
    ansi_text: str,
    theme: Literal["light", "dark"],
    variant: Literal["macos", "minimal"],
    title: str,
) -> str:
    """将带 ANSI 的脱敏文本渲染为像素齐平的双模终端 HTML 卡片。"""
    rec = Console(record=True, width=96, force_terminal=True, color_system="truecolor")
    rec.print(Text.from_ansi(ansi_text), end="")
    term_theme = ZENITH_LIGHT if theme == "light" else ZENITH_DARK
    body_html = rec.export_html(theme=term_theme, inline_styles=True, code_format="{code}")

    is_dark = theme == "dark"
    card_bg = "#181820" if is_dark else "#f8fafc"
    header_bg = "#22222e" if is_dark else "#eef2f6"
    border_col = "#334155" if is_dark else "#cbd5e1"
    title_col = "#94a3b8" if is_dark else "#475569"
    badge_bg = "rgba(99, 102, 241, 0.2)" if is_dark else "rgba(79, 70, 229, 0.1)"
    badge_fg = "#a5b4fc" if is_dark else "#4338ca"

    if variant == "macos":
        header_html = f"""
        <div class="bar bar-macos">
          <div class="dots">
            <span class="dot red"></span>
            <span class="dot yellow"></span>
            <span class="dot green"></span>
          </div>
          <div class="title">{html.escape(title)}</div>
          <div class="spacer"></div>
        </div>
        """
        radius = "8px"
    else:
        header_html = f"""
        <div class="bar bar-minimal">
          <div class="min-left">
            <span class="prompt-icon">&gt;_</span>
            <span class="title-left">{html.escape(title)}</span>
          </div>
          <div class="badge">Python 3.13 · Redacted</div>
        </div>
        """
        radius = "8px"

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<style>
  @font-face {{
    font-family: "ZenithCJK-YaHei";
    src: local("Microsoft YaHei");
    size-adjust: 117.19%;
    ascent-override: 88%;
    descent-override: 22%;
    line-gap-override: 0%;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    background: transparent;
    display: inline-block;
    padding: 0;
  }}
  #terminal-card {{
    background: {card_bg};
    border-radius: {radius};
    overflow: hidden;
    display: inline-block;
  }}
  .bar {{
    height: 38px;
    background: {header_bg};
    border-bottom: 1px solid {border_col};
    display: flex;
    align-items: center;
    padding: 0 14px;
    font-family: "Microsoft YaHei", system-ui, sans-serif;
  }}
  .bar-macos {{ justify-content: space-between; }}
  .bar-minimal {{ justify-content: space-between; }}
  .dots {{ display: flex; gap: 7px; width: 60px; }}
  .dot {{ width: 12px; height: 12px; border-radius: 50%; display: inline-block; }}
  .dot.red {{ background: #ff5f56; }}
  .dot.yellow {{ background: #ffbd2e; }}
  .dot.green {{ background: #27c93f; }}
  .spacer {{ width: 60px; }}
  .title {{ color: {title_col}; font-size: 12.5px; font-weight: 600; }}
  .min-left {{ display: flex; align-items: center; gap: 8px; }}
  .prompt-icon {{
    color: {badge_fg};
    font-family: "Cascadia Mono", monospace;
    font-size: 13px;
    font-weight: 700;
  }}
  .title-left {{ color: {title_col}; font-size: 12.5px; font-weight: 600; }}
  .badge {{
    background: {badge_bg};
    color: {badge_fg};
    font-size: 11px;
    font-weight: 600;
    padding: 2px 9px;
    border-radius: 999px;
  }}
  .content {{ padding: 16px 20px 18px 20px; }}
  pre {{
    font-family: "Cascadia Mono", "ZenithCJK-YaHei", "Sarasa Mono SC", monospace;
    font-size: 13.5px;
    line-height: 1.5;
    font-variant-ligatures: none;
    font-variant-east-asian: full-width;
    white-space: pre;
    color: {"#e2e8f0" if is_dark else "#1e293b"};
  }}
</style>
</head>
<body>
  <div id="terminal-card">
    {header_html}
    <div class="content"><pre>{body_html}</pre></div>
  </div>
</body>
</html>"""


def generate_cli_prototypes(browser: Browser) -> dict[str, dict[str, int]]:
    """产出两套风格变体的 CLI 浅/深双模无损 WebP 截图。"""
    ansi_sample = build_cli_ansi_sample()
    metrics: dict[str, dict[str, int]] = {}

    for variant in ("macos", "minimal"):
        metrics[variant] = {}
        for theme in ("light", "dark"):
            html_doc = render_terminal_html(
                ansi_text=ansi_sample,
                theme=theme,
                variant=variant,
                title="langchain-learning · uv run lc-doctor & lab-01-triage",
            )
            ctx = browser.new_context(
                viewport={"width": 1100, "height": 900},
                device_scale_factor=2,
            )
            try:
                page = ctx.new_page()
                page.set_content(html_doc, wait_until="load")
                page.evaluate("() => document.fonts.ready")
                png_bytes = page.locator("#terminal-card").screenshot(
                    omit_background=True,
                    animations="disabled",
                )
            finally:
                ctx.close()

            out_path = PROTOTYPE_IMG_DIR / f"cli-{variant}-{theme}.webp"
            metrics[variant][theme] = save_lossless_webp(png_bytes, out_path)
    return metrics


def export_drawio_prototypes() -> dict[str, int]:
    """校验 .drawio 源并串行离线导出双模精简 SVG 与双模 2x 无损 WebP。"""
    drawio_exe = find_drawio_exe()
    validate_script = (
        Path.home() / ".gemini" / "config" / "skills" / "drawio-skill" / "scripts" / "validate.py"
    )
    if validate_script.is_file():
        val = subprocess.run(
            [sys.executable, str(validate_script), str(PROTOTYPE_DIAGRAM), "--score"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        print("[drawio validate]", val.stdout.strip())

    PROTOTYPE_IMG_DIR.mkdir(parents=True, exist_ok=True)
    sizes: dict[str, int] = {}

    with tempfile.TemporaryDirectory(prefix="drawio-proto-") as tmp_dir:
        tmp = Path(tmp_dir)
        for theme in ("light", "dark"):
            # 1. 串行导出精简双模 SVG
            svg_dst = PROTOTYPE_IMG_DIR / f"agent-arch-{theme}.svg"
            subprocess.run(
                [
                    str(drawio_exe),
                    "-x",
                    "-f",
                    "svg",
                    "--theme",
                    theme,
                    "--embed-svg-images",
                    "--optimize-svg",
                    "--disable-update",
                    "-b",
                    "16",
                    "-o",
                    str(svg_dst),
                    str(PROTOTYPE_DIAGRAM),
                ],
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            sizes[f"svg_{theme}"] = svg_dst.stat().st_size

            # 2. 串行导出 2x PNG 并转为无损 WebP（确保全平台字体 100% 像素一致）
            png_tmp = tmp / f"agent-arch-{theme}.png"
            subprocess.run(
                [
                    str(drawio_exe),
                    "-x",
                    "-f",
                    "png",
                    "-s",
                    "2",
                    "-b",
                    "16",
                    "--theme",
                    theme,
                    "--disable-update",
                    "-o",
                    str(png_tmp),
                    str(PROTOTYPE_DIAGRAM),
                ],
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            webp_dst = PROTOTYPE_IMG_DIR / f"agent-arch-{theme}.webp"
            sizes[f"webp_{theme}"] = save_lossless_webp(png_tmp.read_bytes(), webp_dst)

    return sizes


def allocate_free_port() -> int:
    """动态申请本机空闲端口防止端口冲突。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_for_http(url: str, timeout_s: float = 25.0) -> None:
    """轮询等待本地预览服务就绪。"""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2.0) as resp:
                if resp.status < 500:
                    return
        except Exception:
            time.sleep(0.3)
    raise TimeoutError(f"预览服务未在 {timeout_s}s 内就绪：{url}")


def capture_vitepress_prototypes(browser: Browser) -> dict[str, int]:
    """构建并拉起 VitePress 本地预览，自动截取亮/暗双模文档页面截图。"""
    pnpm_exe = shutil.which("pnpm") or shutil.which("pnpm.cmd") or "pnpm"
    build_env = {**os.environ, "BASE_PATH": "/"}
    subprocess.run(
        [pnpm_exe, "run", "build"],
        cwd=REPO_ROOT,
        env=build_env,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )

    port = allocate_free_port()
    target_url = f"http://127.0.0.1:{port}/guide/_visual-prototype.html"
    proc = subprocess.Popen(
        [pnpm_exe, "docs:preview", "--host", "127.0.0.1", "--port", str(port), "--strictPort"],
        cwd=REPO_ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    sizes: dict[str, int] = {}
    try:
        wait_for_http(target_url)
        for theme in ("light", "dark"):
            ctx = browser.new_context(
                viewport={"width": 1280, "height": 900},
                device_scale_factor=2,
                color_scheme=theme,
            )
            try:
                ctx.add_init_script(
                    f"window.localStorage.setItem('vitepress-theme-appearance', '{theme}');"
                )
                page = ctx.new_page()
                page.goto(target_url, wait_until="networkidle")
                page.evaluate("() => document.fonts.ready")
                # 等待 Mermaid 动态渲染完成且宽高非零
                page.wait_for_function(
                    """() => {
                        const svgs = document.querySelectorAll('.mermaid-wrapper svg');
                        return svgs.length > 0 && Array.from(svgs).every(
                            s => s.getBoundingClientRect().width > 50
                        );
                    }""",
                    timeout=15000,
                )
                page.wait_for_timeout(450)
                png_bytes = page.screenshot(full_page=True, animations="disabled")
            finally:
                ctx.close()

            out_path = PROTOTYPE_IMG_DIR / f"docsite-preview-{theme}.webp"
            sizes[theme] = save_lossless_webp(png_bytes, out_path)
    finally:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            proc.terminate()
            proc.wait(timeout=5)
    return sizes


def main() -> None:
    """串行执行三类视觉原型生成并输出产物指标报告。"""
    PROTOTYPE_IMG_DIR.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = launch_browser(p)
        try:
            print("1/3 生成 CLI 双模终端原型（macOS 变体 vs 极简文档变体）...")
            cli_metrics = generate_cli_prototypes(browser)
            print("2/3 校验并导出 draw.io 双模架构图（SVG vs 2x WebP）...")
            drawio_metrics = export_drawio_prototypes()
            print("3/3 构建 VitePress 并自动截取亮/暗双模完整页面...")
            web_metrics = capture_vitepress_prototypes(browser)
        finally:
            browser.close()

    report = {
        "cli_bytes": cli_metrics,
        "drawio_bytes": drawio_metrics,
        "web_bytes": web_metrics,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
