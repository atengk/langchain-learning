# 全自动图文与实跑截图工具链可行性调研

> **调研范围**：面向 `atengk/langchain-learning` 的「全程 AI Agent 零人工干预产出图文并茂教程」目标，在 **Windows + Python (`uv`) + VitePress Zenith 文档底座（Doc Site）** 环境下，通过官方文档、源码审查与本机实测，验证**视觉资产流水线（Visual Asset Pipeline）**四大核心模块的技术可行性、参数陷阱与交付契约。
>
> **实测基线环境**：Windows x64、`uv 0.12.7`、`Python 3.12.14 / 3.14.4`、`Node.js v22.19.0`、`rich 15.0.0`、`playwright 1.62.0`（调用系统 Chrome `158.0.8127.109` / Edge `159.0.4402.55`）、`draw.io Desktop 32.8.8`、`atengk/vitepress-zenith` 模板源码。

---

## 核心决策结论一览

| 视觉资产类别 | 推荐主方案 | 关键实测依据与避坑要点 | 产出格式与目标体积 |
| :--- | :--- | :--- | :--- |
| **1. CLI / 终端实跑成图** | **`rich` (`Console(record=True)` + `Text.from_ansi` + `export_html`) + Playwright (`channel="chrome"`/`"msedge"`, 2x DPR) + Pillow 无损 WebP** | 实测确认 `rich 15.0.0` 的 `export_svg()` 存在严重中文挤压 Bug（`textLength` 误用 `len(text)` 而非 `cell_len(text)`）且依赖外网 CDN 字体；改用 `export_html` + 自定义终端窗框 + CSS `@font-face size-adjust: 117.19%` 绑定 `Cascadia Mono` 与 `Microsoft YaHei`，实测中英/全角标点宽比 **`0.9996`**，表格与面板右边框像素级齐平。 | 双模 2x **无损 WebP**（`-light.webp` / `-dark.webp`，单张约 `60–120 KB`，较 2x PNG 省约 68% 体积且字迹零损） |
| **2. 架构图 / 原理图** | **轻量图用 Doc Site 原生 Mermaid / Markmap 代码块；复杂分层架构图用 `.drawio` 源文件 + `draw.io.exe` 离线导出** | `draw.io 32.8.8` 原生支持 `--theme light\|dark` 离线双模导出（单源 `.drawio` 无需额外 `restyle.py` 维护暗色副本），且已修复旧版 `-e` PNG 的 `IEND` 截断 Bug；**严禁**在 PowerShell 直接裸调 `& draw.io.exe`（Win32 GUI 进程会 0.02s 假返回并引发竞态），必须通过 Python `subprocess.run` 或 PowerShell `Start-Process -Wait` / 管道同步等待；**严禁**将 `--theme dark` 与 `-t`（透明背景）混用。 | 源码留存 `.drawio`；导出双模 `--optimize-svg` SVG（约 `15–30 KB`）或 2x PNG/WebP（约 `45–165 KB`） |
| **3. Web UI / Trace / Doc Site 截图** | **Playwright Python 批量脚本为主 + `chrome-devtools-mcp` 交互巡检/需登录态页面为辅** | 即使未下载 Playwright 内置 Chromium，也可零下载直接复用系统 `channel="chrome"` 或 `channel="msedge"`；针对 VitePress 需在导航前注入 `localStorage.setItem('vitepress-theme-appearance', theme)` 并显式等待 Mermaid/Markmap SVG 尺寸非零与 `document.fonts.ready`，截图启用 `animations="disabled"`；Windows 退出子服务需用 `taskkill /T /F /PID` 防孤儿进程残留。 | 双模 2x **WebP (q90)** 或 **PNG**（单张控制在 `<= 300 KB`，硬上限 `500 KB`） |
| **4. Doc Site `<VpImage>` 集成契约** | **补齐 `VpImage.vue` 的 `withBase()` 与 `transformAssetUrls` 后统一采用 `<VpImage light="..." dark="..." />`** | 源码审查 `atengk/vitepress-zenith` 发现关键隐患：`VpImage.vue` 未对 `src`/`light`/`dark` 调用 `withBase()`，且 `config.ts` 未配置 `VpImage` 的 `transformAssetUrls`。若部署到子路径（如 `/langchain-learning/`），裸传 `/images/...` 或 `./assets/...` 均会导致生产环境 404，必须在初始化 Doc Site 时一并修复。 | 统一命名 `<chapter>-<slug>-{light\|dark}.<ext>`，接入 Zenith 自研高清交互灯箱 |

---

## 一、CLI / 终端实跑自动成图

### 1.1 主流方案横向对比

针对「零人工干预捕获真实实验单元（Lab）Python 运行结果并生成高颜值双模终端图」，调研对比了 5 类主流技术路线：

