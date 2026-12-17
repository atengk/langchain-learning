# VitePress Zenith 文档底座与 Python `uv` 单仓集成机制调研报告

> **调研对象**：`atengk/vitepress-zenith`（核查基线：v1.4.3 / commit `1be247d`）与 VitePress `1.6.3` 源码  
> **目标仓库**：`atengk/langchain-learning`（面向工程开发者的 LangChain 大家族渐进式 AI Agent 实战教程单仓）  
> **关联卡片**：Issue #4（`调研 VitePress Zenith 文档底座与 uv 单仓集成机制`）

---

## 1. 核心结论与决策摘要

1. **采用“选择性移植 + 显式配置改造”而非直接执行 `scripts/init-new-project.mjs`**：`init-new-project.mjs` 面向刚克隆的空白模板，会交互式覆写 `CONTEXT.md` 与 `README.md`、可选重置 `.git`，且残留 `docs/agents/`、`docs/components/`、`VpCommandPalette.vue`、`VpContributors.vue`、`config.ts`（`base` / `sitemap` / `giscus` / `head`）等多处母体硬编码；`langchain-learning` 已有既有领域词汇表 `CONTEXT.md`、Git 历史与 Wayfinder 规划体系，应通过一次独立的“文档底座初始化”任务卡片精准移植并清理。
2. **代码片段跨目录单一信源（SSOT）100% 原生可行，但局部切片必须用 `# region`**：经核查 VitePress `1.6.3` `snippetPlugin` 源码，在 `vitepress dev docs` 架构下 `@` 指向 `docs/`，**`<<< @/../labs/<lab>/main.py` 可直接引用仓库根目录 `labs/` 与 `capstone/` 中的真实 Python 源码**，支持开发期 HMR 自动热更新与构建期缺文件硬报错；**但 `{1,5-8}` 仅表示行高亮而非行号切片**，局部代码抽取须采用 `# region <name>` / `# endregion <name>`（严禁写成 `# #region`）。
3. **GitHub Pages 子路径部署（`base: '/langchain-learning/'`）存在 4 处必修底座隐患**：
   - `VpImage.vue` 与 `VpVideo.vue` 未对 `/` 开头路径调用 `withBase()`，且 Vue `transformAssetUrls` 不处理自定义组件 props（导致 `./assets/...` 相对路径失效，`/images/...` 在子路径下 404）；
   - `VpCommandPalette.vue` 与 `VpLinkPreview.vue` 的路由跳转/查表缺少 `withBase()` 与 `base` 剥离；
   - `Markmap.vue` 未向容器挂载 `markmap-dark` 类名，导致 `markmap-view@0.18.12` 在深色模式下文字维持 `#333` 低对比度；
   - `docs/.vitepress/config.ts` 中 `pwa.workbox.globPatterns` 包含 `png`（易触发 2MiB 预缓存上限构建失败）且 `head` 的 favicon 未拼接 `${base}`。
4. **与 Python `uv` Workspace 单仓共存几乎零冲突**：`package.json` / `tsconfig.json` / `uno.config.ts` 与 `pyproject.toml` / `uv.lock` / `labs/` / `capstone/` 完全正交，仅需合并 `.gitignore`、补全 `.gitattributes` / `.dockerignore`、隔离 `pytest`/`ruff`/`tsconfig` 扫描边界，并在 CI 中新增并行的 Python 质量门禁 Job。
5. **强建议孵化独立 `task` 卡片**：初始化改造项边界清晰、涉及底座组件 Bug 修复与双栈 CI/CD 装配，建议孵化一张独立的 `wayfinder:task` 卡片（《初始化 VitePress Zenith 文档底座并与 uv 单仓骨架融合》），作为后续课程写作与视觉资产流水线的前置基础设施。

---

## 2. 初始化机制与目录裁剪方案

### 2.1 `scripts/init-new-project.mjs` 源码核查与不直接执行的理由

对 `atengk/vitepress-zenith` 的 `scripts/init-new-project.mjs`（618 行）逐段核查后，确认其执行流程为 4 步交互式命令行向导（基于 `node:readline`）：收集元信息 → 开关定制 → 覆写/删改文件 → 可选删除 `.git` 重置历史。针对已初始化的 `langchain-learning` 仓库，**不应直接运行该脚本**，原因如下：

| 风险点 | 一手源码位置 | 对 `langchain-learning` 的影响 |
| :--- | :--- | :--- |
| 覆写领域真理来源 `CONTEXT.md` 与 `README.md` | `scripts/init-new-project.mjs` L330-L472 | 直接冲掉本项目已落盘的 `CONTEXT.md`（Lab / Capstone / Model Factory 等核心术语）与 `README.md` |
| 交互式 stdin 阻塞与潜在 `.git` 重置 | `scripts/init-new-project.mjs` L18-L36, L586-L598 | 无法被自动化 Agent 无交互执行；若误选重置历史将破坏既有提交与 Wayfinder 关联 |
| 多处 `atengk/vitepress-zenith` 残留未覆盖 | `docs/.vitepress/config.ts` L13, L64, L92, L360, L370-L376, L396-L399 | 未修改 `base` 默认子路径、未修改 `sitemap.hostname`、未清理 `head` 中 OG/keywords 元数据、未重置 `giscus` 仓库配置 |
| 主题组件硬编码未同步清洗 | `VpCommandPalette.vue` L80, L320-L328, L652；`VpContributors.vue` L98；`VpPwaStatus.vue` L101；`contributors.data.ts` L57-L78 | 即使关闭组件导航，命令面板仍保留 `/components/overview` 死链入口；`contributors.data.ts` 保留历史个人映射 |
| 模板演示/内部规范目录未彻底清理 | `scripts/init-new-project.mjs` L208-L240 | 仅清理 `docs/guide`、`docs/v0` 及可选的 `docs/blog`、`docs/en`；**保留了 `docs/agents/` 与 `docs/components/`**，而 VitePress 会将 `docs/` 下全部 Markdown 编入站点、Sitemap 与本地搜索索引 |
| Release 工作流制品名硬编码 | `.github/workflows/release.yml` L104 | 产物 Zip 名固定为 `vitepress-zenith-dist-...zip`，脚本未替换 |

### 2.2 `package.json` 依赖与脚本核查

`atengk/vitepress-zenith` 的 `package.json` 声明 `packageManager: "pnpm@9.15.4"`、`type: "module"`，核心脚本与依赖评估如下：

