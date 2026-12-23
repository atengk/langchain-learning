/**
 * VitePress 站点核心配置
 * @author Ateng
 * @since 2026-12-18
 */

import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vitepress'
import { withPwa } from '@vite-pwa/vitepress'
import UnoCSS from 'unocss/vite'
import { transformerTwoslash } from '@shikijs/vitepress-twoslash'
import { buildScopedSectionSidebars, getAutoSidebar } from './utils/sidebar'
import { enhanceMarkdownTables } from './utils/markdown-tables'
import { enhanceMarkdownCodeBlocks } from './utils/markdown-code-blocks'

/**
 * 规范化站点部署基础路径，确保首尾均包含斜杠且避免空值拼出双斜杠
 *
 * @param raw 原始路径配置
 * @returns 规范化后的基础路径
 */
function normalizeBase(raw?: string): string {
  const trimmed = (raw || '').trim()
  if (!trimmed || trimmed === '/') return '/'
  const withLeading = trimmed.startsWith('/') ? trimmed : `/${trimmed}`
  return withLeading.endsWith('/') ? withLeading : `${withLeading}/`
}

const base = normalizeBase(
  process.env.BASE_PATH || (process.env.CI ? '/langchain-learning/' : '/')
)

/**
 * Zenith 旗舰级特性开关矩阵 (Zenith Feature Switches)
 * 遵循极简与渐进式原则，统一管控全站所有特性开闭与默认状态 (Opt-in / Opt-out)
 */
const zenithConfig = {
  // 1. 进阶/特定场景特性（默认关闭，按需开启）
  i18n: false,              // 国际化多语言矩阵：纯中文教程站，关闭语言切换
  versionSwitcher: false,   // 多版本管理与归档横幅：单主线教程，默认关闭
  helpful: false,           // 文档有用度评价 (<VpHelpful>)：默认关闭
  zenModeToggle: false,     // 右下角专注模式悬浮球 (<ZenModeToggle>)：默认关闭（仍支持 Alt+Z）
  contributors: false,      // 开源贡献者致谢流 (<VpContributors>)：默认关闭
  themePicker: false,       // 顶栏主题强调色盘选择器 (<VpThemePicker>)：默认关闭（Ctrl+K 中可切换）
  banner: false,            // 顶部全宽公告通知横幅 (<VpBanner>)：默认关闭
  pwaStatus: false,         // PWA 离线运行感知与安装横幅 (<VpPwaStatus>)：默认关闭
  blog: false,              // 博客系统与顶栏导航入口：本项目无博客专栏，关闭

  // 2. 旗舰体验特性（默认开启）
  commandPalette: true,     // 全局快捷命令中心浮层 (<VpCommandPalette>)
  imageLightbox: true,      // 正文插图高清交互灯箱（双模图自动去重）
  readingMetrics: true,     // 阅读认知指标（字数与预计耗时 DocMeta）
  readingProgressBar: true, // 页面顶部流光阅读进度条 (<ReadingProgressBar>)
  linkPreview: true,        // 站内内链卡片悬浮预览 (<VpLinkPreview>)
  keyboardShortcuts: true,  // 全键盘极客导航与速查浮层 (<VpShortcutsModal>)
  codeFolding: true,        // 增强代码块容器（卡片顶栏、560px 限高滚动、软换行、展开全高与全屏弹窗，保留旧键名向下兼容）
  zenMode: true,            // 沉浸式专注阅读模式（Alt+Z / 顶部感应胶囊）
}