| 方案 | 底层引擎 | 中文/CJK 渲染与等宽对齐 | ANSI TrueColor / Rich 还原 | Windows 零人工自动化体验 | 封装复杂度与结论 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`rich` `export_html` + Playwright (推荐)** | Python `rich` + 系统 Chrome/Edge 无头渲染 | **极佳**：借助 CSS `@font-face size-adjust` 实现 `Cascadia Mono` + `Microsoft YaHei` 精确 2:1 网格对齐（实测 `0.9996`），零乱码、零锯齿 | **100% 还原**：原生支持 `Console(record=True)` 及 `Text.from_ansi()` 捕获任意子进程真实 ANSI 转义输出 | **极佳**：`uv run --with rich --with playwright --with pillow` 开箱即用，复用系统 Chrome/Edge 零下载，双模出图约 `1–2s` | **低**（~120 行纯 Python 封装统一服务于所有 Lab）→ **首选方案** |
| **`rich` `export_svg` 直接导出或转 PNG** | `rich` 矢量网格 + 浏览器/SVG 光栅化 | **不可用（实测翻车）**：`rich 15.0.0` 源码存在 `textLength=char_width * len(text)` 缺陷，导致所有中文被压缩为半宽严重重叠 | 还原较好，但默认内置外链 `cdnjs` Fira Code 字体，离线或弱网下易超时 | 差：默认 `<svg>` 缺少显式 `width`/`height`，嵌入 `inline-block` 容器会塌陷为 `0×0`；且内置窗框边框写死浅白描边不利于浅色主题 | 中（需魔改 Rich 内部逻辑）→ **不推荐** |
| **Charmbracelet `freeze`** | Go CLI + 字体/SVG/Chromium 渲染 | 较好（需显式指定 `--font.family` 或 `--font.file` 嵌入 CJK 等宽字体如 Sarasa Mono SC），默认字体易缺字或错位 | 支持 `--execute` 捕获 ANSI 与终端样式 | 一般：需额外安装外部二进制 `freeze.exe` 及第三方 CJK 等宽字体；缺乏对双模批量渲染和统一 Python 工具链的原生融合 | 中（多工具链运维成本）→ **备选** |
| **Homeport `termshot` / `silicon`** | Go 2D 绘图 / Rust `fontdue` | 较弱：`termshot` 在 Windows 非 PTY 环境下捕获受限，CJK 宽字符与盒绘字符易错位；`silicon` 面向静态代码而非实时 ANSI 终端流 | `termshot` 支持 ANSI；`silicon` 仅面向源码语法高亮 | 一般：需引入非 Python 二进制依赖与外部字体 | 中 → **不推荐** |
| **Charmbracelet `vhs` + `ttyd` + `ffmpeg`** | PTY + 浏览器录屏转 GIF/MP4/PNG | 依赖系统终端字体，动态交互演示强 | 支持真实交互录屏 | **较差**：Windows 原生需额外部署 `ttyd` + `ffmpeg`，且官方 Issue 存在原生 Windows 无头进程挂起残留问题（通常需退回 WSL2） | 高 → **仅用于少数需要动图演示的 Capstone 场景，不用于常规静态图** |

> **关于 Python 本地 SVG 光栅化库补充说明**：在 Windows 上 `cairosvg` 强依赖系统 GTK3/Cairo C-Runtime（`libcairo-2.dll`），直接 `uv add cairosvg` 会抛出 `OSError: no library called "cairo" was found`；Rust 绑定的 `resvg-py` 虽提供 Windows 预编译 Wheel，但无法解决 Rich `export_svg` 上游本身的中文 `textLength` 挤压缺陷，也无法直接渲染 HTML/CSS 终端卡片。因此**统一采用 Playwright（复用系统 Chrome/Edge）**既彻底绕开 C DLL 依赖，又能同时承接 CLI 成图与 Web UI 截图。

### 1.2 一手源码与本机实测证据

#### 发现 1：`rich 15.0.0` `Console.export_svg()` 的中文挤压 Bug（源码级定位）

直接核查本地 `rich 15.0.0` 中 `rich.console.Console.export_svg` 实现源码，定位到两处硬伤：

1. **核心缺陷——背景宽与文字宽计算不一致**：
   - 计算背景 `<rect>` 时，源码正确使用了东亚字符显示宽度：`text_length = cell_len(text)`（每个汉字占 2 格），`width = char_width * text_length`。
   - 生成 `<text>` 时，源码却误写为 **`textLength=char_width * len(text)`**（Python 字符串长度，每个汉字仅计 1！）。导致浏览器按 SVG 规范将 N 个汉字（本应占 2N 格）强行压缩进 N 格宽度内，造成所有中文字符叠压糊成一团，并在字符串尾部留下大段空白。
2. **离线与排版缺陷**：
   - `CONSOLE_SVG_FORMAT` 默认硬编码 `@font-face` 指向 `https://cdnjs.cloudflare.com/ajax/libs/firacode/6.2.0/...`，离线或跨境网络抖动时阻塞渲染；
   - 根 `<svg>` 仅含 `viewBox` 而无显式 `width`/`height`，在 `inline-block` 包装容器下会塌陷导致 Playwright `locator.screenshot()` 等待元素可见直至 30s 超时。

#### 发现 2：Windows 浏览器中文字体 2:1 严格等宽对齐实测

即使改用 `Console.export_html(inline_styles=True)` 避开了 SVG `textLength` Bug，普通中英混排字体栈在 Chromium 中依然存在**表格/面板右边框参差锯齿**问题。本机通过 Playwright（Chrome 158，字号 `14px`，测量 16 单元格宽度：8 个汉字 vs 16 个 ASCII 字母 vs 16 个盒绘符号 vs 8 个全角中文标点）实测得到如下精确像素指标：

| CSS 字体方案 | 8 汉字 (`16 cell`) | 16 ASCII (`16 cell`) | 16 盒绘符号 (`┌─┐`) | 8 全角标点 (`（），。：；！？`) | `cn/en` 宽比 | `punct/en` 宽比 | 实测视觉表现 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| `'Cascadia Mono', 'Microsoft YaHei'`（常规写法） | `112.00px` | `131.25px` | `131.25px` | `112.00px` | `0.8533` | `0.8533` | **严重锯齿**：含汉字越多的行右边框越往左缩 |
| `Consolas, 'Microsoft YaHei'` | `112.00px` | `123.16px` | `123.16px` | `112.00px` | `0.9094` | `0.9094` | 轻微锯齿，且 `Consolas` 竖线 `│` 存在行间断口 |
| `NSimSun, SimSun`（新宋体为主字体） | `112.00px` | `112.00px` | **`224.00px`** | `112.00px` | `1.0000` | `1.0000` | **表格崩溃**：新宋体将东亚模糊宽度盒绘字符按 2 倍宽渲染，整图宽度暴涨至 `2324px` |
| `'Cascadia Mono'` + `Noto Sans SC` (`size-adjust: 117.19%`) | `131.20px` | `131.25px` | `131.25px` | `98.41px` | `0.9996` | **`0.7498`** | 汉字齐平，但含中文标点的行仍缩进（`Noto Sans SC` 标点为比例宽） |
| **`'Cascadia Mono'` + `Microsoft YaHei` (`size-adjust: 117.19%`)（推荐）** | **`131.20px`** | **`131.25px`** | **`131.25px`** | **`131.20px`** | **`0.9996`** | **`0.9996`** | **像素级完美齐平**：零第三方字体安装、盒绘线无缝衔接、中英与全角标点全列笔直对齐 |

