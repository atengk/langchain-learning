"""OpsPilot 零前端构建单文件内嵌亮/暗双模 Web 控制台渲染器。

严格遵循 ADR-0005 与现代 Web 最佳实践：
- 静态单文件模板随包封装于 `console.html`，零外部 CDN 与前端构建链；
- 基于 `<meta name="color-scheme" content="light dark">` + `:root:has(...)` + `light-dark()`
  实现零 FOUC 亮/暗双模切换，并兼容 `vitepress-theme-appearance` 视觉流水线截屏；
- 表单采用 `:user-invalid` 与 `aria-invalid` / `aria-describedby` + `aria-live="polite"` 联动；
- 全部动态数据经 `createElement` + `textContent` 安全渲染，杜绝 DOM XSS。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
from importlib import resources


# region opspilot-web-console
def render_opspilot_console_html(
    *,
    default_api_key: str = "opspilot-demo-key",
    require_auth: bool = True,
    offline: bool = False,
) -> str:
    """加载随包封装的单文件双模 Web 控制台模板并注入运行态引导配置。"""
    template = resources.files("opspilot").joinpath("console.html").read_text(encoding="utf-8")
    boot_config = json.dumps(
        {
            "defaultApiKey": default_api_key if require_auth else "",
            "requireAuth": require_auth,
            "modeLabel": "Offline · 离线测试替身" if offline else "Live · 阿里云百炼 + MCP",
        },
        ensure_ascii=False,
    ).replace("<", "\\u003c")
    return template.replace("__OPSPILOT_BOOT_CONFIG__", boot_config)


# endregion opspilot-web-console
