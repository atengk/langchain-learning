"""全仓自动化视觉资产流水线工具（Visual Asset Pipeline CLI）。

提供三大统一子命令，支持零人工干预全自动产出适配 VitePress Zenith `<VpImage>` 的双模高清视觉资产：
- `cli`: 执行命令或读取文本，经 `langchain_learning.redaction.redact_text` 脱敏后
  渲染极简技术文档风双模 2x 无损 WebP；
- `drawio`: 静态校验 `.drawio` 源图并串行离线导出双模 2x 无损 WebP（默认）或精简 SVG；
- `web`: 自动抓取本地 Web / Trace / VitePress 页面的浅色与深色双模 2x 无损 WebP 截图。

调用方式：
    uv run --with rich --with playwright --with pillow python scripts/visual_pipeline.py --help

@author Ateng
@since 2026-12-18
"""

from __future__ import annotations

import argparse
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
from rich.terminal_theme import TerminalTheme
from rich.text import Text

from langchain_learning.config import get_settings
from langchain_learning.redaction import redact_text

REPO_ROOT = Path(__file__).resolve().parent.parent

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


# 面向 FastAPI Swagger UI (/docs) 的深色轻量适配样式（仅在页面存在 #swagger-ui 时注入）
_SWAGGER_UI_DARK_CSS = """
html, body {
  background: #181820 !important;
  color: #e2e8f0 !important;
}
.swagger-ui,
.swagger-ui .info .title,
.swagger-ui .info p,
.swagger-ui .info li,
.swagger-ui .opblock-tag,
.swagger-ui .opblock .opblock-summary-path,
.swagger-ui .opblock .opblock-summary-description,
.swagger-ui .opblock-description-wrapper p,
.swagger-ui .responses-inner h4,
.swagger-ui .responses-inner h5,
.swagger-ui table thead tr th,
.swagger-ui table tbody tr td,
.swagger-ui .parameter__name,
.swagger-ui .parameter__type,
.swagger-ui .model-title,
.swagger-ui .model,
.swagger-ui .prop-type,
.swagger-ui label,
.swagger-ui .btn,
.swagger-ui section.models h4,
.swagger-ui section.models h4 span,
.swagger-ui .models-control,
.swagger-ui .model-box-control,
.swagger-ui .model-hint {
  color: #e2e8f0 !important;
}
.swagger-ui .renderedMarkdown code {
  background: #27273a !important;
  color: #a5b4fc !important;
}
.swagger-ui .info a {
  color: #818cf8 !important;
}
.swagger-ui .scheme-container,
.swagger-ui .opblock-section-header,
.swagger-ui section.models,
.swagger-ui section.models .model-container {
  background: #22222e !important;
  border-color: #334155 !important;
  box-shadow: none !important;
}
.swagger-ui .models-control,
.swagger-ui .model-box-control,
.swagger-ui .model-box,
.swagger-ui section.models button,
.swagger-ui section.models .model-container button {
  background: transparent !important;
  color: #e2e8f0 !important;
}
.swagger-ui section.models .model-box-control .model-title,
.swagger-ui section.models .model-container span {
  color: #cbd5e1 !important;
}
.swagger-ui section.models svg {
  fill: #cbd5e1 !important;
}
.swagger-ui .model-toggle::after {
  filter: invert(0.85) !important;
}
.swagger-ui .opblock {
  background: rgba(34, 34, 46, 0.85) !important;
  border-color: #334155 !important;
}
.swagger-ui .opblock-body pre.microlight,
.swagger-ui textarea,
.swagger-ui input[type="text"],
.swagger-ui select {
  background: #0f172a !important;
  color: #e2e8f0 !important;
  border-color: #475569 !important;
}
.swagger-ui .topbar {
  background: #111118 !important;
}
.swagger-ui svg.arrow,
.swagger-ui .expand-operation svg,
.swagger-ui .opblock-control-arrow svg {
  fill: #cbd5e1 !important;
}
"""