> **原理说明**：Windows 10/11 预装的 `Cascadia Mono` 单字符宽为 `0.5859em`（两格 `1.1719em`），且其盒绘字符 `┌─┬─┐│└─┴─┘` 在 `line-height: 1.5` 下依然上下无缝闭合；Windows 预装的 `Microsoft YaHei` 汉字与全角标点均为严格 `1.00em`。利用现代 Chromium 原生支持的 CSS Fonts Level 5 `@font-face` `size-adjust: 117.19%` 声明，可将中文字体精准放大至与两格 `Cascadia Mono` 误差 `< 0.04%`，彻底免除安装第三方字体（如 Sarasa Mono SC / Maple Mono CN）的前置门槛。若在 Linux CI（无 Windows 字体）运行，则可安装 `fonts-sarasa-gothic` 或 `Noto Sans Mono CJK SC` 作为跨平台回退栈。

#### 发现 3：CLI 终端图的无损 WebP 体积优势（反直觉实测）

对本机渲染的 2x Retina 终端图（`1398 × 1026 px`）使用 Pillow 进行格式对比实测：

| 文件（2x DPR, `1398×1026px`） | 原始 PNG | 无损 WebP (`lossless=True, method=6`) | 有损 WebP (`quality=90, method=6`) |
| :--- | ---: | ---: | ---: |
| 深色终端卡片 (`dark`) | `246.9 KB` | **`77.0 KB`（31.2%）** | `128.4 KB`（52.0%，且彩色小字易产生色度模糊） |
| 浅色终端卡片 (`light`) | `249.3 KB` | **`81.6 KB`（32.7%）** | `133.6 KB`（53.6%） |

**结论**：对于纯色背景 + 锐利文字的终端输出图，**无损 WebP 体积仅为 PNG 的约 1/3，甚至比 q90 有损 WebP 还小 40%**，同时 100% 保留像素级清晰度，是 CLI 视觉资产的绝对最优格式。

### 1.3 推荐标准封装流水线（零侵入捕获真实实验单元）

视觉资产流水线中的终端成图器应支持「零侵入执行任意实验单元命令并自动产出双模图」：

1. **真实子进程运行**：通过 `subprocess.run(..., env={**os.environ, "FORCE_COLOR": "1", "CLICOLOR_FORCE": "1", "RICH_FORCE_TERMINAL": "1", "PYTHONUTF8": "1", "COLUMNS": "88"})` 捕获带真实 ANSI 色彩的 `stdout`/`stderr`，并经由安全脱敏过滤器（正则抹除潜在 API Key / 私有 IP / 本机绝对路径）清洗。
2. **双模 HTML 导出**：通过 `rich.console.Console(record=True, width=88, force_terminal=True)` 载入命令提示行与 `rich.text.Text.from_ansi(cleaned_output)`，分别使用对齐 VitePress Zenith 色值的 `ZENITH_LIGHT`（底色 `#f8fafc`）与 `ZENITH_DARK`（底色 `#181820`）调用 `export_html(inline_styles=True, code_format="{code}")`。
3. **无头 2x 渲染与无损 WebP 落盘**：套用内置 macOS 风格极简终端窗框 HTML 模板（注入上述 `Cascadia Mono` + `ZenithCJK-YaHei` `@font-face size-adjust: 117.19%`），通过 Playwright 浏览器发现链（内置 Chromium → `channel="chrome"` → `channel="msedge"`）以 `device_scale_factor=2` 截取 `#terminal-card` 元素（`omit_background=True`），经 Pillow 转存为 `lossless=True, method=6` 的 `-light.webp` 与 `-dark.webp`。

```css
/* 核心 2:1 中英严格等宽 CSS 声明（零第三方字体依赖，Windows Chrome/Edge 实测 0.9996 对齐） */
@font-face {
  font-family: "ZenithCJK-YaHei";
  src: local("Microsoft YaHei");
  size-adjust: 117.19%;
  ascent-override: 88%;
  descent-override: 22%;
  line-gap-override: 0%;
}

pre {
  font-family: "Cascadia Mono", "ZenithCJK-YaHei", "Sarasa Mono SC", monospace;
  font-size: 14px;
  line-height: 1.5;
  font-variant-ligatures: none;
  font-variant-east-asian: full-width;
  white-space: pre;
}
```

---

## 二、draw.io 桌面端 CLI 离线自动化导出

### 2.1 本机实测数据（`draw.io Desktop 32.8.8` + `drawio-skill`）

在隔离临时目录构造含中文标签、泳道容器、圆柱数据库节点与多条正交连线的未压缩 `.drawio` 架构图（6 节点、5 连线），实测 `drawio-skill` 校验链与 `draw.io.exe` 离线导出矩阵：