- **脚本（`scripts`）**：已内置双套别名 `dev`/`build`/`preview` 与 `docs:dev`/`docs:build`/`docs:preview`，以及 `typecheck`（`tsc --noEmit`）、`commit`、`release`。引入本项目后，**保留 `docs:dev` / `docs:build` / `docs:preview` / `typecheck`**（同时保留 `dev`/`build`/`preview` 方便前端习惯），**移除 `init:project`**（无需保留母体脚手架）。
- **核心依赖（`dependencies` / `devDependencies`）**：
  - **必须保留**：`vitepress@^1.6.3`、`vue@^3.5.13`、`minisearch@^7.2.0`、`mermaid@^12.1.0`、`markmap-lib@^0.18.12`、`markmap-view@^0.18.12`、`markdown-it-mathjax3@^4.3.2`、`unocss@^66.0.0`、`@unocss/preset-uno@^66.0.0`、`@unocss/preset-icons@^66.0.0`、`@iconify-json/lucide@^1.2.140`、`@vite-pwa/vitepress@^1.1.0`、`typescript@^5.7.3`。
  - **按需裁剪评估**：
    - `@shikijs/vitepress-twoslash@^4.5.0`：仅对标注 ` ```ts twoslash ` 的 TypeScript 代码块生效，对 Python 代码块零开销。本项目以 Python 为绝对主线，若未来在 MCP 前端/TypeScript 客户端章节无需 TS 类型悬浮，可保留零侵入使用，或为精简依赖与移除 `theme/index.ts` 中的 `floating-vue` 猴子补丁（L59-L77）而选择性移除（**建议初期先保留或按需移除，移除可同步删去 `config.ts` 中 `transformerTwoslash()` 与 `index.ts` 补丁**）。
    - `@stackblitz/sdk@^1.11.1`：仅服务于 Vue 浏览器沙箱组件 `VpPlayground.vue` / `VpDemoPreview.vue`（`theme/utils/stackblitz.ts`），不支持运行 Python LangChain 后端代码；**建议移除依赖及对应 2 个组件与 `stackblitz.ts`**，避免误导 Python 读者。

### 2.3 全仓目录与文件保留 / 改造 / 裁剪清单

| 路径（相对 `atengk/vitepress-zenith`） | 处置策略 | 面向 `langchain-learning` 的具体说明 |
| :--- | :--- | :--- |
| `docs/.vitepress/config.ts` | **保留并深度改造** | 更新站点标题/描述/SEO、`base` 路径、`zenithConfig` 开关、导航栏与侧边栏、清理 `v0`/`en`/`blog` 死代码、优化 PWA 预缓存策略 |
| `docs/.vitepress/utils/sidebar.ts` | **保留并增强** | 自动侧边栏核心引擎；建议修复 `index.md` 重复条目、同 `order` 排序稳定性与行内 YAML 注释解析问题 |
| `docs/.vitepress/theme/`（`index.ts`、`Layout.vue`、核心组件/composables/styles/utils） | **保留并修复** | 保留 `Mermaid`、`Markmap`、`VpImage`、`VpImageLightbox`、`VpApiTable`/`VpApiItem`、`VpCard`/`VpCardGrid`、`VpTimeline`/`VpTimelineItem`、`VpBadge`、`VpLinkCard`、`VpBanner`、`VpVideo`/`VpBilibili`/`VpYouTube`、`VpCommandPalette`、`VpLinkPreview`、`VpShortcutsModal`、`VpZenHoverBar`、`DocMeta`、`ReadingProgressBar`；修复 `VpImage`/`VpVideo`/`VpCommandPalette`/`VpLinkPreview`/`Markmap` 缺陷，并脱敏 `contributors.data.ts` |
| `docs/.vitepress/theme/components/PackageManagerTabs.vue` & `usePackageManager.ts` | **保留或改造为 Python 包管理选项卡** | 原组件仅覆盖 `pnpm/npm/yarn/bun`（前端生态）；在 `langchain-learning` 中可用于文档站启动说明，或扩展/替换为 `uv` / `pip` 命令行选项卡（若仅统一推 `uv` 可保留但不主推） |
| `docs/.vitepress/theme/components/VpPlayground.vue`、`VpDemoPreview.vue`、`utils/stackblitz.ts` | **建议裁剪** | 面向 Vue WebContainer 沙箱，与 Python Agent 实战场景不匹配 |
| `docs/.vitepress/theme/components/VpBlogList.vue`、`utils/posts.data.ts`、`VpLegacyBanner.vue` | **可按需保留（静默）或裁剪** | 当 `zenithConfig.blog: false` 与 `versionSwitcher: false` 时零运行时干扰；`posts.data.ts` 在无 `docs/blog/posts/*.md` 时安全返回 `[]`（L32-L34） |
| `docs/index.md` | **重写** | 替换为 LangChain Learning 教程门户首页（课程全景路线、核心实验特色与直达入口） |
| `docs/env.d.ts` | **保留** | `@localSearchIndex` 虚拟模块类型声明，确保 `pnpm typecheck` 通过 |
| `docs/public/logo.svg` | **替换** | 替换为 LangChain Learning 专属品牌 Logo |
| `docs/public/theme-demo-light.svg`、`theme-demo-dark.svg` | **裁剪移除** | 模板演示素材，严禁残留 |
| `docs/guide/` | **清空并重构** | 移除全部 Zenith 演示文档，重构为本项目课程目录（如 `docs/guide/` 或 `docs/tutorial/` + `docs/reference/`） |
| `docs/blog/` | **裁剪移除** | 教程站点无独立博客需求，配合 `zenithConfig.blog: false` 关闭 |
| `docs/en/` | **裁剪移除** | 本项目定位纯中文教程，配合 `zenithConfig.i18n: false` 关闭 |
| `docs/v0/` | **裁剪移除** | 无历史旧版归档需求，配合 `zenithConfig.versionSwitcher: false` 关闭 |
| `docs/components/` | **裁剪移除** | 避免组件演示页暴露到正式教程站与全文搜索中（同时清理 `VpCommandPalette.vue` L320-L328 的入口） |
| `docs/adr/` | **清空并自建** | 移除 Zenith 模板的 15 篇 ADR（`0001`~`0015`）；若本项目需记录 ADR，从 `0001` 开始沉淀，并确认是否纳入或通过 `srcExclude` 移出公开站搜索 |
| `docs/agents/` | **移除或移出 `docs/`** | **关键发现**：VitePress 会将 `docs/agents/*.md` 编译为公开网页并编入本地搜索索引！Wayfinder/Agent 协作规范应放在仓库非 `docs/` 路径或配置 `srcExclude: ['agents/**']` |
| `scripts/init-new-project.mjs` | **裁剪移除** | 一次性模板派生脚本，移植后不应留在业务仓库 |
| `scripts/commit.sh`、`scripts/release.sh`、`.githooks/commit-msg`、`.cliff.toml` | **保留并适配** | `commit.sh` 与 `.githooks/commit-msg` 可直接复用；`.cliff.toml` 改 `repo = "langchain-learning"`；`release.sh` 按需调整 `custom_bump_version` |
| `Dockerfile`、`.dockerignore`、`deploy/nginx.conf` | **可选保留并适配** | 若需提供自托管文档镜像则保留；`.dockerignore` 须补充排除 `.venv` 等 Python 缓存但**保留 `labs/` 与 `capstone/`** |
| `.github/workflows/ci.yml`、`deploy.yml` | **保留并升级为双栈** | `ci.yml` 扩展 `python-ci` Job；`deploy.yml` 联动 `configure-pages` 动态传入 `BASE_PATH` |
| `.github/workflows/docker.yml`、`release.yml`、`.github/workflow-templates/` | **按需裁剪/收敛** | `docker.yml` 建议仅在 `tags: ['v*']` 或 `workflow_dispatch` 触发（避免每次改 Python 实验都触发双架构构建）；`release.yml` 修正 Zip 制品名；`workflow-templates/` 可移除 |
| `.github/dependabot.yml` | **保留并扩展** | 新增 `package-ecosystem: "uv"` 生态监控 |
| `.github/ISSUE_TEMPLATE/config.yml` | **改造** | 将 `blank_issues_enabled: false` 改为 `true`（兼容 Wayfinder 自由创建规划卡片）并更新仓库 URL |
| `.github/CODEOWNERS`、`SECURITY.md`、`CONTRIBUTING.md`、`CODE_OF_CONDUCT.md`、`LICENSE` | **保留并适配** | 替换 `atengk/vitepress-zenith` 为 `atengk/langchain-learning`，同步版权声明 |
| `CONTEXT.md`、`README.md` | **保留本项目既有文件** | 绝不覆盖 `langchain-learning` 现有 `CONTEXT.md` 与 `README.md` |
| `AGENTS.md` | **融合重写** | 合并 Zenith 文档底座规范与 Python `uv` / `labs/` / 视觉资产流水线 / 环境配置契约规范 |
| `.gitignore`、`.editorconfig`、`.gitattributes` | **合并增强** | 兼顾 Node/pnpm/VitePress 与 Python/uv/SQLite/Milvus 忽略及 LF 换行策略 |
| `tsconfig.json`、`uno.config.ts` | **保留并微调** | `tsconfig.json` 增加 `exclude` 明确排除 `.venv`、`labs`、`capstone` |

---

## 3. VitePress 配置与富媒体机制深度核查

### 3.1 `zenithConfig` 特性开关矩阵与本项目推荐配置

`docs/.vitepress/config.ts`（L19-L40）与 `docs/.vitepress/theme/Layout.vue`（L42-L139）实现了双层开关机制：全局由 `themeConfig.zenith` 控制，任意 Markdown 页面可通过 Frontmatter 同名键局部覆写，首页（`layout: home`）强制跳过正文增强组件。面向 `langchain-learning` 的推荐配置如下：

| 开关项 | 模板默认 | 本项目建议 | 依据与说明 |
| :--- | :---: | :---: | :--- |
| `i18n` | `false` | `false` | 纯中文教程站，关闭语言切换器 |
| `versionSwitcher` | `false` | `false` | 单主线教程，避免版本下拉噪音 |
| `blog` | `true` | **`false`** | 无博客专栏，移除顶栏与命令面板入口 |
| `imageLightbox` | `true` | **`true`** | **核心亮点**：自研高清灯箱（ADR-0015），支持 1:1 像素切换、25%~500% 指针锚点缩放、拖拽、画廊与复制 PNG，极度契合高分终端实跑图与 draw.io 架构图 |
| `readingMetrics` | `true` | `true` | `DocMeta.vue` 展示预计阅读时间 + 专注阅读/打印入口 |
| `readingProgressBar` | `true` | `true` | 长篇实战章节顶部阅读进度反馈 |
| `commandPalette` | `true` | `true` | `Ctrl+K` / `/` 离线中文检索（基于 `Intl.Segmenter`）与快捷动作 |
| `linkPreview` | `true` | `true` | 站内跨章节引用悬浮预览（需先修复 `base` 前缀兼容） |
| `keyboardShortcuts` | `true` | `true` | `J`/`K` 翻页、`T` 换肤、`?` 速查，且灯箱激活时已在捕获阶段拦截防穿透 |
| `codeFolding` | `true` | `true` | `code-folding.css` 设定 `max-height: 560px` 极细内滚动 + `useCodeFolding.ts` 行号完整性守护 |
| `zenMode` | `true` | `true` | `Alt+Z` 1240px 宽屏沉浸画布，非常适合对照长段 Python Agent 代码与架构图 |
| `themePicker` | `false` | `false` | 保持视觉克制（用户仍可在 `Ctrl+K` 命令面板内切换 4 套强调色） |
| `helpful` / `contributors` / `banner` / `pwaStatus` / `zenModeToggle` | `false` | `false` | 按需开启；若启用 `contributors` 须先脱敏 `contributors.data.ts` |

此外，Giscus 评论区由 `themeConfig.giscus.enabled` 独立控制（`VpComments.vue` L43），初始化时应保持 `enabled: false` 并清空模板的 `repo`/`repoId`/`categoryId`。

### 3.2 自动侧边栏引擎（`docs/.vitepress/utils/sidebar.ts`）机制与注意事项

通过对 `docs/.vitepress/utils/sidebar.ts`（259 行）的逐行核查，其精确行为规范如下：

1. **多模块路由隔离（`getAutoSidebar` L205-L246）**：
   - 自动扫描 `docs/`（当 `locale: 'root'`）下所有一级子目录，默认忽略 `.vitepress`、`public`、`node_modules`、`blog`、`adr`、`agents`、`en`、`v0` 以及 `.` 开头目录。
   - **每个一级子目录都会生成一条独立的 `SidebarMulti` 映射**（例如 `docs/part1/` → `'/part1/'`，`docs/part2/` → `'/part2/'`）。
   - **教程架构选型关键推论**：若希望读者在左侧边栏**始终看到完整的渐进式课程全景目录树**（而不必来回切换顶栏才能看到其他篇章），应将全部教程篇章放在**同一个一级内容目录下**（例如 `docs/guide/` 或 `docs/course/`，其下按篇建立二级目录 `01-foundations/`、`02-tools-and-rag/`、`03-langgraph/`、`04-production/`、`05-capstone/`），同时将附录类内容放入独立的顶级目录（如 `docs/reference/` 存放环境配置契约、Model Factory API、FAQ），顶栏分别提供“课程正文”与“工程参考”两个主入口。
2. **递归目录与 Frontmatter 解析规则（`parseMarkdownMeta` L61-L106、`scanDirectory` L116-L174）**：
   - 忽略以 `.` 或 `_` 开头的文件与子目录（L126），可用于存放不参与侧边栏的片段文件。
   - 支持 4 个扁平标量 Frontmatter 键：`title`（缺省时自动提取正文首个 `# H1` 标题，再缺省用文件名）、`order`（数值升序，缺省为 `999`）、`hidden`（`true` 时隐藏）、`collapsed`（仅作用于目录分组的默认折叠状态，缺省为 `false`）。
   - 目录分组标题优先级：子目录内 `index.md` 的 `title` > `options.groupTitles[dirName]` > 目录物理名（L156）。
   - 支持通过 `options.overrides` 对指定路由前缀提供手写侧边栏覆盖（L231-L234）。
3. **核查发现的 3 个实现隐患（建议在底座初始化时顺手加固）**：
   - **隐患 1 — 子目录 `index.md` 重复出现且 `hidden: true` 会整组消失**：在 `scanDirectory` L148-L165 中，读取 `subdir/index.md` 获取分组标题与 `order` 后，又递归扫描该目录把 `index.md` 作为普通叶节点再次加入 `subItems`，造成侧边栏出现“父分组名与首个子项同名且父分组不可点击”；若给 `index.md` 设 `hidden: true` 试图去重，则 L150 `if (dirMeta.hidden) continue` 会把**整个子目录跳过**。**建议改进**：当子目录存在 `index.md` 且未设 `hidden: true` 时，将其链接绑定到分组自身的 `link` 属性（VitePress `SidebarItem` 原生支持分组带 `link`）并在 `subItems` 中跳过 `index.md`（或支持 `indexInSidebar` 语义）。
   - **隐患 2 — 同 `order` 排序依赖操作系统文件系统顺序**：L170 仅比较 `a.order - b.order`，未配置 `order`（均默认 `999`）时 Windows NTFS 与 Linux ext4（GitHub Actions Runner）返回的 `readdirSync` 顺序可能不同。**建议改进**：强制规范每篇教程显式声明 `order`，并在 `sidebar.ts` 增加 `a.text.localeCompare(b.text)` 或按物理文件名字典序兜底。
   - **隐患 3 — 简易 YAML 解析器不兼容行内注释**：L80-L81 对 `order: 1 # 第一章` 会执行 `Number("1 # 第一章")` 得到 `NaN`，破坏排序。**建议改进**：对 `order` 值先剥离 `#.*` 尾注释再校验 `!Number.isNaN(num)`。

### 3.3 `<VpImage>` 精确契约、深浅双模逻辑与路径/灯箱陷阱

核查 `docs/.vitepress/theme/components/VpImage.vue`（103 行）、`docs/.vitepress/theme/styles/custom.css`（L155-L159）与 `docs/.vitepress/theme/composables/useImageLightbox.ts`（L58-L104）：

#### 精确 Props 签名（`VpImage.vue` L9-L34）

| Prop | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `src` | `string` | `''` | 单图模式资源路径（仅当未同时传入 `light` 与 `dark` 时生效） |
| `light` | `string` | `''` | 浅色模式专属图片路径（须与 `dark` 成对传入才会激活双模分支 `v-if="light && dark"`） |
| `dark` | `string` | `''` | 深色模式专属图片路径 |
| `alt` | `string` | `'文档插图'` | 图片替代文本，同时作为无 `caption` 时的灯箱标题回退 |
| `caption` | `string` | `''` | 底部居中 `<figcaption>` 图注，灯箱打开时优先展示该文案 |
| `width` | `string` | `'100%'` | 绑定在 `<figure>` 上的 `max-width`（如 `'680px'`、`'85%'`） |
| `zoom` | `boolean` | `true` | 为 `false` 时自动添加 `.no-zoom` 类，豁免高清图片灯箱接管 |

#### 深浅双模切换与灯箱协同机制

- **零闪烁纯 CSS 交替**：当同时传入 `light` 与 `dark` 时，组件同时渲染两枚 `<img>`，分别附带 `.light-only` 与 `.dark-only` 类；`styles/custom.css` L156-L159 通过 `html:not(.dark) .dark-only, html.dark .light-only { display: none !important; }` 控制显隐，主题切换瞬时无闪动。
- **与自研高清灯箱天然兼容**：`useImageLightbox.ts` L68-L74 在收集同页画廊队列时通过 `getComputedStyle(img).display === 'none'` 自动剔除非当前主题的隐藏图片，并在 `watch(() => [route.path, enabled?.value, isDark.value])`（L293-L301）时实时刷新可见图片的 `.vp-zoomable` 标记，因此双模图片在灯箱画廊中**不会出现重复切图**。

#### 关键缺陷发现与静态资源路径约定（必改项）

1. **缺陷 A — 缺失 `withBase()` 导致子路径部署 404**：`VpImage.vue`（L42, L49, L60）与 `VpVideo.vue`（L112-L113）直接将 `light`/`dark`/`src`/`poster` 绑定到原生 `<img :src>`，**未调用 VitePress 提供的 `withBase()`**（反观 `docs/.vitepress/theme/utils/link.ts` L69 已对跳转链接调用 `withBase()`）。当站点部署至 GitHub Pages 子路径 `https://atengk.github.io/langchain-learning/`（`base = '/langchain-learning/'`）时，`<VpImage light="/images/ch01-light.png" dark="/images/ch01-dark.png" />` 会请求站点根目录 `/images/...` 而全部 **404 裂图**。
2. **缺陷 B — 相对路径在 `<VpImage>` 中不会被 Vite 打包解析**：`@vitejs/plugin-vue` 的 `transformAssetUrls` 默认仅重写原生 `<img>`、`source`、`video`、`image`、`use` 标签，不会处理自定义组件 `<VpImage>` 的 `light`/`dark`/`src` 属性。因此在 Markdown 中书写 `<VpImage light="./assets/arch-light.png" ... />` 时，构建产物会保留字面字符串 `./assets/...`，在嵌套路由下直接失效。
3. **标准改造与本项目资产路径规范**：
   - **底座必改**：在 `VpImage.vue`（以及 `VpVideo.vue`）中引入 `withBase`（来自 `vitepress`），对 `src`、`light`、`dark`（及 `poster`）通过 `computed(() => (val ? withBase(val) : ''))` 统一包装。经核查 `vitepress/dist/client/app/utils.js` L14-L18，`withBase()` 对外链（`http(s)://`）与非 `/` 开头的路径原样放行，仅对 `/` 开头路径拼接 `site.base`，完全安全无副作用。
   - **资产落盘约定**：视觉资产流水线产出的所有双模图表（draw.io 导出 SVG/PNG、CLI 终端实跑图、浏览器截图）统一存放在 **`docs/public/images/<模块或实验代号>/`**（例如 `docs/public/images/lab-01/agent-flow-light.svg`、`agent-flow-dark.svg`），在 Markdown 中统一使用根绝对路径调用 `<VpImage light="/images/lab-01/agent-flow-light.svg" dark="/images/lab-01/agent-flow-dark.svg" alt="..." caption="..." />`，兼顾路径稳定、脚本自动化落盘确定性与 GitHub Pages 子路径 100% 兼容。

### 3.4 代码片段直接引用根目录 `labs/` Python 源码的可行性核查

直接查阅 VitePress `1.6.3` 内置 `snippetPlugin`、`createMarkdownRenderer` 与 Vite 插件源码（`vitepress/dist/node/chunk-D3CUZ4fa.js` L35582-L35799、L44959-L45186），得出以下一手验证结论：

1. **跨目录引用 `labs/` / `capstone/` 完全原生支持（无需任何额外插件）**：
   - `snippetPlugin` 在 L35664 执行 `rawPath.replace(/^@/, srcDir)`，随后在 L35670 执行 `path.resolve(path.dirname(realPath ?? _path), filepath)`。
   - 本项目 `package.json` 以 `vitepress dev docs` / `vitepress build docs` 运行，`srcDir` 即为 `<repo_root>/docs`。因此：
     ```markdown
     <<< @/../labs/ch01_hello_agent/main.py
     ```
     会被确定性地解析为 `<repo_root>/labs/ch01_hello_agent/main.py`（即使 Markdown 位于任意多层子目录如 `docs/guide/01-foundations/ch01.md`，`@` 始终锚定 `docs/`，免受文档目录重构影响）。
   - **开发期热更新与权限**：`vitepress` 在 L44961-L44965 已将 `searchForWorkspaceRoot(process.cwd())` 加入 `server.fs.allow`；在 L45002-L45007 将每个 `<<<` 引用的外部 `.py` 路径登记到 `importerMap` 并调用 `this.addWatchFile(i)`，随后通过 `hmrFix`（L45172-L45186）监听变更。因此开发模式下修改 `labs/` 下的 Python 文件，文档页面将**自动热刷新**。
   - **构建期防漂移天然门禁**：`snippetPlugin` L35685 先调用 `fs.statSync(src).isFile()`，若引用的 Lab 文件被误删或改名，`pnpm build` 会直接抛出 `ENOENT` 阻断构建，确保教程与代码绝不脱节。
2. **精确语法能力与“行高亮 vs 区域切片”关键区分**：
   - `snippetPlugin` 路径匹配正则（L35582）：
     ```text
     <<< <filepath>[#<region>] [{<highlight-lines> [<lang>] [<attrs>]}] [[<title>]]
     ```
   - **重要避坑**：大括号中的 `{1,5-8}` 会被组装进 `token.info`（L35668）作为 **Shiki 行高亮标注**，**VitePress `1.6.3` 原生 `<<<` 并不支持按行号范围截断文件**！
   - **局部切片唯一原生方式 — Python `# region` 标记**：核查 `findRegion` 中的 `regionRegexps`（L35627）：`/^# ?((?:end)?region) ([\w*-]+)$/`。Python 源码中必须按如下格式标记（兼容 PEP 8 / Ruff 且支持 VS Code / PyCharm 原生折叠，**切勿写成 `# #region`**）：
     ```python
     # region build-agent
     agent = create_agent(model=model, tools=[search_docs])
     # endregion build-agent
     ```
     在 Markdown 中组合使用区域切片、行高亮、语言、起始行号与自定义标题：
     ```markdown
     <<< @/../labs/ch01_hello_agent/main.py#build-agent{1 python :line-numbers=12}[labs/ch01_hello_agent/main.py]
     ```
     VitePress 会自动执行 `dedent()` 剥离多余公共缩进（L35696）并过滤嵌套的 region 标记行（L35697）。
3. **与 Zenith 自定义 `fence` 钩子的兼容性**：
   - 核查 `createMarkdownRenderer` 插件链顺序（L35729-L35797）：`preWrapperPlugin` → `snippetPlugin` → `lineNumberPlugin` → 用户 `config(md)`（Zenith `docs/.vitepress/config.ts` L312-L356）。
   - Zenith 在 `config(md)` 中调用 `defaultFence` 后，`snippetPlugin` 已经完成文件读取与 `token.content` 填充，因此 Zenith 针对 Twoslash 修复的行号重算逻辑（L330-L352）与超长代码块滚动条（`code-folding.css` + `useCodeFolding.ts`）对 `<<<` 引入的 Python 代码块**完全兼容**。

### 3.5 Mermaid 12 与 Markmap 精确写法与深色模式缺陷核查

#### Mermaid 12（`docs/.vitepress/theme/components/Mermaid.vue`）

- **触发机制**：`docs/.vitepress/config.ts` L316-L321 按 `token.info.trim().split(/\s+/)[0] === 'mermaid'` 拦截，编译为 `<Mermaid id="mermaid-<idx>" code="<encodeURIComponent>" />`。因此 Markdown 必须使用标准围栏 ```` ```mermaid ````（切勿紧贴 `{...}` 等无空格后缀）。
- **核心渲染参数（`Mermaid.vue` L78-L115）**：客户端动态导入 `mermaid@12.1.0`（SSR 安全），强制采用 `look: 'classic'`、`theme: isDark ? 'dark' : 'neutral'`、`securityLevel: 'loose'`、`flowchart.htmlLabels: false`、`curve: 'linear'`、`wrappingWidth: 500`，随 `isDark` 自动重绘，并内置悬停复制源码与全屏缩放/平移灯箱（0.2x~8.0x）。
- **书写避坑要点**：
  - 因 `flowchart.htmlLabels: false` 采用纯 SVG `<text>` 渲染以保证中文字体绝对居中，**节点文本中应避免复杂 HTML 富文本标签**；
  - 节点标签若含括号 `()`、方括号 `[]`、冒号 `:` 或特殊符号，务必用双引号包裹（如 `Agent["ReAct Agent (LangGraph)"]`）；
  - 多行文本换行可使用 `<br/>` 或 `\n`（组件内已配备 `:deep(.node foreignObject)` 居中修正）。

#### Markmap（`docs/.vitepress/theme/components/Markmap.vue`）

- **触发机制**：`docs/.vitepress/config.ts` L322-L326 拦截 ```` ```markmap ```` 围栏，编译为 `<Markmap id="markmap-<idx>" code="..." />`；也可直接书写免导入短代码 `<Markmap height="480px" :content="..." />` 自定义画布高度。内容为标准 Markdown 标题（`#` / `##`）与无序列表（`-`）。
- **一手核查发现的深色模式缺陷（必修）**：
  - 核查 `markmap-view@0.18.12` 源码，其注入样式规定 `.markmap` 默认文字色为 `--markmap-text-color: #333`，**仅在祖先存在 `.markmap-dark` 类名时才切换为 `#eee`**（`.markmap-dark .markmap { --markmap-text-color: #eee; }`）。
  - 然而 VitePress 深色模式仅向 `<html>` 添加 `.dark`，且 `Markmap.vue` L133 的 `.markmap-wrapper` **未绑定 `.markmap-dark`**！结果深色模式下思维导图节点文字在深色背景上发暗难辨。
  - **修复方案**：在 `Markmap.vue` L133 将 `<div class="markmap-wrapper" :style="{ height }">` 改为 `<div class="markmap-wrapper" :class="{ 'markmap-dark': isDark }" :style="{ height }">`（并可在 `<style scoped>` 中补充 `:deep(.markmap) { --markmap-text-color: var(--vp-c-text-1); }` 彻底对齐站点字体色）。
- **可选体验增强**：围栏模式默认高度硬编码为 `380px`（`Markmap.vue` L19），大型课程全景脑图易显局促，可在 `config.ts` L322-L326 解析围栏附加参数（如 ```` ```markmap height=520px ````）透传 `height` 属性。

### 3.6 底座隐藏问题与硬编码汇总检查表

除上述 `<VpImage>` 与 `Markmap` 缺陷外，全量扫描 `docs/.vitepress/` 一手源码还定位到以下 6 处必须在初始化阶段一并修复的项：

| 源码位置 | 发现的问题 | 修复动作 |
| :--- | :--- | :--- |
| `docs/.vitepress/config.ts` L13 | `base` 默认在 CI 下硬编码为 `'/vitepress-zenith/'` | 改为 `process.env.BASE_PATH \|\| (process.env.CI ? '/langchain-learning/' : '/')` 并做首尾 `/` 规范化 |
| `docs/.vitepress/config.ts` L236 | PWA `workbox.globPatterns` 包含 `png`，高分实跑截图易触发 Workbox 默认 2MiB 预缓存上限报错 | 从 `globPatterns` 移除 `png`（交由 L256-L268 既有的 `images-cache` `CacheFirst` 运行时缓存接管），并按需调高 `maximumFileSizeToCacheInBytes` 以容纳离线搜索索引 |
| `docs/.vitepress/config.ts` L365-L366 | `<head>` 中 `icon` 与 `apple-touch-icon` 写死 `'/logo.svg'` 未拼接 `${base}` | 改为 `` `${base}logo.svg` `` |
| `docs/.vitepress/theme/components/VpCommandPalette.vue` L69-L80, L320-L328, L652 | ① `navigate()` 调用 `router.go(target)` 未用 `withBase()`（子路径部署点击跳转 404）；② 硬编码 `/components/overview` 导航；③ 硬编码 `VitePress Zenith` 标题正则与底栏文字 | 引入 `withBase()` 包装站内路由；移除 `/components/overview` 项并动态读取 `site.value.title` |
| `docs/.vitepress/theme/components/VpLinkPreview.vue` L40-L46, L207 & `utils/links.data.ts` L128-L143 | ① 子路径部署时 `href` 带 `/langchain-learning/` 前缀，导致 `previewMap` 查表未命中；② `handleCardClick` 调用 `router.go(url)` 缺少 `withBase()`；③ `links.data.ts` 分类徽章硬编码模板路径 | 查表前先剥离 `site.value.base`；跳转时包 `withBase()`；将分类映射适配为课程目录（如“实战教程”、“工程参考”、“综合实战”） |
| `docs/.vitepress/theme/utils/contributors.data.ts` L57-L78 & `VpContributors.vue` L98 & `VpPwaStatus.vue` L101 | ① `contributors.data.ts` 的 `KNOWN_AUTHORS` 含历史硬编码个人邮箱键名（安全脱敏红线）；② `VpContributors.vue` 兜底编辑链接硬编码 `vitepress-zenith`；③ `VpPwaStatus.vue` 硬编码安装标题 | 删除历史个人邮箱映射键，仅保留公开 GitHub 用户名映射；编辑链接兜底与 PWA 标题改为读取配置或 `site.title` |

---

## 4. 与 Python `uv` Workspace 单仓共存评估与融合方案

### 4.1 根目录配置与工具链冲突评估矩阵

| 维度 / 文件 | VitePress Zenith 现状 | Python `uv` 单仓需求 | 冲突评估与融合策略 |
| :--- | :--- | :--- | :--- |
| **包管理清单** (`package.json` + `pnpm-lock.yaml` vs `pyproject.toml` + `uv.lock`) | Node 20 + pnpm 9.15.4 位于根目录 | `uv` workspace 位于根目录，声明 `members = ["packages/*", "labs/*", "capstone"]` | **零冲突**。双锁定文件并存于根目录，前端文档用 `pnpm docs:*`，Python 实验用 `uv run ...`，彼此独立解析 |
| **TypeScript 与 UnoCSS** (`tsconfig.json`, `uno.config.ts`) | `tsconfig.json` 仅 `include: ["docs/**/*.ts", "docs/**/*.d.ts", "docs/**/*.vue", "uno.config.ts"]` | 新增 `.venv/`、`packages/`、`labs/`、`capstone/` | **零冲突**。建议在 `tsconfig.json` 显式补充 `"exclude": ["node_modules", ".venv", "packages", "labs", "capstone", "docs/.vitepress/dist", "docs/.vitepress/cache"]` 防止 TS 服务扫描虚拟环境 |
| **Python 质检工具** (`ruff` / `pytest` / `ty` 或 `pyright`) | 根目录存在 `docs/`、`node_modules/`、`scripts/` | 需要在 CI 与本地对全仓 Python 源码做 Lint、格式、类型与单测校验 | **低风险，须显式划界**。在根 `pyproject.toml` 中配置：`[tool.pytest.ini_options] testpaths = ["packages", "labs", "capstone"]` 且 `norecursedirs = ["node_modules", "docs", ".venv", ".git"]`；`[tool.ruff] extend-exclude = ["docs/.vitepress", "node_modules"]`；类型检查器同理限定 Python 目录 |
| **`.gitignore`** | 含 pnpm/VitePress/coverage/scratch 忽略项 | `langchain-learning` 已有 `.venv/`、`*.db`、`*.sqlite*`、`*.milvus`、`.local-data/`、`.checkpoints/`、`.env` | **需合并去重**。以 `langchain-learning` 现有 `.gitignore` 为底，合入 Zenith 的 `.pnpm-store/`、`dist-artifacts/`、`docs/.vitepress/*.mjs`、`*.timestamp-*.mjs`、`scratch/`、`.scratch/`、`htmlcov/`、`*.local`、`*.log` |
| **`.editorconfig` 与 `.gitattributes`** | `.editorconfig` 已内置 `[*.{java,py,rs}] indent_size = 4`；`.gitattributes` 统一文本 `eol=lf` | Python 4 空格缩进、`.py`/`.pyi`/`uv.lock`/`.drawio` LF 换行 | **高度兼容**。`.editorconfig` 直接复用；`.gitattributes` 追加 `*.py`、`*.pyi`、`uv.lock`、`*.drawio` 走 `text eol=lf` |
| **Git Hooks (`.githooks/commit-msg`)** | 零依赖 Bash 校验 Conventional Commits：`^(feat\|fix\|docs\|style\|refactor\|perf\|test\|build\|ci\|chore\|revert)(\([a-zA-Z0-9._-]+\))?!?: .+$` | 需规范化提交文档、实验、底座与 CI 变更 | **无冲突，注意 Scope 规范**。Scope 仅允许 `[a-zA-Z0-9._-]+`（**不含 `/`**），因此提交实验单元时应使用 `feat(lab-01): ...` 而非 `feat(labs/01): ...`。此外 `ci.yml` L86-L93 会自动对 `.githooks/*` 与 `scripts/*.sh` 运行 `bash -n` 与 `shellcheck --severity=warning`，后续若新增 Python pre-commit 钩子须遵守 ShellCheck 规范 |
| **发版脚本 (`scripts/release.sh`)** | `custom_bump_version()` 仅调用 `npm version`（L29） | 根目录新增 `pyproject.toml` | **需决策对齐**。若教程仓库按课程里程碑打 Tag 发版，可在 `custom_bump_version()` 中同步 `uv version "$RAW_VERSION"`（或仅维护 Tag 与 `package.json` 版本），并注意 `release.sh` L340 使用了 `git add -A`，前置已校验工作区干净，但多栈下更推荐显式 `git add package.json pyproject.toml uv.lock` |
| **容器构建 (`Dockerfile` & `.dockerignore`)** | `Dockerfile` 在 builder 阶段 `COPY . .` 后执行 `pnpm build` | 根目录存在 `.venv/`、`labs/`、`capstone/`、`*.db` | **重要边界**：`.dockerignore` 必须排除 `.venv`、`__pycache__`、`*.pyc`、`.local-data`、`.checkpoints`、`*.db`、`*.sqlite*`、`research`，但**严禁排除 `labs/` 与 `capstone/`**，因为 `pnpm build` 需通过 `<<< @/../labs/...` 读取其中的 Python 源码 |
| **领域文档 (`CONTEXT.md` & `AGENTS.md`)** | Zenith 自带面向模板的 `CONTEXT.md` 与 `AGENTS.md` | `langchain-learning` 已有专属 `CONTEXT.md` | **必须保留本项目 `CONTEXT.md`**，将 Zenith 的文档底座规则并入新建的统一 monorepo `AGENTS.md` |

