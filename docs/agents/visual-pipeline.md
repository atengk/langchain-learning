# 视觉资产流水线规范（Visual Asset Pipeline）

生成或更新 Mermaid / Markmap / draw.io 架构图、CLI 终端实跑图、或 Web / Trace / Doc Site 浏览器双模截图时查阅本文件。所有视觉资产须由 AI Agent 零人工干预全自动产出并经图像视觉自检通过。

## 1. 统一流水线入口（`scripts/visual_pipeline.py`）

全仓统一使用 `scripts/visual_pipeline.py` 产出双模 2x 无损 WebP（默认）：

```bash
# 1. CLI 终端实跑双模图（内置 redact_text 脱敏 + 极简技术文档风 + 中英 1:1 像素齐平）
uv run --with rich --with playwright --with pillow python scripts/visual_pipeline.py cli \
  --cmd "uv run lab-01-triage" --prepend-cmd \
  --title "lab-01 · 工单智能分诊" --badge "Python 3.13 · Live" \
  --out-dir docs/public/images/lab-01 --name triage-run

# 2. draw.io 单源校验与串行双模导出（默认 2x 无损 WebP；加 --format svg 可导出精简 SVG）
uv run --with rich --with playwright --with pillow python scripts/visual_pipeline.py drawio \
  docs/diagrams/lab-01/agent-arch.drawio \
  --out-dir docs/public/images/lab-01 --name agent-arch

# 3. Web / Trace / VitePress 页面双模截屏（支持 --url 或 --vitepress-route 自动拉起预览）
uv run --with rich --with playwright --with pillow python scripts/visual_pipeline.py web \
  --vitepress-route /guide/01-foundations/01-structured-agent.html --full-page \
  --out-dir docs/public/images/lab-01 --name page-preview
```

## 2. 目录隔离、命名与 `<VpImage>` 契约

- **源文件与发布产物隔离**：
  - 可编辑 `.drawio` 源文件集中存放在 `docs/diagrams/<lab>/`（纳入 Git 管控，经 `srcExclude` 排除出站点构建产物）。
  - 最终渲染产物统一输出至 `docs/public/images/<lab>/`（如 `docs/public/images/lab-01/`、`docs/public/images/capstone/`）。
- **双模文件命名**：默认全部交付 2x 无损 WebP，命名 `<slug>-light.webp` / `<slug>-dark.webp`（极简纯线框矢量场景可选 `<slug>-light.svg` / `<slug>-dark.svg`）。
- **正文统一引用方式**：使用根绝对路径调用 `<VpImage>`（组件内部自动包装 `withBase()` 适配子路径，并与自研高清灯箱去重兼容）：
  ```markdown
  <VpImage
    light="/images/lab-01/agent-arch-light.webp"
    dark="/images/lab-01/agent-arch-dark.webp"
    alt="Lab 01 工单分诊 Agent 分层架构图"
    caption="工单智能分诊 Agent 四层分层架构"
  />
  ```

## 3. 三类架构图分工与 draw.io 排版红线

| 工具 | 适用场景 | 写法与导出硬约束 |
| :--- | :--- | :--- |
| **Mermaid 12** | 节点 `<= 12` 的线性流程、LangGraph 状态机、时序图 | 使用标准 ```` ```mermaid ```` 围栏；节点含 `()`/`[]`/`:` 时用双引号包裹；避免复杂 HTML 标签（`flowchart.htmlLabels: false`） |
| **Markmap** | 课程全景路线、知识树大纲 | 使用 ```` ```markmap ```` 或 ```` ```markmap height=420px ````；底座内置 `.markmap-dark` 自动适配深色模式 |
| **draw.io** | 复杂分层架构、多智能体拓扑、双传输网络图 | 采用**左侧横向层标题栏（普通圆角容器 `container=1;pointerEvents=0` + 左侧独立横向中文标签节点）+ ≥ 50px 层间纯空白走廊**，确保竖向连线 100% 零穿字；先过 `validate.py --score`（`0 errors / 0 overlaps`），再经 `visual_pipeline.py drawio` 串行导出双模 2x 无损 WebP |

### Windows `draw.io.exe` 离线导出禁区

- 严禁在 PowerShell 裸调并发运行 `draw.io.exe`（会立即假返回并触发 Electron 单实例锁竞态），始终经 `visual_pipeline.py drawio` 内部 `subprocess.run()` 串行导出。
- 严禁对 `--theme dark` 叠加 `-t` 透明背景（边标签残留 `#121212` 黑块）；严禁采用 `--theme auto` SVG（经 `<img>` 加载无法响应 VitePress 站内主题切换）；严禁同时传 `--width` 与 `-s`。
- 节点属性与元数据中严禁混入任何密钥、内部主机或隐私信息。

## 4. CLI 终端与 Web / Trace 截图定标规范

- **CLI 视觉风格定标**：全仓统一采用**极简技术文档风（变体 B）**——扁平单行标题栏 + 右上角状态徽章（如 `Python 3.13 · Live` / `Offline Test`），紧贴 `#terminal-card` 无外留白截切以无缝融入 `<VpImage>` 边框；默认列宽 `96` 字符；内置 `@font-face size-adjust: 117.19%` 绑定 `Cascadia Mono` + `Microsoft YaHei` 实现中英 1:1 像素齐平，**禁用 `rich.export_svg()`**。
- **真实模型与脱敏口径**：教学实跑截图默认运行真实模型（`live` 模式，仅单元测试章节展示离线结果）；渲染前自动经 `langchain_learning.redaction.redact_text` 屏蔽敏感值、认证 URI 与非回环 IP。
- **Web / Trace 截图**：本地零登录 Trace 首选单进程 **Arize Phoenix（6006）**；批量页面双模截屏统一经 `visual_pipeline.py web`（内置 `vitepress-theme-appearance` 与 `arize-phoenix-theme` 双主题键注入、FastAPI Swagger UI 深色轻量适配、`--no-proxy` 代理绕过开关、`animations="disabled"` 与 Windows `taskkill /T /F` 清理），交互式排障辅以 `chrome-devtools-mcp`。
- **视觉自检完成判据**：每次生成或更新配图后，必须通过图像读取工具实查生成的亮/暗双模成品，确认无乱码、无中文错位截断、无连线穿字与边框遮挡、无敏感信息泄露。