def launch_browser(p: Playwright, *, no_proxy: bool = False) -> Browser:
    """按零下载优先顺序启动本机可用 Chromium / Chrome / Edge 无头浏览器。

    Args:
        p: 已激活的 Playwright 实例。
        no_proxy: 为 True 时附加 `--no-proxy-server`，绕过宿主机系统代理直连局域网或本机服务。

    Returns:
        已启动的无头浏览器句柄。

    Raises:
        RuntimeError: 本机不存在任何受支持的 Chromium 内核浏览器时抛出。
    """
    launch_args = ["--no-proxy-server"] if no_proxy else []
    for channel in (None, "chrome", "msedge"):
        try:
            if channel is None:
                return p.chromium.launch(headless=True, args=launch_args)
            return p.chromium.launch(headless=True, channel=channel, args=launch_args)
        except Exception:
            continue
    raise RuntimeError("未找到可用的 Chromium / Chrome / Edge 浏览器可执行文件。")


def find_drawio_exe() -> Path:
    """定位本机 draw.io 桌面端可执行文件。

    Returns:
        `draw.io.exe` 或 `drawio` 可执行文件路径。

    Raises:
        FileNotFoundError: 常见安装路径与系统 PATH 中均未找到时抛出。
    """
    candidates = [
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "draw.io" / "draw.io.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "draw.io" / "draw.io.exe",
    ]
    for path in candidates:
        if path.is_file():
            return path
    found = shutil.which("draw.io") or shutil.which("drawio")
    if found:
        return Path(found)
    raise FileNotFoundError("未在本机找到 draw.io 桌面端可执行文件，请检查安装路径。")


def save_lossless_webp(png_bytes: bytes, dest: Path) -> int:
    """将 PNG 字节流转为无损 WebP 并写入目标路径（超 16383px WebP 上限时自动等比缩放）。

    Args:
        png_bytes: 原始 2x 高清 PNG 字节流。
        dest: 目标 `.webp` 输出路径。

    Returns:
        落盘后的文件字节大小。
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(io.BytesIO(png_bytes)) as img:
        max_dim = max(img.width, img.height)
        if max_dim > 16000:
            scale = 16000.0 / max_dim
            img = img.resize(
                (max(1, int(img.width * scale)), max(1, int(img.height * scale))),
                Image.Resampling.LANCZOS,
            )
        img.save(dest, format="WEBP", lossless=True, method=6)
    return dest.stat().st_size


def render_minimal_terminal_html(
    ansi_text: str,
    *,
    theme: Literal["light", "dark"],
    title: str,
    badge: str,
    width: int,
) -> str:
    """将脱敏后的 ANSI 文本渲染为极简技术文档风终端 HTML（中英 1:1 像素齐平）。

    Args:
        ansi_text: 已脱敏的带 ANSI 色彩终端文本。
        theme: 目标主题（`light` 或 `dark`）。
        title: 标题栏左侧展示的命令或实验标识。
        badge: 标题栏右侧状态徽章文案（如 `Python 3.13 · Live`）。
        width: Rich 终端字符列宽。

    Returns:
        可直接交由 Playwright 截屏的完整 HTML 文档字符串。
    """
    # 归一化 Windows \r\n 并禁止 Rich 对已排版好的子进程 ANSI 输出执行二次折行
    normalized = ansi_text.replace("\r\n", "\n").replace("\r", "\n")
    rec = Console(
        record=True,
        width=max(width + 16, 128),
        force_terminal=True,
        color_system="truecolor",
        soft_wrap=True,
    )
    rec.print(
        Text.from_ansi(normalized),
        end="",
        overflow="ignore",
        crop=False,
        soft_wrap=True,
    )
    term_theme = ZENITH_LIGHT if theme == "light" else ZENITH_DARK
    body_html = rec.export_html(theme=term_theme, inline_styles=True, code_format="{code}")

    is_dark = theme == "dark"
    card_bg = "#181820" if is_dark else "#f8fafc"
    header_bg = "#22222e" if is_dark else "#eef2f6"
    border_col = "#334155" if is_dark else "#cbd5e1"
    title_col = "#94a3b8" if is_dark else "#475569"
    badge_bg = "rgba(99, 102, 241, 0.2)" if is_dark else "rgba(79, 70, 229, 0.1)"
    badge_fg = "#a5b4fc" if is_dark else "#4338ca"
    text_col = "#e2e8f0" if is_dark else "#1e293b"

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
    border-radius: 8px;
    overflow: hidden;
    display: inline-block;
  }}
  .bar {{
    height: 38px;
    background: {header_bg};
    border-bottom: 1px solid {border_col};
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    padding: 0 14px;
    font-family: "Microsoft YaHei", system-ui, sans-serif;
  }}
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
    white-space: nowrap;
  }}
  .content {{ padding: 16px 20px 18px 20px; }}
  pre {{
    font-family: "Cascadia Mono", "ZenithCJK-YaHei", "Sarasa Mono SC", monospace;
    font-size: 13.5px;
    line-height: 1.5;
    font-variant-ligatures: none;
    font-variant-east-asian: full-width;
    white-space: pre;
    color: {text_col};
  }}
</style>
</head>
<body>
  <div id="terminal-card">
    <div class="bar">
      <div class="min-left">
        <span class="prompt-icon">&gt;_</span>
        <span class="title-left">{html.escape(title)}</span>
      </div>
      <div class="badge">{html.escape(badge)}</div>
    </div>
    <div class="content"><pre>{body_html}</pre></div>
  </div>
</body>
</html>"""