### 4.2 推荐单仓目录拓扑

```text
langchain-learning/
├── docs/                          # VitePress Zenith 文档底座（srcDir）
│   ├── .vitepress/
│   │   ├── config.ts              # 站点配置、zenithConfig 开关、导航与 PWA
│   │   ├── utils/sidebar.ts       # 自动侧边栏扫描引擎
│   │   └── theme/                 # 扩展默认主题、自研灯箱、Mermaid/Markmap/VpImage
│   ├── guide/                     # 渐进式教程正文（统一侧边栏，按篇建子目录）
│   │   ├── getting-started.md     # 环境准备与快速起步
│   │   ├── 01-foundations/        # 第一篇（<<< @/../labs/... 引用真实源码）
│   │   ├── 02-tools-and-rag/      # 第二篇
│   │   ├── 03-langgraph/          # 第三篇
│   │   ├── 04-production/         # 第四篇
│   │   └── 05-capstone/           # 第五篇（综合实战解析）
│   ├── reference/                 # 独立侧边栏：环境配置契约、Model Factory API、FAQ
│   ├── public/
│   │   ├── logo.svg               # 站点 Logo
│   │   └── images/                # 视觉资产流水线产出目录（按 lab-xx 分目录，含 -light/-dark）
│   ├── env.d.ts                   # @localSearchIndex 类型声明
│   └── index.md                   # 教程门户首页
├── packages/                      # Python 公共底座包（uv workspace member）
│   └── shared/                    # 模型工厂（Model Factory）、测试替身与公共工具
├── labs/                          # 独立可运行实验单元（uv workspace members）
│   ├── lab-01-xxx/                # 单章对应实验：源码（含 # region）、pytest 用例、截图入口
│   └── ...
├── capstone/                      # 生产级多智能体综合实战应用（uv workspace member）
├── scripts/                       # 工程脚本（commit.sh、release.sh、视觉资产生成脚本等）
├── .githooks/commit-msg           # Conventional Commits 原生提交守卫
├── .github/
│   ├── workflows/
│   │   ├── ci.yml                 # 双栈 CI：PR 标题 + docs-ci（ShellCheck/TS/VitePress）+ python-ci（uv/ruff/pytest）
│   │   └── deploy.yml             # GitHub Pages 自动构建与冒烟探测（联动 configure-pages BASE_PATH）
│   └── dependabot.yml             # 覆盖 github-actions + npm(pnpm) + uv 三生态
├── pyproject.toml                 # Python uv workspace 根配置、ruff/pytest/类型检查边界
├── uv.lock                        # Python 依赖锁文件
├── package.json                   # Node/VitePress 文档底座脚本与依赖
├── pnpm-lock.yaml                 # Node 依赖锁文件
├── tsconfig.json                  # 仅扫描 docs/ 与 uno.config.ts
├── uno.config.ts                  # UnoCSS 原子样式与 Lucide 图标配置
├── .env.example                   # 环境配置契约（零明文凭据）
├── CONTEXT.md                     # 领域模型真理来源（保留既有文件）
├── AGENTS.md                      # 单仓统一 AI/开发者协作规范
└── README.md                      # 项目总览与双栈快速启动指南
```

