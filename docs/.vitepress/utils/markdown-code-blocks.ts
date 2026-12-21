/**
 * Markdown 代码块构建期增强插件（基于 markdown-it core rule 与 fence 规则）
 * 为全站围栏代码块包裹统一卡片外壳与固定顶栏（智能路径拆分、语言标识、真实行号范围、
 * GitHub 源码直达与常驻操作按钮），收拢智能软换行检测、vp-code-group 内嵌识别与
 * Twoslash 行号截断修复逻辑。
 *
 * @author Ateng
 * @date 2026-12-21
 */

import fs from 'node:fs'
import path from 'node:path'
import type MarkdownIt from 'markdown-it'

type Token = MarkdownIt.Token & {
  /** VitePress snippetPlugin 注入的 [源文件绝对路径, region 名称] */
  src?: [string, string?]
}

export interface CodeBlockEnhanceOptions {
  /** 仓库根目录绝对路径，用于将 <<< 引用解析为仓内相对路径并反查 # region 真实行号 */
  repoRoot?: string
  /** 源码浏览基础 URL，例如 https://github.com/atengk/langchain-learning/blob/main */
  sourceRepoUrl?: string
}

interface SnippetMeta {
  /** 仓内 POSIX 相对路径（如 packages/shared/src/langchain_learning/models.py） */
  relPath: string
  /** 切片在源文件中的真实起始行号（1-based） */
  startLine: number
  /** GitHub / Git 源码直达链接前缀（不含 #L 锚点，锚点在拿到精确行数后拼装） */
  sourceBaseUrl: string
}

const AUTO_WRAP_LANGS = new Set(['text', 'plaintext', 'txt', 'markdown', 'md', 'log'])
const ASCII_DIAGRAM_RE = /[├└│─┌┐┘═╔╚╗╝]/

// 与 VitePress snippetPlugin 保持一致的 region 注释正则
const REGION_REGEXPS: RegExp[] = [
  /^\/\/ ?#?((?:end)?region) ([\w*-]+)$/,
  /^\/\* ?#((?:end)?region) ([\w*-]+) ?\*\/$/,
  /^#pragma ((?:end)?region) ([\w*-]+)$/,
  /^<!-- #?((?:end)?region) ([\w*-]+) -->$/,
  /^#((?:End )Region) ([\w*-]+)$/,
  /^::#((?:end)region) ([\w*-]+)$/,
  /^# ?((?:end)?region) ([\w*-]+)$/,
]

// 内联 SVG 图标常量（零图标字体闪烁，SSR 直出）
const ICON_EXPAND =
  '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<path d="m7 15 5 5 5-5"/><path d="m7 9 5-5 5 5"/>' +
  '</svg>'

const ICON_FULLSCREEN =
  '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/>' +
  '<line x1="21" x2="14" y1="3" y2="10"/><line x1="3" x2="10" y1="21" y2="14"/>' +
  '</svg>'

const ICON_WRAP =
  '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<path d="M3 6h18"/><path d="M3 12h15a3 3 0 1 1 0 6h-4"/>' +
  '<polyline points="16 16 14 18 16 20"/><path d="M3 18h7"/>' +
  '</svg>'

const ICON_COPY =
  '<svg class="vp-code-icon-copy" xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/>' +
  '<path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>' +
  '</svg>'

const ICON_CHECK =
  '<svg class="vp-code-icon-check" xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<path d="M20 6 9 17l-5-5"/>' +
  '</svg>'

const ICON_EXTERNAL =
  '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<path d="M15 3h6v6"/><path d="M10 14 21 3"/>' +
  '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>' +
  '</svg>'

const ICON_COPY_MINI =
  '<svg class="vp-code-path-icon-copy" xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/>' +
  '<path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>' +
  '</svg>'

const ICON_CHECK_MINI =
  '<svg class="vp-code-path-icon-check" xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<path d="M20 6 9 17l-5-5"/>' +
  '</svg>'

/**
 * 常见语言简写的人类可读显示名映射
 */
