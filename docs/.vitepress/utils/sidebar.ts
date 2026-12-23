/**
 * 物理目录结构扫描与 Frontmatter 自动推导侧边栏工具函数
 * @author Ateng
 * @since 2026-09-25
 */

import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import type { DefaultTheme } from 'vitepress'

export interface AutoSidebarOptions {
  /**
   * 文档源根目录（绝对路径或相对于项目根目录的相对路径）
   * @default 'docs' 或当指定 locale 时为 'docs/<locale>'
   */
  srcDir?: string
  /**
   * 当前国际化语言标识（如 'root' 或 'en'）
   * @default 'root'
   */
  locale?: string
  /**
   * 路由基础前缀（如 '/en'）
   */
  baseRoute?: string
  /**
   * 需要忽略扫描的目录或文件名
   * @default ['.vitepress', 'public', 'node_modules', 'blog', 'adr', 'agents', 'en']
   */
  ignoreDirs?: string[]
  /**
   * 一级或二级分组中文标题映射表
   * @example { 'guide': '核心指引', 'components': '短代码组件库' }
   */
  groupTitles?: Record<string, string>
  /**
   * 手动精确覆盖的侧边栏映射表（覆盖自动扫描结果）
   */
  overrides?: DefaultTheme.SidebarMulti
  /**
   * 子分组是否默认折叠
   * @default false
   */
  defaultCollapsed?: boolean
}

export interface MarkdownMeta {
  title?: string
  sidebarTitle?: string
  order?: number
  hidden?: boolean
  collapsed?: boolean
}

export interface ScopedTrackDefinition {
  /**
   * 属于同一分域的二级目录名列表（如 ['01-foundations', '02-langgraph']）
   */
  dirs: string[]
}

/**
 * 解析单个 Markdown 文件的 Frontmatter 元数据与首个大标题
 *
 * @param filePath 物理文件绝对路径
 * @returns 提取的元数据对象
 */