export default withPwa(defineConfig({
  title: 'LangChain Learning',
  description: '面向工程开发者的 LangChain 与 LangGraph 生产级 AI Agent 渐进式实战教程',
  lang: 'zh-CN',
  base,
  srcExclude: ['adr/**', 'agents/**', 'diagrams/**'],

  vue: {
    template: {
      compilerOptions: {
        // 允许 Vue 资产处理器识别自定义多媒体组件路径（配合组件内 withBase 兜底子路径）
        transformAssetUrls: {
          img: ['src'],
          source: ['src'],
          video: ['src', 'poster'],
          image: ['xlink:href', 'href'],
          use: ['xlink:href', 'href'],
          VpImage: ['src', 'light', 'dark'],
          VpVideo: ['src', 'poster'],
        },
      },
    },
  },

  pwa: {
    outDir: '.vitepress/dist',
    registerType: 'autoUpdate',
    includeAssets: ['logo.svg'],
    manifest: {
      id: base,
      name: 'LangChain Learning - 生产级 AI Agent 实战教程',
      short_name: 'LangChain',
      description: '面向工程开发者的 LangChain、LangGraph、MCP 与 Deep Agents 渐进式实战教程',
      theme_color: '#0f766e',
      background_color: '#0f172a',
      display: 'standalone',
      orientation: 'portrait',
      start_url: base,
      scope: base,
      lang: 'zh-CN',
      categories: ['documentation', 'education', 'developer'],
      icons: [
        {
          src: `${base}logo.svg`,
          sizes: 'any',
          type: 'image/svg+xml',
          purpose: 'any',
        },
        {
          src: `${base}logo.svg`,
          sizes: 'any',
          type: 'image/svg+xml',
          purpose: 'maskable',
        },
      ],
    },
    workbox: {
      // 排除高分位图（png/webp）进入预缓存以免触碰 Workbox 2MiB 单文件上限，统一交由运行时 images-cache 接管
      globPatterns: ['**/*.{css,js,html,svg,ico,txt,woff2}'],
      maximumFileSizeToCacheInBytes: 4 * 1024 * 1024,
      runtimeCaching: [
        {
          urlPattern: ({ request }) =>
            request.destination === 'style' ||
            request.destination === 'script' ||
            request.destination === 'worker',
          handler: 'StaleWhileRevalidate',
          options: {
            cacheName: 'static-resources',
            expiration: {
              maxEntries: 120,
              maxAgeSeconds: 30 * 24 * 60 * 60,
            },
            cacheableResponse: {
              statuses: [0, 200],
            },
          },
        },
        {
          urlPattern: ({ request }) => request.destination === 'image',
          handler: 'CacheFirst',
          options: {
            cacheName: 'images-cache',
            expiration: {
              maxEntries: 160,
              maxAgeSeconds: 60 * 24 * 60 * 60,
            },
            cacheableResponse: {
              statuses: [0, 200],
            },
          },
        },
      ],
    },
    experimental: {
      includeAllowlist: true,
    },
  },

  markdown: {
    math: true,
    lineNumbers: true,
    codeTransformers: [
      transformerTwoslash(),
    ],
    config(md) {
      enhanceMarkdownTables(md)
      enhanceMarkdownCodeBlocks(md, {
        repoRoot: path.resolve(fileURLToPath(new URL('../..', import.meta.url))),
        sourceRepoUrl: 'https://github.com/atengk/langchain-learning/blob/main',
      })
    },
  },

  sitemap: {
    hostname: 'https://atengk.github.io/langchain-learning',
  },

  head: [
    ['meta', { name: 'theme-color', content: '#0f766e' }],
    ['link', { rel: 'icon', href: `${base}logo.svg` }],
    ['link', { rel: 'apple-touch-icon', href: `${base}logo.svg` }],
    ['meta', { name: 'mobile-web-app-capable', content: 'yes' }],
    ['meta', { name: 'apple-mobile-web-app-capable', content: 'yes' }],
    ['meta', { name: 'apple-mobile-web-app-status-bar-style', content: 'black-translucent' }],
    ['meta', { name: 'apple-mobile-web-app-title', content: 'LangChain Learning' }],
    ['meta', { name: 'keywords', content: 'LangChain, LangGraph, Deep Agents, MCP, AI Agent, Python, 实战教程' }],
    ['meta', { property: 'og:type', content: 'website' }],
    ['meta', { property: 'og:locale', content: 'zh_CN' }],
    ['meta', { property: 'og:title', content: 'LangChain Learning - 生产级 AI Agent 实战教程' }],
    ['meta', { property: 'og:site_name', content: 'LangChain Learning' }],
    ['meta', { property: 'og:description', content: '面向工程开发者的 LangChain、LangGraph、MCP 与 Deep Agents 渐进式 AI Agent 实战教程仓库' }],
    ['meta', { name: 'twitter:card', content: 'summary_large_image' }],
    // 注入防闪烁 (Anti-FOUC) 极速色盘恢复内联脚本
    ['script', {}, `(function(){try{var p=localStorage.getItem('zenith-theme-palette-v2');if(p&&p!=='teal'){document.documentElement.dataset.themePalette=p;}}catch(e){}})();`],
  ],

  themeConfig: {
    siteTitle: 'LangChain Learning',
    logo: '/logo.svg',

    // Zenith 特性全局开关矩阵（支持页面级 Frontmatter 局部覆写）
    zenith: zenithConfig,

    socialLinks: [
      { icon: 'github', link: 'https://github.com/atengk/langchain-learning' },
    ],

    // Giscus 评论系统配置（默认静默，按需启用后填入真实仓库 ID）
    giscus: {
      enabled: false,
      repo: 'atengk/langchain-learning',
      repoId: '',
      category: 'General',
      categoryId: '',
      mapping: 'pathname',
      strict: '0',
      reactionsEnabled: '1',
      emitMetadata: '0',
      inputPosition: 'top',
      lang: 'zh-CN',
      loading: 'lazy',
    },

    // 本地离线全文检索中英分词配置
    search: {
      provider: 'local',
      options: {
        locales: {
          root: {
            translations: {
              button: {
                buttonText: '搜索文档',
                buttonAriaLabel: '搜索文档',
              },
              modal: {
                displayDetails: '显示详细列表',
                resetButtonTitle: '重置搜索',
                backButtonTitle: '关闭搜索',
                noResultsText: '无法找到相关结果',
                footer: {
                  selectText: '选择',
                  selectKeyAriaLabel: '回车键',
                  navigateText: '切换',
                  navigateUpKeyAriaLabel: '向上箭头',
                  navigateDownKeyAriaLabel: '向下箭头',
                  closeText: '关闭',
                  closeKeyAriaLabel: '退出键',
                },
              },
            },
          },
        },
        miniSearch: {
          options: {
            tokenize(text) {
              if (typeof text !== 'string') return []
              if (/[\u4e00-\u9fa5]/.test(text) && typeof Intl !== 'undefined' && Intl.Segmenter) {
                const segmenter = new Intl.Segmenter('zh-CN', { granularity: 'word' })
                const tokens: string[] = []
                for (const { segment } of segmenter.segment(text)) {
                  const s = segment.trim()
                  if (s) tokens.push(s.toLowerCase())
                }
                return tokens
              }
              return text.toLowerCase().split(/[\s,./\\;:'"[\]{}|`~!@#$%^&*()_+\-=?<>]+/).filter(Boolean)
            },
          },
          searchOptions: {
            fuzzy: 0.2,
            prefix: true,
            boost: { title: 4, text: 2, titles: 1 },
          },
        },
      },
    },

    footer: {
      message: '基于 Apache-2.0 协议开源发布',
      copyright: 'Copyright © 2026-present LangChain Learning',
    },
  },

  // 跨分域边界页补齐连贯的上一篇 / 下一篇链路，确保全课程 28 页仍可一路顺读
  transformPageData(pageData) {
    const crossTrackLinks: Record<
      string,
      { prev?: false | { text: string; link: string }; next?: false | { text: string; link: string } }
    > = {
      'guide/getting-started.md': {
        prev: false,
        next: { text: '第 1 篇 · LangChain v1 原语与单 Agent', link: '/guide/01-foundations/' },
      },
      'guide/01-foundations/index.md': {
        prev: { text: '环境准备与全景路线', link: '/guide/getting-started' },
      },
      'guide/02-langgraph/07-long-term-memory.md': {
        next: { text: '第 3 篇 · Agentic RAG 与 MCP 生态', link: '/guide/03-rag-and-mcp/' },
      },
      'guide/03-rag-and-mcp/index.md': {
        prev: { text: 'Lab 07 · 跨线程长期记忆 Store', link: '/guide/02-langgraph/07-long-term-memory' },
      },
      'guide/04-multi-agent/13-deep-agents.md': {
        next: { text: '第 5 篇 · 可观测性、评测与服务化', link: '/guide/05-production/' },
      },
      'guide/05-production/index.md': {
        prev: { text: 'Lab 13 · 深度智能体与 Skills', link: '/guide/04-multi-agent/13-deep-agents' },
      },
      'guide/05-production/16-serving-and-resilience.md': {
        next: { text: '第 6 篇 · 综合实战 OpsPilot', link: '/guide/06-capstone/' },
      },
      'guide/06-capstone/index.md': {
        prev: { text: 'Lab 16 · SSE 网关与弹性护栏', link: '/guide/05-production/16-serving-and-resilience' },
      },
    }

    const linkOverride = crossTrackLinks[pageData.relativePath]
    if (linkOverride) {
      if (linkOverride.prev !== undefined && pageData.frontmatter.prev === undefined) {
        pageData.frontmatter.prev = linkOverride.prev
      }
      if (linkOverride.next !== undefined && pageData.frontmatter.next === undefined) {
        pageData.frontmatter.next = linkOverride.next
      }
    }
  },

  locales: {
    root: {
      label: '简体中文',
      lang: 'zh-CN',
      title: 'LangChain Learning',
      description: '面向工程开发者的 LangChain 与 LangGraph 生产级 AI Agent 渐进式实战教程',
      themeConfig: {
        nav: [
          { text: '起步', link: '/guide/getting-started', activeMatch: '^/guide/getting-started' },
          { text: '核心基础', link: '/guide/01-foundations/', activeMatch: '^/guide/(01-foundations|02-langgraph)/' },
          { text: '检索与协作', link: '/guide/03-rag-and-mcp/', activeMatch: '^/guide/(03-rag-and-mcp|04-multi-agent)/' },
          { text: '生产部署', link: '/guide/05-production/', activeMatch: '^/guide/05-production/' },
          { text: '综合实战', link: '/guide/06-capstone/', activeMatch: '^/guide/06-capstone/' },
          { text: '工程参考', link: '/reference/env-contract', activeMatch: '^/reference/' },
        ],
        sidebar: {
          ...getAutoSidebar({
            locale: 'root',
            ignoreDirs: ['guide'],
            groupTitles: {
              reference: '工程参考与速查',
            },
          }),
          ...buildScopedSectionSidebars(
            'guide',
            [
              { dirs: ['01-foundations', '02-langgraph'] },
              { dirs: ['03-rag-and-mcp', '04-multi-agent'] },
              { dirs: ['05-production'] },
              { dirs: ['06-capstone'] },
            ],
            {
              locale: 'root',
              groupTitles: {
                '01-foundations': '第 1 篇 · 单 Agent 与原语',
                '02-langgraph': '第 2 篇 · LangGraph 内核',
                '03-rag-and-mcp': '第 3 篇 · RAG 与 MCP 生态',
                '04-multi-agent': '第 4 篇 · 多智能体协作',
                '05-production': '第 5 篇 · 观测、评测与服务化',
                '06-capstone': '第 6 篇 · 综合实战 OpsPilot',
              },
            }
          ),
        },
        editLink: {
          pattern: 'https://github.com/atengk/langchain-learning/edit/main/docs/:path',
          text: '在 GitHub 上编辑此页',
        },
        docFooter: {
          prev: '上一篇',
          next: '下一篇',
        },
        outline: {
          level: [2, 3],
          label: '本页大纲',
        },
        lastUpdated: {
          text: '最后更新于',
          formatOptions: {
            dateStyle: 'short',
            timeStyle: 'medium',
          },
        },
        returnToTopLabel: '返回顶部',
        sidebarMenuLabel: '目录菜单',
        darkModeSwitchLabel: '深浅主题',
        lightModeSwitchTitle: '切换为浅色模式',
        darkModeSwitchTitle: '切换为深色模式',
        skipToContentLabel: '跳转至正文',
        langMenuLabel: '切换语言',
        notFound: {
          title: '页面不存在',
          quote: '抱歉，您访问的教程页面暂未就绪或已迁移。',
          linkLabel: '返回首页',
          linkText: '返回首页',
        },
      },
    },
  },

  vite: {
    plugins: [
      UnoCSS(),
    ],
  },
}))