const LANG_DISPLAY_MAP: Record<string, string> = {
  ts: 'TypeScript',
  typescript: 'TypeScript',
  tsx: 'TSX',
  js: 'JavaScript',
  javascript: 'JavaScript',
  jsx: 'JSX',
  mjs: 'ESM',
  cjs: 'CJS',
  vue: 'Vue',
  html: 'HTML',
  css: 'CSS',
  scss: 'SCSS',
  sass: 'Sass',
  less: 'Less',
  json: 'JSON',
  json5: 'JSON5',
  jsonc: 'JSONC',
  yaml: 'YAML',
  yml: 'YAML',
  toml: 'TOML',
  xml: 'XML',
  md: 'Markdown',
  markdown: 'Markdown',
  sh: 'Shell',
  bash: 'Bash',
  zsh: 'Zsh',
  shell: 'Shell',
  shellscript: 'Shell',
  powershell: 'PowerShell',
  ps1: 'PowerShell',
  bat: 'Batch',
  cmd: 'CMD',
  py: 'Python',
  python: 'Python',
  go: 'Go',
  rs: 'Rust',
  rust: 'Rust',
  java: 'Java',
  kt: 'Kotlin',
  kotlin: 'Kotlin',
  c: 'C',
  cpp: 'C++',
  cs: 'C#',
  sql: 'SQL',
  dockerfile: 'Dockerfile',
  docker: 'Docker',
  nginx: 'Nginx',
  diff: 'Diff',
  text: 'Text',
  plaintext: 'Text',
  txt: 'Text',
  log: 'Log',
}

/**
 * 转义 HTML 属性文本
 */
function escapeHtmlAttr(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/"/g, '&quot;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
}

/**
 * 转义 HTML 正文文本
 */
function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
}

/**
 * 检测单行是否为指定 region 的起始或结束标记
 */
function testRegionLine(
  line: string,
  regexp: RegExp,
  regionName: string,
  end = false
): boolean {
  const matched = line.trim().match(regexp)
  if (!matched) return false
  const tag = matched[1].toLowerCase()
  const name = matched[2]
  if (name !== regionName) return false
  return end ? tag.startsWith('end') : !tag.startsWith('end')
}

/**
 * 查找 region 在源文件中的 1-based 起始行号（与 VitePress snippetPlugin 切片起点完全一致）
 */
function findRegionStartLine(lines: string[], regionName: string): number | null {
  let matchedReg: RegExp | null = null
  let startLine = -1
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    if (matchedReg === null) {
      for (const reg of REGION_REGEXPS) {
        if (testRegionLine(line, reg, regionName, false)) {
          // lineId 为 0-based 的 # region 行，下一行即首个内容行，其 1-based 行号为 i + 2
          startLine = i + 2
          matchedReg = reg
          break
        }
      }
    } else if (testRegionLine(line, matchedReg, regionName, true)) {
      return startLine
    }
  }
  return null
}

/**
 * 解析 VitePress <<< 源码切片的仓内相对路径、真实起始行号与源码链接前缀
 */
function resolveSnippetMeta(
  token: Token,
  options?: CodeBlockEnhanceOptions
): SnippetMeta | null {
  const [rawSrc, regionName] = token.src ?? []
  if (!rawSrc || !options?.repoRoot) return null

  const resolvedRoot = path.resolve(options.repoRoot)
  const resolvedSrc = path.resolve(rawSrc)
  const relativeRaw = path.relative(resolvedRoot, resolvedSrc)
  // 严格限制在仓库根目录内部，防止越界绝对路径泄漏到构建产物
  if (!relativeRaw || relativeRaw.startsWith('..') || path.isAbsolute(relativeRaw)) {
    return null
  }

  let stat: fs.Stats
  try {
    stat = fs.statSync(resolvedSrc)
  } catch {
    return null
  }
  if (!stat.isFile()) return null

  const relPath = relativeRaw.split(path.sep).join('/')
  let startLine = 1

  if (regionName) {
    try {
      const content = fs.readFileSync(resolvedSrc, 'utf8').replace(/\r\n/g, '\n')
      const lines = content.split('\n')
      const found = findRegionStartLine(lines, regionName)
      if (found && found > 0) {
        startLine = found
      }
    } catch {
      startLine = 1
    }
  }

  const baseRepoUrl = options.sourceRepoUrl?.replace(/\/+$/, '') || ''
  const encodedPath = relPath.split('/').map(encodeURIComponent).join('/')
  const sourceBaseUrl = baseRepoUrl ? `${baseRepoUrl}/${encodedPath}` : ''

  return { relPath, startLine, sourceBaseUrl }
}

