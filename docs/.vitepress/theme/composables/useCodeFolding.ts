/**
 * 代码块增强运行时协调 Composable
 * 负责卡片顶栏交互委托（软换行、原位展开全高、代理原生复制）、溢出按钮显隐同步、
 * 可滚动区域键盘焦点管理、Twoslash 安全行号兜底与开关实时响应。
 *
 * @author Ateng
 * @date 2026-12-21
 */

import { ref, onMounted, onUnmounted, watch, nextTick, type Ref } from 'vue'
import { useRoute } from 'vitepress'

const DESKTOP_MIN_WIDTH = 640
const DESKTOP_MAX_COLLAPSED_HEIGHT = 560
const FULLSCREEN_DESKTOP_LINE_THRESHOLD = 24
const FULLSCREEN_MOBILE_LINE_THRESHOLD = 18
/** 折叠死区容差：溢出低于约 5 行（120px）时直接自然展开，避免 25 行只多 1～2 行也要折起来 */
const COLLAPSE_GRACE_PX = 120

/**
 * 写入剪贴板（含无 Clipboard API 场景的 execCommand 降级）
 */
async function copyText(text: string): Promise<boolean> {
  if (typeof window === 'undefined') return false
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // 降级到传统 textarea 拷贝
  }

  const textarea = document.createElement('textarea')
  textarea.value = text
  textarea.setAttribute('readonly', '')
  textarea.style.contain = 'strict'
  textarea.style.position = 'fixed'
  textarea.style.left = '-9999px'
  document.body.appendChild(textarea)
  textarea.select()
  let ok = false
  try {
    ok = document.execCommand('copy')
  } finally {
    document.body.removeChild(textarea)
  }
  return ok
}

/**
 * 图标：展开与收起（仅在切换态更新 svg 内容）
 */
const EXPAND_SVG =
  '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<path d="m7 15 5 5 5-5"/><path d="m7 9 5-5 5 5"/>' +
  '</svg>'

const COLLAPSE_SVG =
  '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<path d="m7 20 5-5 5 5"/><path d="m7 4 5 5 5-5"/>' +
  '</svg>'

/**
 * 同步软换行按钮的可访问状态与提示文案
 */
function syncWrapButton(card: HTMLElement, block: HTMLElement) {
  const isWrapped = block.classList.contains('vp-code-wrap')
  card.dataset.wrap = isWrapped ? 'true' : 'false'
  const btn = card.querySelector<HTMLButtonElement>('[data-vp-code-wrap]')
  if (!btn) return
  const label = isWrapped ? '切换为横向滚动（保留行号）' : '切换为自动换行'
  btn.setAttribute('aria-pressed', String(isWrapped))
  btn.setAttribute('title', label)
  btn.setAttribute('aria-label', label)
  btn.classList.toggle('is-active', isWrapped)
}

/**
 * 同步展开/收起按钮的图标、文案与可访问状态
 */
function syncExpandButton(card: HTMLElement) {
  const isExpanded = card.dataset.expanded === 'true'
  const btn = card.querySelector<HTMLButtonElement>('[data-vp-code-expand]')
  if (!btn) return
  const label = isExpanded ? '收起代码高度' : '展开全部代码'
  btn.setAttribute('aria-pressed', String(isExpanded))
  btn.setAttribute('title', label)
  btn.setAttribute('aria-label', label)
  btn.classList.toggle('is-active', isExpanded)
  const text = isExpanded ? '收起' : '展开'
  btn.innerHTML = `${isExpanded ? COLLAPSE_SVG : EXPAND_SVG}<span class="vp-code-btn-label">${text}</span>`
}

/**
 * 精确统计主干代码行数，排除 Twoslash 悬浮浮层与 Popper 模板内部的行
 */