| 验证项 | 命令行关键参数 | 返回码 / 耗时 | 产物尺寸与体积 | 关键核验结论 |
| :--- | :--- | :--- | :--- | :--- |
| **结构化静态校验** | `validate.py <src>.drawio --score` | `rc=0` / `0.35s` | `0 errors, 0 warnings, score=0` | 离线纯 Python stdlib，可作为 Agent 每次生成 `.drawio` 后的第一道硬门禁 |
| **草稿 PNG（供视觉自检）** | `-x -f png --width 2000 -b 16`（不带 `-e`） | `rc=0` / `4.43s` | `2000×699px`, `173.8 KB` | `valid_IEND=True`，无内嵌 XML，尺寸控制在视觉模型安全上限（`<= 2576px`）内 |
| **原生浅色 2x 嵌入式 PNG** | `-x -f png -e -s 2 -b 16 --theme light` | `rc=0` / `5.47s` | `1849×669px`, `165.5 KB` | `valid_IEND=True`，含内嵌 XML 元数据；中文清晰，白底配色干净 |
| **原生深色 2x 嵌入式 PNG** | `-x -f png -e -s 2 -b 16 --theme dark` | `rc=0` / `11.93s` | `1849×669px`, `165.1 KB` | **强烈推荐**：32.8.8 原生将浅色节点与边标签背景自动映射为低眩光暗色系（`#121212`），单份 `.drawio` 直出双模 |
| **原生深色 + 透明背景 PNG** | `-x -f png -e -s 2 -b 16 -t --theme dark` | `rc=0` / `9.76s` | `1849×669px`, `160.5 KB` | **避坑（禁组合）**：画布透明但边标签仍保留 `#121212` 深色底块，在浅色预览或非纯黑暗色页上呈难看黑块且白箭线隐身 |
| **`restyle.py --preset dark` 导出** | 先 `restyle.py --preset dark`，再 `-x -f png -e -s 2 -b 16` | `0.24s + 6.04s` | `1849×669px`, `164.1 KB` | 可用，但预设将边标签设为 `labelBackgroundColor=none`，导致横穿文字的连线直接穿过标签（如 `Query` 被横线划穿），且配色偏高饱和，观感不如原生 `--theme dark` |
| **`--width` 与 `-s` 混用测试** | `-x -f png --width 1600 -s 2 -b 16` | `rc=0` / `9.13s` | `1600×563px`, `145.0 KB` | `-s 2` 被静默覆盖失效，印证 `drawio-skill`「绝不同时传递 `--width` 与 `-s`」规范 |
| **普通嵌入式 SVG** | `-x -f svg -e --embed-svg-images -b 16 --theme light\|dark\|auto` | `rc=0` / `3–43s` | `177.5–185.9 KB` | 默认包含 11 个 `<switch>` Base64 PNG 回退图块（面向 Word/Inkscape），体积暴涨 **10 倍**；未传 `--disable-update` 首次可能触发静默更新检查拖慢至 43s |
| **精简嵌入式 SVG（推荐 SVG 参数）** | `-x -f svg -e --embed-svg-images --optimize-svg --disable-update -b 16 --theme light\|dark` | `rc=0` / `3.10–6.14s` | **`16.0 KB` (light) / `16.6 KB` (dark)** | **体积骤降 90.5%**！去除浏览器不需要的 `<switch>` Base64 冗余，仍完整保留 `content="<mxfile...>"` 可编辑源 XML 与中文标签 |
| **`repair_png.py` 校验** | `repair_png.py <file>.drawio.png` | `rc=0` / `0.07s` | 幂等无修改 | `draw.io 32.8.8` 已在上游修复 `-e` PNG 尾部 8 字节 `IEND` 截断缺陷（`tail=...0000000049454e44ae426082`）；保留该脚本作 0.07s 幂等兜底仍可兼容旧版客户端 |

### 2.2 Windows 自动化导出五大关键坑点

1. **PowerShell 裸调 `& draw.io.exe` 异步假返回与进程竞态（最高危坑点）**：
   - `draw.io.exe` 是 Win32 GUI 子系统可执行文件。本机实测在 PowerShell 中直接执行 `& "$env:ProgramFiles\draw.io\draw.io.exe" -x ...`，命令会在 **`0.02s`** 内立刻返回而实际导出尚未开始；若脚本紧接着连续执行第二次导出，Electron 单实例锁还会导致两次导出互相冲突、最终**两个目标文件全部生成失败**。
   - **正确做法**：
     - **首选在 Python 流水线脚本中用 `subprocess.run([...], check=True)` 调用**（Windows API 自动阻塞等待子进程退出，且始终顺序串行执行，不并发启动多个 `draw.io.exe`）；
     - 若必须在 PowerShell 中调用，必须加 `-Wait`（`Start-Process -FilePath "$env:ProgramFiles\draw.io\draw.io.exe" -ArgumentList @(...) -Wait -NoNewWindow -PassThru`）或接输出管道（`& ... 2>&1 | Out-String`），实测均稳定同步阻塞 `3–6s` 并返回正确退出码。
2. **`--theme auto` 单 SVG 在 VitePress 下的主题脱节陷阱**：
   - 实测检查 `draw.io 32.8.8` 生成的 `--theme auto` SVG 源码，其采用 CSS `color-scheme: light dark` 与 `light-dark(#dae8fc, #1d293b)` 实现自适应。
   - 然而在 HTML 中通过 `<img src="...svg">` 加载时，SVG 处于独立渲染上下文，仅响应操作系统 `prefers-color-scheme`，**无法感知 VitePress 点击右上角切换 `<html class="dark">` 带来的站点主题变化**！
   - **正确做法**：始终从同一份 `.drawio` 分别导出 **`--theme light`** 与 **`--theme dark`** 两份静态产物，交由 `<VpImage light="..." dark="..." />` 控制显隐切换，确保无论系统主题如何、点击站内暗黑开关都能 100% 同步。
3. **SVG vs 2x WebP/PNG 的跨平台字体取舍**：
   - `--optimize-svg` 导出仅 `~16 KB` 且支持无损放大，但其 `<foreignObject>` 内文字依赖浏览者本机字体（未嵌入中文字体子集，Windows 上用 `Microsoft YaHei` 绘制的文字在 macOS/Linux 上会回退为 PingFang SC / Noto Sans CJK，紧框场景存在轻微换行偏差）；
   - **工程建议**：
     - 仓库固定留存未压缩 `.drawio` 源文件（可版本 Diff、可用 `validate.py` 自动化 Lint）；
     - 交付给文档底座的渲染图**优先输出双模 2x PNG（或由 Pillow 转为有损 q90 / 无损 WebP，`45–113 KB`）**以保证 Windows/macOS/Linux/移动端 100% 像素级一致，同时完全兼容 Zenith 灯箱的剪贴板一键复制 PNG；仅在需要极小体积且所有节点均预留充足留白（宽度余量 ≥ 20%）的纯线框图上采用 `--optimize-svg` 双模 SVG。