/**
 * 从围栏信息字符串中解析语言名、文件标题、高亮标记等元数据
 * 兼容 `[filename]` 与 `title="filename"` / `title='filename'` 两种标准写法
 */
function parseFenceMeta(rawInfo: string): {
  lang: string
  langLabel: string
  title: string
  isActive: boolean
  isTwoslash: boolean
  explicitStartLine: number | null
} {
  const trimmed = rawInfo.trim()
  const langMatch = trimmed.match(/^([^\s{[]+)/)
  const lang = (langMatch ? langMatch[1] : '').toLowerCase()
  const langLabel = lang ? (LANG_DISPLAY_MAP[lang] || lang.toUpperCase()) : 'CODE'

  // 优先解析显式 title="..." / title='...'，其次解析 VitePress 常用的 [filename]
  let title = ''
  const titleAttrMatch = trimmed.match(/\btitle\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s}\]]+))/i)
  if (titleAttrMatch) {
    title = (titleAttrMatch[1] ?? titleAttrMatch[2] ?? titleAttrMatch[3] ?? '').trim()
  } else {
    const bracketMatch = trimmed.match(/\[([^\]]+)\]/)
    if (bracketMatch) {
      title = bracketMatch[1].trim()
    }
  }

  // VitePress code-group 会给默认激活项的 token.info 末尾追加 " active"
  const isActive = /(?:^|\s)active(?:\s|$)/.test(trimmed)
  const isTwoslash = /(?:^|\s)twoslash(?:\s|$)/i.test(trimmed)
  const startMatch = trimmed.match(/=(\d+)/)
  const explicitStartLine = startMatch ? parseInt(startMatch[1], 10) : null

  return { lang, langLabel, title, isActive, isTwoslash, explicitStartLine }
}

/**
 * 将标题拆分为「可左侧省略的淡色目录前缀」与「永不截断的加粗文件名」
 */
function renderTitleContentHtml(displayTitle: string): string {
  const normalized = displayTitle.trim()
  const isPathLike =
    normalized.includes('/') && !/^https?:\/\//i.test(normalized) && !normalized.endsWith('/')

  if (!isPathLike) {
    return `<span class="vp-code-title-file">${escapeHtml(normalized)}</span>`
  }

  const slashIdx = normalized.lastIndexOf('/')
  const dirPart = normalized.slice(0, slashIdx)
  const filePart = normalized.slice(slashIdx + 1)

  if (!dirPart || !filePart) {
    return `<span class="vp-code-title-file">${escapeHtml(normalized)}</span>`
  }

  // 使用 <bdi> 包裹目录段配合 CSS direction: rtl，实现纯正左侧省略且不破坏字符顺序
  return (
    `<span class="vp-code-title-dir"><bdi>${escapeHtml(dirPart)}</bdi></span>` +
    `<span class="vp-code-title-sep">/</span>` +
    `<span class="vp-code-title-file">${escapeHtml(filePart)}</span>`
  )
}

/**
 * 向 <code> 标签注入 --vp-code-line-start 内联 CSS 变量，保障 SSR 首屏即展示真实源码行号
 */