function countCodeLinesSafely(block: HTMLElement): number {
  const codeEl = block.querySelector<HTMLElement>('pre > code')
  if (!codeEl) return 0

  // 优先按直属 .line 节点统计（免疫 Twoslash 悬浮弹窗嵌套行）
  const directLines = Array.from(codeEl.children).filter(
    (child) => child instanceof HTMLElement && child.classList.contains('line')
  ).length
  if (directLines > 0) return directLines

  // 次选：过滤掉 floating/popper 容器内的 .line
  const allLines = codeEl.querySelectorAll('.line')
  let filteredCount = 0
  allLines.forEach((line) => {
    if (!line.closest('.twoslash-floating, .v-popper, .twoslash-popup-container')) {
      filteredCount++
    }
  })
  if (filteredCount > 0) return filteredCount

  // 兜底：克隆代码节点剥离浮层后再按换行切分
  const clone = codeEl.cloneNode(true) as HTMLElement
  clone.querySelectorAll('template, .twoslash-floating, .v-popper, .twoslash-popup-container').forEach((el) => el.remove())
  const normalized = (clone.textContent || '').replace(/\r\n/g, '\n').replace(/\n$/, '')
  return normalized ? normalized.split('\n').length : 0
}

/**
 * 校验单个代码块行号完整性与起始行号 CSS 变量（优先保留构建期注入的真实源码行号）
 */
function syncLineNumbers(card: HTMLElement, block: HTMLElement) {
  const codeEl = block.querySelector<HTMLElement>('pre > code')
  const wrapper = block.querySelector<HTMLElement>(':scope > .line-numbers-wrapper')
  const lineNumberNodes = wrapper ? wrapper.querySelectorAll('.line-number') : null
  const datasetStart = Number(card.dataset.lineStart || 0)
  const firstNumText = lineNumberNodes?.[0]?.textContent
  const wrapperStart = firstNumText && !Number.isNaN(Number(firstNumText)) ? Number(firstNumText) : 1
  const startNum = datasetStart > 0 ? datasetStart : wrapperStart

  if (codeEl && startNum !== 1) {
    codeEl.style.setProperty('--vp-code-line-start', String(startNum - 1))
  }

  if (!wrapper || !lineNumberNodes) return
  const safeLineCount = countCodeLinesSafely(block)
  if (safeLineCount > 0 && lineNumberNodes.length < safeLineCount) {
    let html = ''
    for (let i = 0; i < safeLineCount; i++) {
      html += `<span class="line-number">${startNum + i}</span><br>`
    }
    wrapper.innerHTML = html
  }
}

/**
 * 同步折叠态底部柔和渐隐提示（仅在限高折叠且未滚到底部时显示）
 */
function syncScrollHint(card: HTMLElement, block: HTMLElement) {
  const isCollapsible = card.dataset.collapsible === 'true'
  const isExpanded = card.dataset.expanded === 'true'
  if (!isCollapsible || isExpanded) {
    card.dataset.hasMoreBelow = 'false'
    return
  }
  const hasMoreBelow = block.scrollHeight - block.scrollTop - block.clientHeight > 8
  card.dataset.hasMoreBelow = hasMoreBelow ? 'true' : 'false'
}

/**
 * 根据实际渲染溢出与死区容差更新「展开 / 全屏」按钮显隐、渐隐提示及滚动容器键盘焦点
 */