4. **始终携带 `--disable-update`**：防止离线或受限网络下 Electron 启动时触发自动更新检测造成单次导出耗时从 `3s` 飙升至 `40s+`。
5. **严禁混合 `--width` 与 `-s`，且深色 PNG 严禁携带 `-t`**：草稿自检用 `--width 2000`（不带 `-e`），正式双模导出统一用 `-s 2 -b 16 --theme light|dark`。

### 2.3 标准调用命令样例

```powershell
# PowerShell 同步导出双模 2x 嵌入式 PNG（务必加管道或 Start-Process -Wait，且顺序执行）
$drawio = "$env:ProgramFiles\draw.io\draw.io.exe"

& $drawio -x -f png -e -s 2 -b 16 --theme light --disable-update `
  -o ".\rag-agent-light.drawio.png" ".\rag-agent.drawio" 2>&1 | Out-String

& $drawio -x -f png -e -s 2 -b 16 --theme dark --disable-update `
  -o ".\rag-agent-dark.drawio.png" ".\rag-agent.drawio" 2>&1 | Out-String
```

```python
# Python 流水线推荐调用（同步阻塞、跨脚本可复用）
import subprocess
from pathlib import Path

def export_drawio_dual(drawio_exe: str, src: Path, out_dir: Path, fmt: str = "png") -> tuple[Path, Path]:
    outputs = []
    for theme in ("light", "dark"):
        dst = out_dir / f"{src.stem}-{theme}.{fmt}"
        cmd = [drawio_exe, "-x", "-f", fmt, "-e", "-b", "16", "--theme", theme, "--disable-update"]
        if fmt == "png":
            cmd += ["-s", "2"]
        elif fmt == "svg":
            cmd += ["--embed-svg-images", "--optimize-svg"]
        cmd += ["-o", str(dst), str(src)]
        subprocess.run(cmd, check=True, capture_output=True, text=True, encoding="utf-8")
        outputs.append(dst)
    return outputs[0], outputs[1]
```

### 2.4 Mermaid、Markmap 与 draw.io 职责边界矩阵

结合 `atengk/vitepress-zenith` 已内置的 GitHub Primer 规范 `<Mermaid>` 组件（`look: 'classic'`, `htmlLabels: false`, 自动跟随 `isDark` 切换 `neutral`/`dark` 并支持全屏缩放）与 `<Markmap>` 交互式思维导图组件，三者应严格分工、避免重叠：

| 维度 | Mermaid（文档内联代码块） | Markmap（文档内联代码块） | draw.io（`.drawio` 源码 + CLI 离线导出双模图） |
| :--- | :--- | :--- | :--- |
| **最佳适用场景** | 节点数 `<= 12` 的线性流程、LangGraph 状态机拓扑（可直接由 `graph.get_graph().draw_mermaid()` 生成）、API 时序图（Sequence）、短状态流转 | 章节知识地图、技术栈选型树、API 概念层级、学习路径全景大纲（Markdown 标题树直接渲染） | 复杂分层架构全景图、多泳道协同图（Agent + MCP + RAG + 存储层）、跨容器数据流/部署架构、需要精确视觉层次与图标语义的核心原理图 |
| **深浅色适配** | 原生自动随 `isDark` 重绘，零静态图片 | 原生自动随主题适配，支持节点折叠/缩放 | 单 `.drawio` 源通过 `--theme light\|dark` 批量产出双模图，挂载至 `<VpImage>` |
| **维护成本与 Diff 友好度** | 极低，纯文本直接随 Markdown 评审 | 极低，纯 Markdown 列表 | 中等，保留未压缩 `.drawio` XML 接受 `validate.py` 门禁与 Git 评审 |
| **不适用红线** | 超过 15 个节点或含多层嵌套泳道（自动布局极易连线缠绕、字体缩小） | 非树状网状拓扑、需要双向箭头/时序关系的场景 | 3–5 步简单流程或纯层级大纲（杀鸡用牛刀，徒增二进制资产体积） |

---

## 三、浏览器与 Web UI 实跑自动截图

### 3.1 Playwright 自动化脚本 vs `chrome-devtools-mcp` 职责分工

| 能力维度 | Playwright Python 脚本（视觉资产流水线主力） | `chrome-devtools-mcp`（Agent 交互式巡检/辅助） |
| :--- | :--- | :--- |
| **浏览器来源** | 支持 3 级发现链：内置 Chromium → `channel="chrome"`（实测可用）→ `channel="msedge"`（实测可用），**无需额外下载 200MB 浏览器内核** | 直接连接宿主受管 Chrome/DevTools 会话 |
| **2x 高分屏与双模切换** | `new_context(viewport={"width": 1280, "height": 720}, device_scale_factor=2, color_scheme=theme)` + `add_init_script(...)` | `emulate(viewport="1280x720x2", colorScheme="dark"\|"light", prefersReducedMotion="reduce")` + `navigate_page(initScript=...)` |
| **截图与动画冻结** | 原生 `animations="disabled"`（直接快进有限动画、冻结无限动画）+ 精准 Locator 裁切 | `take_screenshot(format="png"\|"webp", fullPage, uid, filePath)` + `evaluate_script(waitForStableDom=true)` |
| **最佳定位** | **批量、可重复、版本受控的教程资产生产**：自动拉起本地服务 → 跑通场景 → 切双模 → 2x 截图 → 压缩入库 → 清理进程 | **交互式验收与登录态页面取证**：检查 Doc Site 控制台/网络报错、在已登录浏览器会话中对云端页面（如 LangSmith）进行按需截图 |

### 3.2 四类目标 Web 应用的自动化启动与截图策略