def capture_cli_dual(
    raw_ansi: str,
    *,
    out_dir: Path,
    name: str,
    title: str,
    badge: str = "Python 3.13 · Live",
    width: int = 96,
) -> dict[str, int]:
    """对终端文本执行强制脱敏并产出浅色/深色双模 2x 无损 WebP 终端图。

    Args:
        raw_ansi: 原始捕获的终端文本（可含 ANSI 色彩转义序列）。
        out_dir: 成品输出目录（通常为 `docs/public/images/<lab>`）。
        name: 输出文件名前缀（生成 `<name>-light.webp` 与 `<name>-dark.webp`）。
        title: 终端卡片标题栏左侧标题。
        badge: 终端卡片右上角状态徽章。
        width: 终端排版字符宽度。

    Returns:
        包含浅色与深色成品字节大小的字典。
    """
    settings = get_settings()
    safe_ansi = redact_text(raw_ansi, settings=settings)
    sizes: dict[str, int] = {}

    with sync_playwright() as p:
        browser = launch_browser(p)
        try:
            for theme in ("light", "dark"):
                html_doc = render_minimal_terminal_html(
                    safe_ansi,
                    theme=theme,
                    title=title,
                    badge=badge,
                    width=width,
                )
                ctx = browser.new_context(
                    viewport={"width": 1200, "height": 960},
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
                out_path = out_dir / f"{name}-{theme}.webp"
                sizes[theme] = save_lossless_webp(png_bytes, out_path)
        finally:
            browser.close()
    return sizes


def export_drawio_dual(
    src: Path,
    *,
    out_dir: Path,
    name: str | None = None,
    fmt: Literal["webp", "svg"] = "webp",
    skip_validate: bool = False,
) -> dict[str, int]:
    """校验 `.drawio` 源文件并串行离线导出双模成品（默认 2x 无损 WebP）。

    Args:
        src: `.drawio` 源文件路径。
        out_dir: 成品输出目录。
        name: 输出文件名前缀；缺省沿用源文件 stem。
        fmt: 成品格式，`webp`（默认，全平台像素一致）或 `svg`（精简矢量）。
        skip_validate: 是否跳过 `drawio-skill` 的 `validate.py --score` 静态检查。

    Returns:
        包含浅色与深色成品字节大小的字典。
    """
    if not src.is_file():
        raise FileNotFoundError(f"未找到 draw.io 源文件：{src}")

    if not skip_validate:
        validate_script = (
            Path.home()
            / ".gemini"
            / "config"
            / "skills"
            / "drawio-skill"
            / "scripts"
            / "validate.py"
        )
        if validate_script.is_file():
            val = subprocess.run(
                [sys.executable, str(validate_script), str(src), "--score"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
                check=True,
            )
            print("[drawio validate]", val.stdout.strip())

    drawio_exe = find_drawio_exe()
    abs_src = src.resolve()
    stem = name or abs_src.stem
    out_dir.mkdir(parents=True, exist_ok=True)
    sizes: dict[str, int] = {}

    def _run_drawio(cmd: list[str], log_path: Path) -> None:
        # Windows 下 Electron 派生辅助子进程会继承匿名管道句柄导致 capture_output 死等 EOF，
        # 因此将输出落盘至临时日志文件：既规避管道死锁，又在导出失败时保留完整错误诊断。
        with log_path.open("w+", encoding="utf-8") as log_file:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                timeout=150,
                check=False,
            )
        if proc.returncode != 0:
            detail = log_path.read_text(encoding="utf-8", errors="replace").strip()
            raise RuntimeError(
                f"draw.io 导出失败（exit={proc.returncode}）：{detail or '无额外日志'}"
            )

    with tempfile.TemporaryDirectory(prefix="lc-drawio-") as tmp_dir:
        tmp = Path(tmp_dir)
        for idx, theme in enumerate(("light", "dark")):
            if idx > 0:
                # Windows Electron 进程退出后单实例锁释放存在短暂延迟，间隔 2s 避免二次启动竞态
                time.sleep(2.0)
            log_path = tmp / f"drawio-{theme}.log"
            if fmt == "svg":
                dst = out_dir / f"{stem}-{theme}.svg"
                _run_drawio(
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
                        str(dst.resolve()),
                        str(abs_src),
                    ],
                    log_path,
                )
                sizes[theme] = dst.stat().st_size
            else:
                png_tmp = tmp / f"{stem}-{theme}.png"
                _run_drawio(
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
                        str(png_tmp.resolve()),
                        str(abs_src),
                    ],
                    log_path,
                )
                dst = out_dir / f"{stem}-{theme}.webp"
                sizes[theme] = save_lossless_webp(png_tmp.read_bytes(), dst)
    return sizes