function syncCardOverflow(card: HTMLElement, enhanceEnabled: boolean) {
  const block = card.querySelector<HTMLElement>(':scope > div[class*="language-"]')
  if (!block) return

  if (!enhanceEnabled) {
    block.removeAttribute('tabindex')
    card.dataset.hasMoreBelow = 'false'
    return
  }

  const expandBtn = card.querySelector<HTMLButtonElement>('[data-vp-code-expand]')
  const fullscreenBtn = card.querySelector<HTMLButtonElement>('[data-vp-code-fullscreen]')
  const isDesktop = window.innerWidth >= DESKTOP_MIN_WIDTH
  const isExpanded = card.dataset.expanded === 'true'
  const lines = Number(card.dataset.lines || 0)

  // 隐藏中的 Tab（vp-code-group 非激活项）先保留基于行数的全屏入口，待可见后由 ResizeObserver 精确刷新
  const isHidden = block.clientWidth === 0 && block.clientHeight === 0
  if (isHidden) {
    if (expandBtn) expandBtn.hidden = !isExpanded
    if (fullscreenBtn) {
      const threshold = isDesktop ? FULLSCREEN_DESKTOP_LINE_THRESHOLD : FULLSCREEN_MOBILE_LINE_THRESHOLD
      fullscreenBtn.hidden = lines < threshold
    }
    card.dataset.hasMoreBelow = 'false'
    return
  }

  // 直接以桌面端限高基线比较自然高度，避免在「限高 ↔ 取消限高」间反复切换触发 ResizeObserver 抖动
  const isUnconstrained = isExpanded || card.dataset.collapsible === 'false'
  const naturalHeight = block.scrollHeight
  const verticalOverflow = isUnconstrained
    ? naturalHeight - DESKTOP_MAX_COLLAPSED_HEIGHT
    : block.scrollHeight - block.clientHeight
  const hasVerticalOverflow = verticalOverflow > 2
  const exceedsCollapseGrace = verticalOverflow > COLLAPSE_GRACE_PX
  const hasHorizontalOverflow = block.scrollWidth > block.clientWidth + 4

  // 仅当溢出明显超过死区容差（或用户已手动展开）时启用限高折叠与「展开」按钮
  const shouldCollapse = isDesktop && (exceedsCollapseGrace || isExpanded)
  const nextCollapsible = shouldCollapse ? 'true' : 'false'
  if (card.dataset.collapsible !== nextCollapsible) {
    card.dataset.collapsible = nextCollapsible
  }

  if (expandBtn) {
    expandBtn.hidden = !shouldCollapse
  }

  if (fullscreenBtn) {
    const threshold = isDesktop ? FULLSCREEN_DESKTOP_LINE_THRESHOLD : FULLSCREEN_MOBILE_LINE_THRESHOLD
    fullscreenBtn.hidden = !(
      exceedsCollapseGrace ||
      hasHorizontalOverflow ||
      isExpanded ||
      lines >= threshold
    )
  }

  // 同步折叠态底部渐隐遮罩
  syncScrollHint(card, block)

  // 仅当容器存在实际滚动溢出时赋予键盘焦点，避免短代码块增加无效 Tab 焦点
  const isActuallyScrollable =
    (shouldCollapse && !isExpanded && hasVerticalOverflow) || hasHorizontalOverflow
  if (isActuallyScrollable) {
    const labelBase = card.dataset.title || card.dataset.langLabel || '代码块'
    block.setAttribute('tabindex', '0')
    block.setAttribute('role', 'region')
    block.setAttribute('aria-label', `${labelBase}（可滚动代码区域）`)
  } else {
    block.removeAttribute('tabindex')
    block.removeAttribute('role')
    block.removeAttribute('aria-label')
  }
}

/**
 * 挂载代码块增强运行时控制器（兼容无参调用与响应式开关 Ref）
 */