### 4.3 双栈 CI/CD 流水线扩展方案

1. **`.github/workflows/ci.yml`（三 Job 并行门禁）**：
   - `validate-pr-title`：沿用 `amannn/action-semantic-pull-request@v6` 校验 Conventional Commits。
   - `docs-ci`：沿用 ShellCheck（`scripts/*.sh` + `.githooks/*`）+ `pnpm install --frozen-lockfile` + `pnpm run typecheck` + `pnpm run build`。由于 `docs/` 通过 `<<<` 引用 `labs/` 源码，即使仅修改 Python 文件，运行 `docs-ci` 也能第一时间捕获源码路径/文件名漂移与死链。
   - `python-ci`（新增）：使用 `astral-sh/setup-uv` + `uv sync --locked --all-packages` 执行 `uv run ruff check .`、`uv run ruff format --check .`、静态类型检查（`ty` 或 `pyright`）及离线单测 `uv run pytest`（通过模型工厂测试替身零外部 API 依赖运行）。
2. **`.github/workflows/deploy.yml`（GitHub Pages 动态前缀适配）**：
   - 为 `actions/configure-pages@v6` 添加 `id: pages`，在构建步骤注入 `BASE_PATH: ${{ steps.pages.outputs.base_path }}/`（同时在 `config.ts` 中对 `BASE_PATH` 自动确保以 `/` 开头和结尾，防止空值变成 `//`），彻底消除仓库改名或绑定自定义域名时的硬编码前缀问题。
   - 保持 `fetch-depth: 0`（供 `lastUpdated` 与贡献者数据使用）及部署后的 `curl --fail --retry 5` 线上冒烟探测。
   - 若配置 `on.push.paths`，必须同时包含 `docs/**`、`labs/**`、`capstone/**`、`package.json`、`pnpm-lock.yaml`、`uno.config.ts`、`tsconfig.json`。