def _allocate_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for_http(url: str, timeout_s: float = 25.0) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with opener.open(url, timeout=2.0) as resp:
                if resp.status < 500:
                    return
        except Exception:
            time.sleep(0.3)
    raise TimeoutError(f"目标服务未在 {timeout_s}s 内就绪：{url}")


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def capture_web_dual(
    *,
    out_dir: Path,
    name: str,
    url: str | None = None,
    vitepress_route: str | None = None,
    wait_selector: str | None = None,
    scroll_to: str | None = None,
    viewport_width: int = 1280,
    viewport_height: int = 900,
    full_page: bool = False,
    timeout_ms: int = 20000,
    no_proxy: bool = False,
) -> dict[str, int]:
    """全自动截取 Web / Trace / VitePress 页面的浅色与深色双模无损 WebP 图。

    Args:
        out_dir: 成品输出目录。
        name: 输出文件名前缀。
        url: 直接访问的目标页面 URL（与 `vitepress_route` 二选一）。
        vitepress_route: 自动启动 `pnpm docs:preview` 后访问的相对路由
            （如 `/guide/getting-started.html`）。
        wait_selector: 截屏前额外等待可见的 CSS 选择器。
        scroll_to: 截屏前滚动定位至目标元素的 CSS 选择器（仅视口截屏生效）。
        viewport_width: 视口宽度（CSS 像素）。
        viewport_height: 视口高度（CSS 像素）。
        full_page: 是否截取整页长图（超高页面自动降为 1x 防 Chromium 16384px 纹理折返）。
        timeout_ms: 页面与选择器等待超时时间（毫秒）。
        no_proxy: 是否绕过宿主机系统代理直连目标页面（抓取局域网 Phoenix / 本机网关时建议开启）。

    Returns:
        包含浅色与深色成品字节大小的字典。
    """
    if bool(url) == bool(vitepress_route):
        raise ValueError("`--url` 与 `--vitepress-route` 必须且仅能指定其中一个。")

    preview_proc: subprocess.Popen[bytes] | None = None
    target_url = url or ""
    sizes: dict[str, int] = {}

    def _prepare_page(page, *, theme: Literal["light", "dark"], need_full_scroll: bool) -> None:
        page.goto(target_url, wait_until="networkidle", timeout=timeout_ms)
        page.evaluate("() => document.fonts.ready")
        if wait_selector:
            page.wait_for_selector(
                wait_selector,
                state="visible",
                timeout=timeout_ms,
            )
        # 针对 FastAPI Swagger UI (/docs) 提供轻量深色适配（仅在命中 #swagger-ui 时注入）
        if theme == "dark":
            is_swagger = bool(
                page.evaluate("() => Boolean(document.querySelector('#swagger-ui, .swagger-ui'))")
            )
            if is_swagger:
                page.add_style_tag(content=_SWAGGER_UI_DARK_CSS)
                page.wait_for_timeout(120)
        # 1. 等待全部 Mermaid / Markmap 异步图表完成渲染（拦截加载占位期误判）
        page.wait_for_function(
            """() => {
                const mermaids = Array.from(document.querySelectorAll('.mermaid-wrapper'));
                for (const w of mermaids) {
                    if (w.querySelector('.mermaid-loading')) return false;
                    const err = w.querySelector('.mermaid-error');
                    const svg = w.querySelector('svg');
                    if (!err && (!svg || svg.getBoundingClientRect().width <= 20)) return false;
                }
                const markmaps = Array.from(document.querySelectorAll('.markmap-wrapper'));
                for (const w of markmaps) {
                    const g = w.querySelector('svg g');
                    if (!g || g.getBoundingClientRect().width <= 20) return false;
                }
                return true;
            }""",
            timeout=timeout_ms,
        )
        # 2. 解除视口外 <VpImage loading="lazy"> 懒加载，保证整页与滚动截屏全部图片就绪
        if need_full_scroll:
            page.evaluate(
                """async () => {
                    document.querySelectorAll('img[loading="lazy"]').forEach(img => {
                        img.loading = 'eager';
                    });
                    for (let y = 0; y < document.documentElement.scrollHeight; y += 640) {
                        window.scrollTo(0, y);
                        await new Promise(r => setTimeout(r, 80));
                    }
                    window.scrollTo(0, 0);
                }"""
            )
        elif scroll_to:
            page.evaluate(
                """(sel) => {
                    const target = document.querySelector(sel);
                    if (target) {
                        const rect = target.getBoundingClientRect();
                        window.scrollTo(0, Math.max(0, window.scrollY + rect.top - 84));
                    }
                    document.querySelectorAll('img[loading="lazy"]').forEach(img => {
                        const r = img.getBoundingClientRect();
                        if (r.top < window.innerHeight + 400 && r.bottom > -400) {
                            img.loading = 'eager';
                        }
                    });
                }""",
                scroll_to,
            )
        # 3. 确认当前待截取区域内可见图片解码完成（站内 VitePress 路由校验 naturalWidth > 0）
        page.wait_for_function(
            """([checkAll, requireLoaded]) => {
                const imgs = Array.from(document.querySelectorAll('img'));
                const visible = imgs.filter(img => {
                    if (getComputedStyle(img).display === 'none') return false;
                    if (checkAll) return true;
                    const r = img.getBoundingClientRect();
                    return r.top < window.innerHeight + 300 && r.bottom > -300;
                });
                return visible.every(
                    img => img.complete && (!requireLoaded || img.naturalWidth > 0)
                );
            }""",
            arg=[need_full_scroll, bool(vitepress_route)],
            timeout=timeout_ms,
        )
        page.wait_for_timeout(350)

    try:
        if vitepress_route:
            pnpm_exe = shutil.which("pnpm") or shutil.which("pnpm.cmd") or "pnpm"
            port = _allocate_free_port()
            normalized_route = (
                vitepress_route if vitepress_route.startswith("/") else f"/{vitepress_route}"
            )
            target_url = f"http://127.0.0.1:{port}{normalized_route}"
            preview_proc = subprocess.Popen(
                [
                    pnpm_exe,
                    "docs:preview",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--strictPort",
                ],
                cwd=REPO_ROOT,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            _wait_for_http(target_url)

        with sync_playwright() as p:
            browser = launch_browser(p, no_proxy=no_proxy)
            try:
                for theme in ("light", "dark"):
                    dpr = 2
                    theme_script = (
                        "try {"
                        f"window.localStorage.setItem('vitepress-theme-appearance', '{theme}');"
                        f"window.localStorage.setItem('arize-phoenix-theme', '{theme}');"
                        "} catch (_err) {}"
                    )
                    ctx = browser.new_context(
                        viewport={"width": viewport_width, "height": viewport_height},
                        device_scale_factor=dpr,
                        color_scheme=theme,
                    )
                    try:
                        ctx.add_init_script(theme_script)
                        page = ctx.new_page()
                        _prepare_page(page, theme=theme, need_full_scroll=full_page)
                        scroll_h = int(page.evaluate("() => document.documentElement.scrollHeight"))
                        # Chromium 合成器单张纹理上限 16384px，超高整页截图自动切 1x 防画面折返
                        if full_page and scroll_h * dpr > 15000:
                            ctx.close()
                            ctx = browser.new_context(
                                viewport={"width": viewport_width, "height": viewport_height},
                                device_scale_factor=1,
                                color_scheme=theme,
                            )
                            ctx.add_init_script(theme_script)
                            page = ctx.new_page()
                            _prepare_page(page, theme=theme, need_full_scroll=True)
                        png_bytes = page.screenshot(full_page=full_page, animations="disabled")
                    finally:
                        ctx.close()
                    out_path = out_dir / f"{name}-{theme}.webp"
                    sizes[theme] = save_lossless_webp(png_bytes, out_path)
            finally:
                browser.close()
    finally:
        if preview_proc is not None:
            _kill_process_tree(preview_proc)

    return sizes


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="visual_pipeline",
        description="LangChain Learning 全自动双模视觉资产生成工具",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. cli 子命令
    p_cli = sub.add_parser("cli", help="执行命令或读取文本，生成脱敏双模 CLI 终端图")
    src_group = p_cli.add_mutually_exclusive_group(required=True)
    src_group.add_argument("--cmd", help="待执行的 Shell 命令（自动开启 FORCE_COLOR/PYTHONUTF8）")
    src_group.add_argument("--input-file", type=Path, help="已捕获的带 ANSI 终端文本文件")
    p_cli.add_argument("--out-dir", type=Path, required=True, help="成品输出目录")
    p_cli.add_argument("--name", required=True, help="输出文件名前缀")
    p_cli.add_argument("--title", default="langchain-learning", help="终端卡片标题")
    p_cli.add_argument("--badge", default="Python 3.13 · Live", help="右上角状态徽章")
    p_cli.add_argument("--width", type=int, default=96, help="终端排版字符列宽")
    p_cli.add_argument("--timeout", type=int, default=120, help="命令执行超时秒数")
    p_cli.add_argument(
        "--prepend-cmd",
        action="store_true",
        help="在终端首行自动前置 `$ <cmd>` 提示行",
    )

    # 2. drawio 子命令
    p_drawio = sub.add_parser("drawio", help="静态校验 .drawio 源图并串行离线导出双模图")
    p_drawio.add_argument("src", type=Path, help=".drawio 源文件路径")
    p_drawio.add_argument("--out-dir", type=Path, required=True, help="成品输出目录")
    p_drawio.add_argument("--name", help="输出文件名前缀（默认使用源文件 stem）")
    p_drawio.add_argument(
        "--format",
        dest="fmt",
        choices=("webp", "svg"),
        default="webp",
        help="输出格式：默认 webp（2x 无损），可选 svg（精简矢量）",
    )
    p_drawio.add_argument("--skip-validate", action="store_true", help="跳过 validate.py 结构校验")

    # 3. web 子命令
    p_web = sub.add_parser("web", help="自动抓取 Web / Trace / VitePress 页面的双模截图")
    target_group = p_web.add_mutually_exclusive_group(required=True)
    target_group.add_argument("--url", help="已运行的页面 URL（如 Phoenix 或 FastAPI 控制台）")
    target_group.add_argument(
        "--vitepress-route",
        help="自动启动 pnpm docs:preview 并访问指定站内路由（如 /guide/getting-started.html）",
    )
    p_web.add_argument("--out-dir", type=Path, required=True, help="成品输出目录")
    p_web.add_argument("--name", required=True, help="输出文件名前缀")
    p_web.add_argument("--wait-selector", help="截屏前额外等待可见的 CSS 选择器")
    p_web.add_argument("--scroll-to", help="截屏前滚动定位至目标元素的 CSS 选择器")
    p_web.add_argument("--width", type=int, default=1280, help="视口宽度（默认 1280）")
    p_web.add_argument("--height", type=int, default=900, help="视口高度（默认 900）")
    p_web.add_argument("--full-page", action="store_true", help="是否截取整页长图")
    p_web.add_argument("--timeout-ms", type=int, default=20000, help="页面等待超时毫秒数")
    p_web.add_argument(
        "--no-proxy",
        action="store_true",
        help="启动无头浏览器时附加 --no-proxy-server，绕过宿主机系统代理以稳定抓取局域网或本机页面",
    )

    return parser


def main(argv: list[str] | None = None) -> None:
    """解析命令行参数并调度对应视觉资产流水线任务。"""
    args = _build_parser().parse_args(argv)

    if args.command == "cli":
        if args.input_file is not None:
            raw_ansi = args.input_file.read_text(encoding="utf-8")
        else:
            env = {
                **os.environ,
                "FORCE_COLOR": "1",
                "CLICOLOR_FORCE": "1",
                "RICH_FORCE_TERMINAL": "1",
                "TERM": "xterm-256color",
                "COLORTERM": "truecolor",
                "PYTHONUTF8": "1",
                "COLUMNS": str(args.width),
            }
            # 清除外层 `uv run --with` 注入的临时虚拟环境路径，防止内层 `uv run` 误报路径警告
            env.pop("VIRTUAL_ENV", None)
            proc = subprocess.run(
                args.cmd,
                shell=True,
                cwd=REPO_ROOT,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=args.timeout,
                check=False,
            )
            combined = proc.stdout + (f"\n{proc.stderr}" if proc.stderr.strip() else "")
            if args.prepend_cmd:
                combined = f"\x1b[1;36m$ {args.cmd}\x1b[0m\n\n{combined}"
            if proc.returncode != 0:
                print(
                    f"[warning] 命令退出码 {proc.returncode}，仍继续脱敏渲染输出。",
                    file=sys.stderr,
                )
            raw_ansi = combined

        result = capture_cli_dual(
            raw_ansi,
            out_dir=args.out_dir,
            name=args.name,
            title=args.title,
            badge=args.badge,
            width=args.width,
        )
    elif args.command == "drawio":
        result = export_drawio_dual(
            args.src,
            out_dir=args.out_dir,
            name=args.name,
            fmt=args.fmt,
            skip_validate=args.skip_validate,
        )
    else:
        result = capture_web_dual(
            out_dir=args.out_dir,
            name=args.name,
            url=args.url,
            vitepress_route=args.vitepress_route,
            wait_selector=args.wait_selector,
            scroll_to=args.scroll_to,
            viewport_width=args.width,
            viewport_height=args.height,
            full_page=args.full_page,
            timeout_ms=args.timeout_ms,
            no_proxy=args.no_proxy,
        )

    print(json.dumps({"command": args.command, "bytes": result}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