1. **VitePress 文档底座（Doc Site）页面预览图**
   - 启动方式：优先对静态产物执行 `pnpm docs:preview --port <free_port> --strictPort`（比 `docs:dev` 无 HMR 重载抖动、启动与渲染更稳定）。
   - 双模切换要点：VitePress 在首屏内联脚本中优先读取 `localStorage.getItem('vitepress-theme-appearance')` 并设置 `<html class="dark">`，单纯靠 `color_scheme` 在站点设定默认暗色或缓存残留时会失效。实测验证通过 `context.add_init_script("localStorage.setItem('vitepress-theme-appearance', theme)")` 搭配 `color_scheme=theme` 可 100% 稳定切换（单页渲染截图耗时约 `0.95–1.13s`）。
   - 等待稳定门禁：核查 `atengk/vitepress-zenith` 的 `Mermaid.vue` 与 `Markmap.vue` 源码可知，两者均为客户端动态 `import()` 异步渲染，且 `Markmap` 带有 `duration: 300` 的 D3 过渡动画；同时 `custom.css` 中首页 Hero 存在无限循环 `hero-logo-float` 动画。因此必须按序执行：
     1. `page.goto(url, wait_until="networkidle")`
     2. `page.evaluate("() => document.fonts.ready")`
     3. 等待所有 `.mermaid-wrapper svg` 与 `.markmap-wrapper svg g` 挂载且 `getBoundingClientRect().width > 0`，并等待加载骨架消失 + `400ms` 动画落稳
     4. 截图显式传入 `animations="disabled"`。
2. **开源可观测性 Trace 面板（Arize Phoenix / Langfuse）**
   - **Arize Phoenix（最推荐用于全自动零人工教程）**：纯 Python 单进程（`uv run --with arize-phoenix phoenix serve`，默认端口 `6006`），**零注册、零登录、零外部账号**，实验单元通过 OpenTelemetry / OpenInference 写入本地 SQLite 后即可由 Playwright 直接打开 `http://127.0.0.1:6006` 截图完整 Agent Span 树与 Token 耗时。
   - **Langfuse Self-Hosted**：通过 Docker Compose 部署（默认端口 `3000`），适合高级 Capstone 章节；若需自动化截图，须在脚本中通过环境变量预设本地测试账号登录并持久化 `storage_state`，切勿把真实凭据写入仓库。
3. **实验单元自建 Web Agent 演示页（FastAPI + 前端 / Streamlit / Chainlit / Gradio）**
   - 采用固定测试 Prompt + 模型工厂（Model Factory）录制/确定性响应（或真实低温度单次实跑），通过脚本自动填写输入框、提交并等待流式输出结束标识（如停止按钮消失或 `data-status="done"`），再分别截取浅/暗双模。
   - 主题参数差异：Gradio 支持 URL 查询参数 `?__theme=light` / `?__theme=dark`；Streamlit 可通过配置项或 `localStorage` 切换；自研 Web UI 建议原生同时响应 `prefers-color-scheme` 与 `?theme=light|dark` 查询参数，极大简化自动化。
4. **LangGraph Studio 的关键风险与替代方案**
   - 依据 LangGraph 官方文档，`langgraph dev` 仅在本地 `http://127.0.0.1:2024` 启动 Agent API Server（含 `/docs` Swagger 页），而 **LangGraph Studio 前端界面托管在云端 `https://smith.langchain.com/studio/?baseUrl=http://127.0.0.1:2024`**。
   - **全自动零人工风险**：该架构在无头浏览器中容易遭遇三类阻断——① 云端账号登录态校验；② Chromium 混合内容 / Private Network Access（HTTPS 页面访问 `http://127.0.0.1`）拦截（需额外开启 `--tunnel`）；③ 外网波动导致 CI/AFK 失败。
   - **务实策略**：
     - 静态图结构展示：直接用 `graph.get_graph().draw_mermaid()` 嵌入 Doc Site 原生 `<Mermaid>`，100% 离线确定；
     - 本地可交互 Agent 调试面板截图：优先面向本地零登录 UI（FastAPI `/docs`、自建轻量 Web Chat UI、Arize Phoenix `6006`）；
     - 确需展示官方 LangGraph Studio 界面时，标记为**人工或已登录 `chrome-devtools-mcp` 会话按需采集**，不作为 AFK 流水线的阻塞依赖。

### 3.3 Windows 本地服务生命周期与防坑清单

| 常见坑点 | 根因 | 工程级防御策略 |
| :--- | :--- | :--- |
| **孤儿进程占用端口** | Windows 上对 `pnpm` / `uv` 启动的子进程调用 `Popen.terminate()` 仅杀掉外层包装壳，底层 `node.exe` / `uvicorn.exe` 继续驻留占用端口 | 始终动态申请空闲端口（`socket.bind(('127.0.0.1', 0))`），并在 `finally` 中执行 `taskkill /T /F /PID <pid>` 清理整棵进程树 |
| **过早截图拍到白屏/Loading** | `networkidle` 无法感知前端异步微任务、WebFont 加载、Mermaid/Markmap 动态挂载 | 采用「HTTP 健康检查就绪 → `networkidle` → `document.fonts.ready` → 目标业务选择器可见 + 宽高非零断言」四段门禁 |
| **滚动条与视口抖动** | Windows 默认经典滚动条占 17px 宽度且浅/暗样式不统一 | 注入样式隐藏或统一细滚动条（`scrollbar-width: thin`），固定桌面标准视口 `1280×720` 或 `1440×900` + `device_scale_factor=2` |
| **敏感信息误入公网截图** | 页面右上角头像、本地路径提示、`.env` 中的真实 Base URL 或 API Key 回显 | 截图前由脚本对配置注入脱敏占位值，并对截图执行视觉复核；严禁在含个人真实凭据的已登录面板直接截全屏入库 |

---

## 四、VitePress Zenith 视觉产物契约

### 4.1 源码级关键发现：`<VpImage>` 路径与 PWA 缓存边界

逐行审查 `atengk/vitepress-zenith` 模板仓库的核心源码（`docs/.vitepress/theme/components/VpImage.vue`、`VpImageLightbox.vue`、`useImageLightbox.ts`、`styles/custom.css`、`docs/.vitepress/config.ts` 及 ADR-0009 / ADR-0015），核实以下一手运行机制与**必须前置修复的隐患**：