export function parseMarkdownMeta(filePath: string): MarkdownMeta {
  try {
    const content = fs.readFileSync(filePath, 'utf-8')
    const match = content.match(/^---\r?\n([\s\S]*?)\r?\n---/)
    const meta: MarkdownMeta = {}

    // 1. 解析 Frontmatter 键值对
    if (match) {
      const yaml = match[1]
      for (const line of yaml.split('\n')) {
        const colonIdx = line.indexOf(':')
        if (colonIdx > 0) {
          const key = line.slice(0, colonIdx).trim()
          let val = line.slice(colonIdx + 1).trim()
          // 去除两端包裹的单双引号
          if ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'"))) {
            val = val.slice(1, -1)
          }

          if (key === 'order') {
            const cleaned = val.replace(/\s+#.*$/, '').trim()
            const parsed = Number(cleaned)
            if (cleaned !== '' && !Number.isNaN(parsed)) {
              meta.order = parsed
            }
          } else if (key === 'title') {
            meta.title = val
          } else if (key === 'sidebarTitle') {
            meta.sidebarTitle = val
          } else if (key === 'hidden') {
            meta.hidden = val === 'true'
          } else if (key === 'collapsed') {
            meta.collapsed = val === 'true'
          }
        }
      }
    }

    // 2. 若未显式声明 title，自动提取正文首个 # 大标题
    if (!meta.title) {
      const cleanBody = content.replace(/^---\r?\n[\s\S]*?\r?\n---/, '')
      const h1Match = cleanBody.match(/^#\s+(.+)$/m)
      if (h1Match) {
        meta.title = h1Match[1].trim()
      }
    }

    return meta
  } catch {
    return {}
  }
}

/**
 * 递归扫描特定章节目录，生成侧边栏条目列表
 *
 * @param currentDir 当前物理目录绝对路径
 * @param routePrefix 对应的 URL 路由前缀（如 '/guide/' 或 '/en/guide/'）
 * @param options 自动侧边栏参数
 * @returns VitePress 侧边栏条目数组
 */
export function scanDirectory(
  currentDir: string,
  routePrefix: string,
  options: AutoSidebarOptions,
  skipIndex = false
): DefaultTheme.SidebarItem[] {
  if (!fs.existsSync(currentDir)) return []
  const entries = fs.readdirSync(currentDir, { withFileTypes: true })
  const itemsWithOrder: Array<DefaultTheme.SidebarItem & { order: number; sortKey: string }> = []

  for (const entry of entries) {
    if (entry.name.startsWith('.') || entry.name.startsWith('_')) continue
    const fullPath = path.join(currentDir, entry.name)

    // 1. 处理 Markdown 文件
    if (entry.isFile() && entry.name.endsWith('.md')) {
      const baseName = entry.name.replace(/\.md$/, '')
      if (skipIndex && baseName === 'index') continue

      const meta = parseMarkdownMeta(fullPath)
      if (meta.hidden) continue

      const title = meta.sidebarTitle || meta.title || baseName
      const link = baseName === 'index' ? routePrefix : `${routePrefix}${baseName}`
      const order = meta.order !== undefined ? meta.order : 999

      itemsWithOrder.push({
        text: title,
        link,
        order,
        sortKey: entry.name,
      })
    }
    // 2. 递归处理子目录为二级折叠分组（将子目录 index.md 绑定至分组自身 link 避免子节点重复）
    else if (entry.isDirectory()) {
      const dirName = entry.name
      const subDirIndexPath = path.join(fullPath, 'index.md')
      const hasIndex = fs.existsSync(subDirIndexPath)
      const dirMeta = hasIndex ? parseMarkdownMeta(subDirIndexPath) : {}
      if (dirMeta.hidden) continue

      const subRoutePrefix = `${routePrefix}${dirName}/`
      const subItems = scanDirectory(fullPath, subRoutePrefix, options, hasIndex)
      if (subItems.length === 0 && !hasIndex) continue

      const dirTitle = dirMeta.sidebarTitle || dirMeta.title || options.groupTitles?.[dirName] || dirName
      const dirOrder = dirMeta.order !== undefined ? dirMeta.order : 999
      const isCollapsed = dirMeta.collapsed !== undefined ? dirMeta.collapsed : (options.defaultCollapsed ?? false)

      itemsWithOrder.push({
        text: dirTitle,
        ...(hasIndex ? { link: subRoutePrefix } : {}),
        collapsed: isCollapsed,
        ...(subItems.length > 0 ? { items: subItems } : {}),
        order: dirOrder,
        sortKey: dirName,
      })
    }
  }

  // 严格按 order 升序 + 物理文件名字典序稳定二级排序（避免跨操作系统顺序抖动）
  itemsWithOrder.sort((a, b) => a.order - b.order || a.sortKey.localeCompare(b.sortKey))

  // 剥离内部排序字段，返回标准 SidebarItem
  return itemsWithOrder.map(({ order: _order, sortKey: _sortKey, ...rest }) => rest)
}

/**
 * 自动推导并生成全站多模块侧边栏配置
 *
 * @param options 侧边栏自动化配置项
 * @returns VitePress 格式的 SidebarMulti 对象
 */
export function getAutoSidebar(options: AutoSidebarOptions = {}): DefaultTheme.SidebarMulti {
  const rootDir = process.cwd()
  const isRootLocale = !options.locale || options.locale === 'root'
  const defaultSrcDir = isRootLocale ? 'docs' : `docs/${options.locale}`
  let srcDir = path.resolve(rootDir, options.srcDir || defaultSrcDir)

  // 若默认基于 rootDir 解析不存在，降级通过当前模块所在目录向外回退
  if (!fs.existsSync(srcDir)) {
    try {
      const currentDir = path.dirname(fileURLToPath(import.meta.url))
      const fallbackDir = path.resolve(currentDir, '..', options.srcDir || defaultSrcDir)
      if (fs.existsSync(fallbackDir)) {
        srcDir = fallbackDir
      }
    } catch {
      // 保持当前 srcDir
    }
  }

  const localePrefix = options.baseRoute !== undefined
    ? options.baseRoute
    : (isRootLocale ? '' : `/${options.locale}`)

  const ignoreList = new Set([
    '.vitepress',
    'public',
    'node_modules',
    'blog',
    'adr',
    'agents',
    'diagrams',
    ...(isRootLocale ? ['en', 'v0'] : []),
    ...(options.ignoreDirs || []),
  ])

  const sidebarResult: DefaultTheme.SidebarMulti = {}

  if (!fs.existsSync(srcDir)) return sidebarResult

  const entries = fs.readdirSync(srcDir, { withFileTypes: true })

  for (const entry of entries) {
    if (!entry.isDirectory() || ignoreList.has(entry.name) || entry.name.startsWith('.')) {
      continue
    }

    const sectionDir = path.join(srcDir, entry.name)
    const routePrefix = `${localePrefix}/${entry.name}/`

    // 若用户显式提供了精确覆盖配置，优先采用
    if (options.overrides && options.overrides[routePrefix]) {
      sidebarResult[routePrefix] = options.overrides[routePrefix]
      continue
    }

    const sectionItems = scanDirectory(sectionDir, routePrefix, options)
    if (sectionItems.length > 0) {
      const sectionGroupTitle = options.groupTitles?.[entry.name] || entry.name
      sidebarResult[routePrefix] = [
        {
          text: sectionGroupTitle,
          items: sectionItems,
        },
      ]
    }
  }

  // 合并用户在 overrides 中定义的其他路由（如单独定义的特殊页面）
  if (options.overrides) {
    for (const [key, val] of Object.entries(options.overrides)) {
      if (!sidebarResult[key]) {
        sidebarResult[key] = val
      }
    }
  }

  return sidebarResult
}

/**
 * 为教程大目录（如 docs/guide）按顶栏分域拆分为多套独立精简侧边栏
 * 保持物理目录与既有 /guide/... URL 零变更，每个分域仅渲染所属篇章分组
 *
 * @param sectionName 顶层目录名（如 'guide'）
 * @param tracks 分域目录分组定义列表
 * @param options 自动侧边栏公共配置（如 groupTitles、defaultCollapsed）
 * @returns 以各二级目录路由前缀为键的 SidebarMulti 映射
 */
export function buildScopedSectionSidebars(
  sectionName: string,
  tracks: ScopedTrackDefinition[],
  options: AutoSidebarOptions = {}
): DefaultTheme.SidebarMulti {
  const rootDir = process.cwd()
  const isRootLocale = !options.locale || options.locale === 'root'
  const defaultSrcDir = isRootLocale ? 'docs' : `docs/${options.locale}`
  let srcDir = path.resolve(rootDir, options.srcDir || defaultSrcDir)

  if (!fs.existsSync(srcDir)) {
    try {
      const currentDir = path.dirname(fileURLToPath(import.meta.url))
      const fallbackDir = path.resolve(currentDir, '..', options.srcDir || defaultSrcDir)
      if (fs.existsSync(fallbackDir)) {
        srcDir = fallbackDir
      }
    } catch {
      // 保持当前 srcDir
    }
  }

  const localePrefix = options.baseRoute !== undefined
    ? options.baseRoute
    : (isRootLocale ? '' : `/${options.locale}`)
  const sectionDir = path.join(srcDir, sectionName)
  const sidebarResult: DefaultTheme.SidebarMulti = {}

  if (!fs.existsSync(sectionDir)) return sidebarResult

  for (const track of tracks) {
    const groups: DefaultTheme.SidebarItem[] = []

    for (const dirName of track.dirs) {
      const fullPath = path.join(sectionDir, dirName)
      if (!fs.existsSync(fullPath)) continue

      const subDirIndexPath = path.join(fullPath, 'index.md')
      const hasIndex = fs.existsSync(subDirIndexPath)
      const dirMeta = hasIndex ? parseMarkdownMeta(subDirIndexPath) : {}
      if (dirMeta.hidden) continue

      const subRoutePrefix = `${localePrefix}/${sectionName}/${dirName}/`
      const subItems = scanDirectory(fullPath, subRoutePrefix, options, hasIndex)
      if (subItems.length === 0 && !hasIndex) continue

      const dirTitle = dirMeta.sidebarTitle || dirMeta.title || options.groupTitles?.[dirName] || dirName
      const isCollapsed = dirMeta.collapsed !== undefined ? dirMeta.collapsed : (options.defaultCollapsed ?? false)

      groups.push({
        text: dirTitle,
        ...(hasIndex ? { link: subRoutePrefix } : {}),
        collapsed: isCollapsed,
        ...(subItems.length > 0 ? { items: subItems } : {}),
      })
    }

    if (groups.length > 0) {
      for (const dirName of track.dirs) {
        sidebarResult[`${localePrefix}/${sectionName}/${dirName}/`] = groups
      }
    }
  }

  return sidebarResult
}