---

## 5. 面向实施的改造清单与后续建议

### P0（底座初始化必做，阻断正确运行与部署）
1. **选择性移植底座文件**：仅拷贝 `docs/.vitepress/`、`docs/env.d.ts`、`package.json`、`pnpm-lock.yaml`、`tsconfig.json`、`uno.config.ts`、`.editorconfig`、`.gitattributes`、`.githooks/commit-msg`、`scripts/commit.sh`、`.github/workflows/ci.yml`、`deploy.yml`、`dependabot.yml`，**保护既有 `CONTEXT.md` 与 `README.md`**，不引入 `docs/guide`、`docs/blog`、`docs/en`、`docs/v0`、`docs/components`、`docs/agents`、`docs/adr` 旧内容与 `scripts/init-new-project.mjs`。
2. **修复子路径 `withBase()` 兼容**：修改 `VpImage.vue`、`VpVideo.vue`、`VpCommandPalette.vue`、`VpLinkPreview.vue` 与 `config.ts`（`base` 默认值、`head` icon 路径），并在 `deploy.yml` 中将 `configure-pages` 输出的 `base_path` 传入 `BASE_PATH`。
3. **修复 `Markmap.vue` 深色模式文字对比度**：向 `.markmap-wrapper` 绑定 `:class="{ 'markmap-dark': isDark }"`。
4. **安全脱敏与品牌清洗**：清理 `contributors.data.ts` 中的历史个人邮箱键名映射、移除 `VpCommandPalette.vue` 的 `/components/overview` 死链及 `VitePress Zenith` 硬编码、重置 `config.ts` 中 `sitemap.hostname`/`giscus`/SEO Meta 并设 `zenithConfig.blog: false`。
5. **合并 `.gitignore` 与双栈隔离配置**：融合两端忽略规则；在 `tsconfig.json` 添加 Python 目录排除；在 `pyproject.toml` 限定 `pytest`/`ruff` 扫描边界；在 `ci.yml` 加入 `python-ci` 并为 `dependabot.yml` 加入 `uv` 生态。