1. **已具备的优秀机制**：
   - **纯 CSS 零闪烁双模切换**：`<VpImage light="..." dark="..." />` 渲染两张带 `.light-only` / `.dark-only` 与 `loading="lazy"` 的 `<img>`，经全局 `custom.css`（`html:not(.dark) .dark-only, html.dark .light-only { display: none !important; }`）实现零 JS 闪烁切换。
   - **自研高清交互灯箱完美协同**：`useImageLightbox.ts` 中的 `isEligibleLightboxImage()` 自动跳过 `display: none` 的非当前主题图及 `< 40px` / 双边 `< 64px` 的微型图，并监听 `isDark.value` 刷新可缩放标记；`VpImageLightbox.vue` 的 `convertToPngBlob()` 支持自动将非 PNG 图片（如 **WebP**）通过 `<canvas>` 转为 `image/png` 写入剪贴板，完全兼容 WebP 格式交付！
2. **源码审查发现的 2 个高危隐患（初始化 Doc Site 时必改）**：
   - **隐患 A——子路径部署 404（缺失 `withBase` 与 `transformAssetUrls`）**：
     - `VpImage.vue` 直接写 `<img :src="light" />`，**未调用 VitePress 官方 `withBase()`**；同时 `config.ts` 未在 `vue.template.compilerOptions.transformAssetUrls` 中注册 `VpImage: ['src', 'light', 'dark']`。
     - 后果：当项目部署到 GitHub Pages 子路径 `base: '/langchain-learning/'` 时：
       - 传入 `docs/public/` 路径（如 `light="/images/lab01-cli-light.webp"`）不会自动拼接 `/langchain-learning` 前缀 → **线上 404 裂图**；
       - 传入相对路径（如 `light="./assets/lab01-cli-light.webp"`）不会被 Vite 打包解析为带 Hash 的构建 URL → **构建后 404 裂图**。
     - **推荐修复（Doc Site 初始化阶段即刻落地）**：
       1. 在 `VpImage.vue` 中引入 `withBase`（来自 `'vitepress'`），对以 `/` 开头的非外链路径自动包装 `withBase(path)`（外部 `http(s)://` 及 Vite 打包后的相对资源原样透传）；
       2. 在 `docs/.vitepress/config.ts` 中显式配置 `vue: { template: { transformAssetUrls: { img: ['src'], video: ['src', 'poster'], source: ['src'], VpImage: ['src', 'light', 'dark'] } } }`，从而同时支持相对路径与 `public/` 路径！
   - **隐患 B——PWA Workbox 预缓存 2MB 上限与 WebP 缓存策略**：
     - `config.ts` 中 `pwa.workbox.globPatterns` 为 `['**/*.{css,js,html,svg,png,ico,txt,woff2}']`：
       - 一方面，若仓库内单张 `.png` 或 `.svg` 超过 Workbox 默认 `maximumFileSizeToCacheInBytes`（`2 MiB`），`vitepress build` 将直接报错失败；
       - 另一方面，`.webp` 默认不在 `globPatterns` 预缓存清单中，但会被 `runtimeCaching` 的 `request.destination === 'image'`（`CacheFirst`，上限 100 张 / 60 天）按需缓存——这**反而最适合教程站**：既避免首访下载全站上百张实验截图，又保障已读章节离线秒开！

### 4.2 视觉产物目录组织、命名规范与体积预算

#### 目录组织建议

```text
docs/
├── public/
│   └── images/                      # 仅放全站复用资产（logo、OG 封面、站点级架构图）
├── chapters/                        # 各教程章节目录
│   └── 03-rag-agent/
│       ├── index.md
│       └── assets/                  # 章节专属视觉资产（就近内聚、随章节增删不留孤儿文件）
│           ├── src/                 # 可编辑源图（.drawio 未压缩 XML）
│           │   └── ch03-rag-arch.drawio
│           ├── ch03-rag-arch-light.webp
│           ├── ch03-rag-arch-dark.webp
│           ├── ch03-cli-run-light.webp
│           ├── ch03-cli-run-dark.webp
│           ├── ch03-phoenix-trace-light.webp
│           └── ch03-phoenix-trace-dark.webp
scripts/
└── visual_pipeline/                 # 统一视觉资产流水线工具包（CLI成图 / draw.io导出 / WebUI截图 / 契约校验）
```

> **为何推荐「章节就近 `./assets/` + 修复 `transformAssetUrls`」为主**：
> 1. AI Agent 编写或重构某个实验单元（Lab）章节时，文档与图片位于同一目录上下文内，绝不会出现散落在 `docs/public/` 中难以清理的僵尸图片；
> 2. 经 Vite 静态资源管线自动计算内容 Hash，彻底杜绝 CDN / 浏览器旧缓存；
> 3. GitHub 网页端直接预览 Markdown 时，相对路径图片亦可正常定位。

#### 命名规范

统一遵循 **`<scope>-<topic>-<type>-<theme>.<ext>`**（全小写 kebab-case，禁止中文与空格）：

- `<scope>`：章节或实验单元编号，如 `ch01`、`lab03`、`cap01`
- `<topic>`：核心业务主题短词，如 `rag-arch`、`tool-calling`、`hitl-approval`
- `<type>`：资产类型标签（可选但推荐），如 `cli`（终端实跑）、`ui`（Web 界面）、`trace`（观测面板）、`arch`（架构图）
- `<theme>`：双模后缀严格固定为 `-light` 与 `-dark`（必须成对出现，供 CI 契约脚本校验成对完整性）
- 示例：`lab03-rag-cli-light.webp` / `lab03-rag-cli-dark.webp`

#### 分辨率与体积预算（Hard Gate）

| 资产类型 | 推荐导出格式 | 逻辑宽度 × 物理分辨率（2x DPR） | 单张理想体积 | 单张硬上限（CI 拦截） | `<VpImage>` 推荐 `width` |
| :--- | :--- | :--- | ---: | ---: | :--- |
| **CLI 终端实跑图** | **无损 WebP** (`lossless=True`) | 宽度 `84–96 cols` → 物理宽 `1300–1600px` | `<= 150 KB` | `300 KB` | `100%`（或 `760px`） |
| **draw.io 架构图** | **2x 无损/q90 WebP**（或 `--optimize-svg` SVG） | `-s 2` → 物理宽 `1400–2000px`（`<= 2400px`） | `<= 150 KB`（SVG `<= 50 KB`） | `400 KB` | `100%`（轻量图 `640px`） |
| **Web UI / Trace 截图** | **有损 WebP (q90)** 或 **PNG** | 视口 `1280×720` @ 2x → `2560×1440px`（局部裁切更佳） | `<= 250 KB` | `500 KB` | `100%` |
| **全站单图红线** | 任何格式 | 双边均须 `>= 64px`（满足 Zenith 灯箱资格） | — | **`<= 500 KB`**（严禁逼近 Workbox `2 MB` 限制） | — |