export function useCodeFolding(enabled?: Ref<boolean>) {
  const isEnabled = enabled ?? ref(true)
  const route = useRoute()

  let docObserver: MutationObserver | null = null
  let resizeObserver: ResizeObserver | null = null
  let rafId: number | null = null
  let isSyncing = false
  const copyTimerMap = new WeakMap<HTMLButtonElement, ReturnType<typeof setTimeout>>()
  const boundScrollBlocks = new WeakSet<HTMLElement>()

  /**
   * 给可滚动代码容器绑定轻量被动 scroll 监听，实时更新底部渐隐提示
   */
  const bindScrollListener = (card: HTMLElement, block: HTMLElement) => {
    if (boundScrollBlocks.has(block)) return
    boundScrollBlocks.add(block)
    block.addEventListener(
      'scroll',
      () => {
        if (!isEnabled.value) return
        syncScrollHint(card, block)
      },
      { passive: true }
    )
  }

  /**
   * 将开关状态实时同步至根元素 data 属性，驱动 CSS 无闪烁响应全局与单页 Frontmatter 覆盖
   */
  const syncRootFlag = () => {
    if (typeof document === 'undefined') return
    document.documentElement.dataset.vpCodeEnhance = isEnabled.value ? 'on' : 'off'
  }

  /**
   * 全量扫描当前页面所有代码卡片
   */
  const scanAllCards = () => {
    if (typeof window === 'undefined' || isSyncing) return
    isSyncing = true
    try {
      syncRootFlag()
      const cards = document.querySelectorAll<HTMLElement>('.vp-doc .vp-code-card')
      resizeObserver?.disconnect()

      cards.forEach((card) => {
        const block = card.querySelector<HTMLElement>(':scope > div[class*="language-"]')
        if (!block) return
        syncLineNumbers(card, block)
        syncWrapButton(card, block)
        syncExpandButton(card)
        bindScrollListener(card, block)
        syncCardOverflow(card, isEnabled.value)
        if (isEnabled.value) {
          resizeObserver?.observe(block)
        }
      })
    } finally {
      isSyncing = false
    }
  }

  /**
   * 合并帧内高频刷新请求
   */
  const scheduleScan = () => {
    if (typeof window === 'undefined') return
    if (rafId !== null) cancelAnimationFrame(rafId)
    rafId = requestAnimationFrame(() => {
      rafId = null
      scanAllCards()
    })
  }

  /**
   * 全站统一事件委托：处理软换行、展开/收起、代理复制与代码组 Tab 切换后的溢出刷新
   */
  const handleDocumentClick = (event: MouseEvent) => {
    if (!isEnabled.value) return
    const target = event.target as HTMLElement | null
    if (!target) return

    // 0. 点击标题一键复制仓内相对路径（方便 IDE Ctrl+P / 终端直达）
    const copyPathBtn = target.closest<HTMLButtonElement>('[data-vp-code-copy-path]')
    if (copyPathBtn) {
      const sourcePath = copyPathBtn.dataset.vpCodeCopyPath
      if (sourcePath) {
        event.preventDefault()
        void copyText(sourcePath).then((ok) => {
          if (!ok) return
          copyPathBtn.classList.add('is-copied')
          const copiedLabel = `已复制路径：${sourcePath}`
          copyPathBtn.setAttribute('title', copiedLabel)
          copyPathBtn.setAttribute('aria-label', copiedLabel)
          const prevTimer = copyTimerMap.get(copyPathBtn)
          if (prevTimer) clearTimeout(prevTimer)
          const timer = setTimeout(() => {
            copyPathBtn.classList.remove('is-copied')
            const originLabel = `点击复制路径：${sourcePath}`
            copyPathBtn.setAttribute('title', originLabel)
            copyPathBtn.setAttribute('aria-label', originLabel)
            copyTimerMap.delete(copyPathBtn)
          }, 1800)
          copyTimerMap.set(copyPathBtn, timer)
        })
      }
      return
    }

    // 1. 软换行切换（仅作用于当前代码块，不全局污染）
    const wrapBtn = target.closest<HTMLButtonElement>('[data-vp-code-wrap]')
    if (wrapBtn) {
      const card = wrapBtn.closest<HTMLElement>('.vp-code-card')
      const block = card?.querySelector<HTMLElement>(':scope > div[class*="language-"]')
      if (card && block) {
        event.preventDefault()
        block.classList.toggle('vp-code-wrap')
        syncWrapButton(card, block)
        requestAnimationFrame(() => syncCardOverflow(card, isEnabled.value))
      }
      return
    }

    // 2. 原位展开全高 / 收起（收起时若顶部滚出视口，平滑回滚防跳跃）
    const expandBtn = target.closest<HTMLButtonElement>('[data-vp-code-expand]')
    if (expandBtn) {
      const card = expandBtn.closest<HTMLElement>('.vp-code-card')
      if (card) {
        event.preventDefault()
        const nextExpanded = card.dataset.expanded !== 'true'
        card.dataset.expanded = nextExpanded ? 'true' : 'false'
        syncExpandButton(card)

        if (!nextExpanded) {
          const rect = card.getBoundingClientRect()
          const navOffset = 76
          if (rect.top < navOffset) {
            const prefersReduced =
              typeof window.matchMedia === 'function' &&
              window.matchMedia('(prefers-reduced-motion: reduce)').matches
            card.scrollIntoView({
              behavior: prefersReduced ? 'auto' : 'smooth',
              block: 'start',
            })
          }
        }

        requestAnimationFrame(() => syncCardOverflow(card, isEnabled.value))
      }
      return
    }

    // 3. 代理复制按钮：触发同卡片内原生 button.copy，100% 复用 VitePress diff 清洗与 Shell 提示符剥离
    const copyBtn = target.closest<HTMLButtonElement>('[data-vp-code-copy]')
    if (copyBtn) {
      const card = copyBtn.closest<HTMLElement>('.vp-code-card')
      const nativeCopyBtn = card?.querySelector<HTMLButtonElement>(':scope > div[class*="language-"] > button.copy')
      if (nativeCopyBtn) {
        event.preventDefault()
        nativeCopyBtn.click()
        copyBtn.classList.add('is-copied')
        copyBtn.setAttribute('aria-label', '已复制代码')
        copyBtn.setAttribute('title', '已复制代码')
        const prevTimer = copyTimerMap.get(copyBtn)
        if (prevTimer) clearTimeout(prevTimer)
        const timer = setTimeout(() => {
          copyBtn.classList.remove('is-copied')
          copyBtn.setAttribute('aria-label', '复制代码')
          copyBtn.setAttribute('title', '复制代码')
          copyTimerMap.delete(copyBtn)
        }, 2000)
        copyTimerMap.set(copyBtn, timer)
      }
      return
    }

    // 4. vp-code-group 切换标签后，重新测量当前组内激活卡片的溢出态
    if (target.matches('.vp-code-group input')) {
      requestAnimationFrame(() => {
        const group = target.closest('.vp-code-group')
        group?.querySelectorAll<HTMLElement>('.vp-code-card').forEach((card) => {
          syncCardOverflow(card, isEnabled.value)
        })
      })
    }
  }

  const handleResize = () => {
    if (!isEnabled.value) return
    scheduleScan()
  }

  onMounted(() => {
    if (typeof window === 'undefined') return
    syncRootFlag()
    document.addEventListener('click', handleDocumentClick)
    window.addEventListener('resize', handleResize, { passive: true })

    if (typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver((entries) => {
        if (!isEnabled.value) return
        for (const entry of entries) {
          const card = (entry.target as HTMLElement).closest<HTMLElement>('.vp-code-card')
          if (card) syncCardOverflow(card, true)
        }
      })
    }

    nextTick(() => {
      scanAllCards()

      const docEl = document.querySelector('.vp-doc')
      if (docEl && typeof MutationObserver !== 'undefined') {
        docObserver = new MutationObserver((mutations) => {
          const hasRelevantChange = mutations.some(
            (m) =>
              m.type === 'childList' &&
              Array.from(m.addedNodes).some(
                (n) =>
                  n instanceof HTMLElement &&
                  (n.classList.contains('vp-code-card') || Boolean(n.querySelector('.vp-code-card')))
              )
          )
          if (hasRelevantChange) scheduleScan()
        })
        docObserver.observe(docEl, { childList: true, subtree: true })
      }
    })
  })

  watch(isEnabled, () => {
    syncRootFlag()
    nextTick(() => scheduleScan())
  })

  watch(
    () => route.path,
    () => {
      nextTick(() => scheduleScan())
    }
  )

  onUnmounted(() => {
    if (typeof window === 'undefined') return
    document.removeEventListener('click', handleDocumentClick)
    window.removeEventListener('resize', handleResize)
    if (rafId !== null) {
      cancelAnimationFrame(rafId)
      rafId = null
    }
    docObserver?.disconnect()
    docObserver = null
    resizeObserver?.disconnect()
    resizeObserver = null
  })
}