### P1（强烈建议，显著提升教程编排体验）
1. **加固 `docs/.vitepress/utils/sidebar.ts`**：修复子目录 `index.md` 重复展示与 `hidden: true` 误杀整目录问题，补充稳定二级排序与行内注释清洗。
2. **优化 PWA 预缓存策略**：将 `png` 移出 `config.ts` 中 `pwa.workbox.globPatterns`（依赖既有 `images-cache` 运行时缓存），避免高分实跑截图撑爆 2MiB 限制。
3. **移除无用前端沙箱依赖**：裁剪 `@stackblitz/sdk`、`VpPlayground.vue`、`VpDemoPreview.vue`、`utils/stackblitz.ts`，精简依赖树。
4. **验证端到端闭环**：创建一个最小占位实验（如 `labs/lab-00-smoke/main.py` 含 `# region`）与起步页 `docs/guide/getting-started.md`（同时测试 `<<< @/../labs/...#region`、双模 `<VpImage>`、Mermaid 12 与 Markmap），跑通 `pnpm typecheck`、`BASE_PATH=/langchain-learning/ pnpm build` 与 `uv run pytest` / `ruff`。

### P2（按需演进）
1. 扩展 `config.ts` 的 `markmap` 围栏规则以支持 ```` ```markmap height=520px ```` 自定义高度。
2. 如需容器化文档分发，保留并更新 `Dockerfile`、`.dockerignore`（注意保留 `labs/` 与 `capstone/`）与 `docker.yml`（收敛为仅 `v*` Tag 或手动触发）。
3. 编写面向 Python 读者的 `uv` / `pip` 命令行联动选项卡，或按需精简 `PackageManagerTabs.vue` / `@shikijs/vitepress-twoslash`。

### 是否孵化独立“文档底座初始化”卡片？
**强烈建议孵化一张独立的 `wayfinder:task` 卡片**（例如：《初始化 VitePress Zenith 文档底座并融合 Python uv 单仓骨架》）。原因在于：
1. 本次调研已暴露出 4 类必须先行修复的底座级缺陷（子路径 `withBase()`、Markmap 深色模式、`sidebar.ts` 子目录 `index.md` 行为、PWA `png` 预缓存与脱敏清洗），若与具体课程章节编写混在一起执行，极易引发返工；
2. 底座 + `uv` workspace + 双栈 CI + 最小冒烟验证是一个天然的高内聚垂直交付单元，完成后即可为后续所有实验单元（`labs/`）、视觉资产流水线与章节正文提供稳定、可自动构建验收的工程地基。