#### `<VpImage>` 标准写作契约

```html
<VpImage
  light="./assets/lab03-rag-cli-light.webp"
  dark="./assets/lab03-rag-cli-dark.webp"
  alt="Lab 03 RAG Agent 终端实跑输出：展示检索、重排、工具调用与最终回答"
  caption="图 3-1：Lab 03 终端实跑轨迹（支持点击进入高清灯箱 1:1 缩放查看）"
  width="100%"
/>
```

- **`light` 与 `dark` 成对必填**：凡是双模资产禁止仅传 `src`；
- **`alt` 必填且具描述性**：兼顾无障碍与图注回退；
- **`caption` 统一采用「图 X-Y：<核心说明>」**：Zenith 灯箱顶部胶囊会自动读取 `<figcaption>` 作为预览标题；
- **自动化契约校验门禁**：在视觉资产流水线末尾增加轻量校验步骤——检查每个 `-light` 均有同名 `-dark`、单图体积 `<= 500 KB`、分辨率在预算范围内、且文档中所有 `<VpImage>` 引用的文件均真实存在。

---

## 五、分阶段落地建议

1. **阶段 1（Doc Site 初始化同步完成）**：在定制 `atengk/vitepress-zenith` 文档底座时，第一时间修复 `VpImage.vue` 的 `withBase()` 支持与 `config.ts` 的 `vue.template.compilerOptions.transformAssetUrls` 配置，从源头消除子路径部署裂图风险。
2. **阶段 2（落地统一 `scripts/visual_pipeline/` CLI）**：基于 `uv` 封装 3 个子命令（`capture-cli`、`export-drawio`、`capture-web`）+ 1 个校验命令（`verify-assets`）：
   - `capture-cli`：零侵入运行 Lab 命令 → 脱敏 → `rich.Text.from_ansi` + `export_html` → Playwright（`channel="chrome"`/`"msedge"` 回退链）2x 渲染 + `@font-face size-adjust: 117.19%` → Pillow 无损 WebP 双模输出；
   - `export-drawio`：`validate.py --score` 门禁 → `subprocess.run` 串行调用 `draw.io.exe` 导出 `--theme light|dark` → `repair_png.py` 幂等校验 → 可选转 WebP；
   - `capture-web`：动态端口拉起本地服务 → 注入主题 `localStorage` 与 `color_scheme` → 等待字体/Mermaid/Markmap 就绪 → `animations="disabled"` 2x 截图 → `taskkill /T /F /PID` 回收进程树；
   - `verify-assets`：校验双模配对、体积上限、尺寸下限与 Markdown 断链。
3. **阶段 3（AI Agent 写作闭环集成）**：每完成一个实验单元（Lab），Agent 顺序执行「单测通过 → 实跑生成视觉资产 → 视觉自检（无重叠/乱码/截断）→ `verify-assets` 门禁 → `pnpm docs:build` 验证」，达成端到端零人工干预图文交付。

---

## 参考来源（Primary Sources）

1. **Rich 官方文档与源码（`rich 15.0.0`）**：
   - Console Recording & Exporting: <https://rich.readthedocs.io/en/stable/console.html#exporting>
   - `rich.console.Console.export_svg` / `export_html` 与 `rich._export_format`（本机实测版本 `15.0.0`）
2. **Playwright 官方文档（`playwright 1.62.0`）**：
   - Emulation (`device_scale_factor`, `color_scheme`) & Branded Browsers (`channel="chrome"|"msedge"`): <https://playwright.dev/python/docs/browsers> / <https://playwright.dev/python/docs/emulation>
   - Screenshots (`animations="disabled"`): <https://playwright.dev/python/docs/screenshots>
3. **draw.io Desktop CLI 与 `drawio-skill`**：
   - `jgraph/drawio-desktop`: <https://github.com/jgraph/drawio-desktop>（本机实测 `draw.io.exe 32.8.8 --help` 与离线导出）
   - `Agents365-ai/drawio-skill` (`validate.py`、`restyle.py`、`repair_png.py`、`references/troubleshooting.md`): <https://github.com/Agents365-ai/drawio-skill>
4. **VitePress 与 `atengk/vitepress-zenith` 模板源码**：
   - VitePress Asset Handling & Appearance: <https://vitepress.dev/guide/asset-handling> / <https://vitepress.dev/reference/site-config#appearance>
   - `atengk/vitepress-zenith` 源码审查：`docs/.vitepress/config.ts`、`docs/.vitepress/theme/components/VpImage.vue`、`VpImageLightbox.vue`、`Mermaid.vue`、`Markmap.vue`、`composables/useImageLightbox.ts`、`styles/custom.css`、`docs/guide/media-assets.md`、`docs/adr/0009-media-assets-and-responsive-stream-components.md`、`docs/adr/0015-custom-interactive-image-lightbox.md`
5. **LangGraph Studio 与开源可观测性面板官方文档**：
   - LangGraph CLI (`langgraph dev` & Studio): <https://docs.langchain.com/langsmith/studio>
   - Arize Phoenix Local Server: <https://docs.arize.com/phoenix>
   - Langfuse Self-Hosting: <https://langfuse.com/self-hosting>
6. **终端截图备选工具与依赖参考**：
   - Charmbracelet Freeze: <https://github.com/charmbracelet/freeze>
   - Homeport Termshot: <https://github.com/homeport/termshot>
   - Charmbracelet VHS: <https://github.com/charmbracelet/vhs>
   - `resvg-py`: <https://pypi.org/project/resvg-py/>