function injectCodeLineStartVar(html: string, startLine: number): string {
  if (startLine <= 1) return html
  const cssVar = `--vp-code-line-start:${startLine - 1}`
  return html.replace(/(<pre\b[^>]*>\s*<code\b)([^>]*)(>)/, (match, prefix, attrs, suffix) => {
    if (/\bstyle="([^"]*)"/.test(attrs)) {
      const updated = attrs.replace(/\bstyle="([^"]*)"/, (_m: string, val: string) => {
        const clean = val.trim().replace(/;+$/, '')
        return `style="${clean ? `${clean};` : ''}${cssVar}"`
      })
      return `${prefix}${updated}${suffix}`
    }
    return `${prefix}${attrs} style="${cssVar}"${suffix}`
  })
}

/**
 * 修复 VitePress 内置 lineNumberPlugin 在结合 Twoslash 时因误用 indexOf("</code>")
 * 导致行号在第一个悬浮弹窗处提前截断的缺陷，并同步真实起始行号与主干代码行数
 */
function fixLineNumbersAndCount(
  output: string,
  token: Token,
  resolvedStartLine: number
): { html: string; lineCount: number } {
  const rawLines = token.content.replace(/\r\n/g, '\n').replace(/\n$/, '').split('\n').length
  const wrapperIdx = output.indexOf('<div class="line-numbers-wrapper"')

  if (wrapperIdx === -1) {
    return { html: output, lineCount: rawLines }
  }

  const codeBeforeWrapper = output.slice(0, wrapperIdx)

  // 排除 Twoslash 悬浮提示框 (<template v-slot:popper>...</template>) 内部包含的独立高亮代码行，仅统计主干代码行数
  const cleanCode = codeBeforeWrapper
    .replace(/<template\s+(?:v-slot:popper|#popper)[\s\S]*?<\/template>/g, '')
    .replace(/<span\s+class="[^"]*twoslash-floating[^"]*"[\s\S]*?<\/span>\s*<\/span>\s*<\/span>/g, '')

  const lineMatches = cleanCode.match(/class="line(?:\s+[^"]*)?"/g)
  const lineCount = lineMatches ? lineMatches.length : rawLines

  const lineNumbersCode = Array.from(
    { length: lineCount },
    (_, i) => `<span class="line-number">${i + resolvedStartLine}</span><br>`
  ).join('')

  let html = output.replace(
    /<div class="line-numbers-wrapper"[^>]*>[\s\S]*?<\/div>/,
    `<div class="line-numbers-wrapper" aria-hidden="true">${lineNumbersCode}</div>`
  )

  html = injectCodeLineStartVar(html, resolvedStartLine)

  return { html, lineCount }
}

/**
 * 向 markdown-it 实例注册代码块构建期增强规则
 */
export function enhanceMarkdownCodeBlocks(
  md: MarkdownIt,
  options?: CodeBlockEnhanceOptions
): void {
  // 1. 追踪 vp-code-group 容器深度，标记嵌套在代码组内的 fence（避免双层标题与双层边框）
  md.core.ruler.push('vp_code_group_meta', (state) => {
    let groupDepth = 0
    for (const token of state.tokens as Token[]) {
      if (token.type === 'container_code-group_open') {
        groupDepth++
      } else if (token.type === 'container_code-group_close') {
        groupDepth = Math.max(0, groupDepth - 1)
      } else if (token.type === 'fence' && groupDepth > 0) {
        token.meta = token.meta || {}
        token.meta.inCodeGroup = true
      }
    }
  })

  // 2. 包装 fence 渲染输出
  const defaultFence = md.renderer.rules.fence!
  md.renderer.rules.fence = (tokens, idx, mdOptions, env, self) => {
    const token = tokens[idx] as Token
    const rawInfo = token.info || ''
    const firstWord = rawInfo.trim().split(/\s+/)[0]

    // Mermaid / Markmap 专有图代码块保持原有自定义组件渲染链路
    if (firstWord === 'mermaid') {
      const key = `mermaid-${idx}`
      const code = encodeURIComponent(token.content)
      return `<Mermaid id="${key}" code="${code}" />\n`
    }
    if (firstWord === 'markmap') {
      const key = `markmap-${idx}`
      const code = encodeURIComponent(token.content)
      const heightMatch = rawInfo.match(/\bheight=([0-9]+(?:px|rem|em|vh|%))/)
      const heightAttr = heightMatch ? ` height="${heightMatch[1]}"` : ''
      return `<Markmap id="${key}" code="${code}"${heightAttr} />\n`
    }

    const { lang, langLabel, title, isActive, isTwoslash, explicitStartLine } = parseFenceMeta(rawInfo)
    const inCodeGroup = Boolean(token.meta?.inCodeGroup)
    const snippetMeta = resolveSnippetMeta(token, options)

    // 先由 VitePress 内置渲染器（含 snippetPlugin）生成高亮 HTML
    let output = defaultFence(tokens, idx, mdOptions, env, self)

    // 智能默认软换行判定：纯文本/Markdown/日志默认换行，跳过 ASCII 目录树与框线图，支持 wrap/nowrap 显式覆盖
    const hasAsciiTree = ASCII_DIAGRAM_RE.test(token.content)
    const forceNoWrap = /\bnowrap\b/i.test(rawInfo)
    const forceWrap = /\bwrap\b/i.test(rawInfo)
    const shouldAutoWrap = forceWrap || (AUTO_WRAP_LANGS.has(lang) && !hasAsciiTree && !forceNoWrap)

    if (shouldAutoWrap) {
      output = output.replace(
        /(<div\s+class="language-[^"]*)/,
        '$1 vp-code-wrap'
      )
    }

    // 真实起始行号优先级：围栏显式 =N > <<< # region 反查行号 > 默认 1
    const startLine = explicitStartLine ?? snippetMeta?.startLine ?? 1
    const { html: fixedHtml, lineCount } = fixLineNumbersAndCount(output, token, startLine)

    // 若未产出 VitePress 标准代码块包裹层，直接安全回退
    if (!/<div\s+class="language-/.test(fixedHtml)) {
      return fixedHtml
    }

    const endLine = startLine + Math.max(lineCount, 1) - 1
    const lineDigits = String(endLine).length
    const isRangeSlice = Boolean(snippetMeta && startLine > 1)
    const lineRangeText = isRangeSlice ? `L${startLine}–L${endLine}` : ''
    const displayTitle = title || snippetMeta?.relPath || ''
    const copyablePath = snippetMeta?.relPath || ''
    const sourceUrl = snippetMeta?.sourceBaseUrl
      ? `${snippetMeta.sourceBaseUrl}#L${startLine}-L${endLine}`
      : ''

    // 构建期同步标记 card 激活态，保障 vp-code-group 首项正常可见且切换 Tab 不错位
    const cardClasses = ['vp-code-card']
    if (isActive) cardClasses.push('active')
    if (inCodeGroup) cardClasses.push('is-in-group')

    const safeTitleAttr = escapeHtmlAttr(displayTitle)
    const safeCopyPathAttr = escapeHtmlAttr(copyablePath)
    const safeSourceUrlAttr = escapeHtmlAttr(sourceUrl)
    const safeLang = escapeHtmlAttr(lang || 'text')
    const safeLangLabel = escapeHtml(langLabel)
    const wrapLabel = shouldAutoWrap ? '切换为横向滚动（保留行号）' : '切换为自动换行'
    const showLineBadge = lineCount >= 12 || Boolean(displayTitle && !inCodeGroup)

    // 独立代码块有标题时显示智能拆分标题；仓内真实源码引用支持点击一键复制相对路径
    let titleHtml = ''
    if (displayTitle && !inCodeGroup) {
      const innerHtml = renderTitleContentHtml(displayTitle)
      if (copyablePath) {
        const btnTitle = escapeHtmlAttr(`点击复制路径：${copyablePath}`)
        titleHtml =
          `<button type="button" class="vp-code-title vp-code-title-btn" data-vp-code-copy-path="${safeCopyPathAttr}" title="${btnTitle}" aria-label="${btnTitle}">` +
            innerHtml +
            `<span class="vp-code-path-icons">${ICON_COPY_MINI}${ICON_CHECK_MINI}</span>` +
          `</button>`
      } else {
        titleHtml = `<span class="vp-code-title" title="${safeTitleAttr}">${innerHtml}</span>`
      }
    }

    const twoslashHtml = isTwoslash
      ? '<span class="vp-code-badge vp-code-badge-ts" title="支持 TypeScript 类型悬浮与编译期诊断">Twoslash</span>'
      : ''

    const rangeBadgeText = lineRangeText ? `${lineRangeText} · ${lineCount} 行` : `${lineCount} 行`
    const linesHtml = showLineBadge
      ? `<span class="vp-code-lines" title="源码行号范围">${escapeHtml(rangeBadgeText)}</span>`
      : ''

    const sourceLinkHtml = sourceUrl
      ? `<a class="vp-code-action-btn vp-code-source-link" href="${safeSourceUrlAttr}" target="_blank" rel="noopener noreferrer" aria-label="在 GitHub 查看完整源码" title="${escapeHtmlAttr(`在 GitHub 查看完整源码（${copyablePath} ${lineRangeText || `L1–L${endLine}`}）`)}">${ICON_EXTERNAL}</a>`
      : ''

    const headerHtml =
      `<div class="vp-code-header">` +
        `<div class="vp-code-header-meta">` +
          titleHtml +
          `<span class="vp-code-lang">${safeLangLabel}</span>` +
          twoslashHtml +
          linesHtml +
        `</div>` +
        `<div class="vp-code-actions">` +
          sourceLinkHtml +
          `<button type="button" class="vp-code-action-btn vp-code-expand-btn" data-vp-code-expand hidden aria-pressed="false" aria-label="展开全部代码" title="展开全部代码">` +
            ICON_EXPAND +
            `<span class="vp-code-btn-label">展开</span>` +
          `</button>` +
          `<button type="button" class="vp-code-action-btn vp-code-fullscreen-btn" data-vp-code-fullscreen hidden aria-label="全屏查看代码" title="全屏查看代码">` +
            ICON_FULLSCREEN +
            `<span class="vp-code-btn-label">全屏</span>` +
          `</button>` +
          `<button type="button" class="vp-code-action-btn vp-code-wrap-toggle${shouldAutoWrap ? ' is-active' : ''}" data-vp-code-wrap aria-pressed="${shouldAutoWrap ? 'true' : 'false'}" aria-label="${wrapLabel}" title="${wrapLabel}">` +
            ICON_WRAP +
          `</button>` +
          `<button type="button" class="vp-code-action-btn vp-code-copy-btn" data-vp-code-copy aria-label="复制代码" title="复制代码">` +
            ICON_COPY +
            ICON_CHECK +
          `</button>` +
        `</div>` +
      `</div>`

    return (
      `<div class="${cardClasses.join(' ')}"` +
      ` data-lang="${safeLang}"` +
      ` data-lang-label="${escapeHtmlAttr(langLabel)}"` +
      ` data-lines="${lineCount}"` +
      ` data-line-start="${startLine}"` +
      ` data-line-end="${endLine}"` +
      ` data-line-digits="${lineDigits}"` +
      (lineRangeText ? ` data-line-range="${escapeHtmlAttr(lineRangeText)}"` : '') +
      ` data-wrap="${shouldAutoWrap ? 'true' : 'false'}"` +
      ` data-expanded="false"` +
      (inCodeGroup ? ' data-in-group="true"' : '') +
      (displayTitle ? ` data-title="${safeTitleAttr}"` : '') +
      (copyablePath ? ` data-source-path="${safeCopyPathAttr}"` : '') +
      (sourceUrl ? ` data-source-url="${safeSourceUrlAttr}"` : '') +
      `>` +
      headerHtml +
      fixedHtml +
      `</div>\n`
    )
  }
}
