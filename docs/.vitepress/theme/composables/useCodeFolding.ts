/**
 * 代码块自适应、行号健康维护与一键软换行切换 Composable
 * 确保代码块行号对齐、文本类长行零溢出阅读，并为所有代码块提供软换行开关
 * @author Ateng
 * @since 2026-09-25
 */

import { onMounted, onUnmounted, watch, nextTick } from 'vue'
import { useRoute } from 'vitepress'

const AUTO_WRAP_LANG_RE = /\blanguage-(text|plaintext|txt|markdown|md|log)\b/
const ASCII_DIAGRAM_RE = /[├└│─┌┐┘═╔╚╗╝]/
const WRAP_TOGGLE_SELECTOR = ':scope > button.vp-code-wrap-toggle'

/**
 * 更新软换行切换按钮的可访问状态与提示文案
 */
function syncWrapButtonState(block: HTMLElement, btn: HTMLButtonElement) {
  const isWrapped = block.classList.contains('vp-code-wrap')
  const label = isWrapped ? '切换为横向滚动（保留行号）' : '切换为自动换行'
  btn.setAttribute('aria-pressed', String(isWrapped))
  btn.setAttribute('title', label)
  btn.setAttribute('aria-label', label)
  btn.classList.toggle('is-active', isWrapped)
}

/**
 * 挂载代码块自适应、行号修复与自动换行切换按钮
 */
export function useCodeFolding() {
  const route = useRoute()
  let observer: MutationObserver | null = null
  let isSyncing = false

  /**
   * 扫描并校验页面内所有代码块的行号完整性与换行切换按钮
   */
  const scanAndSyncCodeBlocks = () => {
    if (typeof window === 'undefined' || isSyncing) return
    isSyncing = true

    try {
      const codeBlocks = document.querySelectorAll<HTMLElement>('.vp-doc div[class*="language-"]')
      codeBlocks.forEach((block) => {
        // 1. 兜底检测：对运行时动态插入的纯文本块补齐软换行（跳过 ASCII 目录树/框线图）
        const codeElement = block.querySelector('pre > code')
        if (!block.dataset.vpWrapInit) {
          block.dataset.vpWrapInit = '1'
          if (
            !block.classList.contains('vp-code-wrap') &&
            AUTO_WRAP_LANG_RE.test(block.className) &&
            !ASCII_DIAGRAM_RE.test(codeElement?.textContent || '')
          ) {
            block.classList.add('vp-code-wrap')
          }
        }

        // 2. 注入轻量化「自动换行 / 横向滚动」切换按钮（置于 span.lang 之后，不破坏 VitePress 原生 button.copy + span.lang 相邻选择器）
        let wrapBtn = block.querySelector<HTMLButtonElement>(WRAP_TOGGLE_SELECTOR)
        if (!wrapBtn && block.querySelector(':scope > button.copy')) {
          wrapBtn = document.createElement('button')
          wrapBtn.type = 'button'
          wrapBtn.className = 'vp-code-wrap-toggle'
          wrapBtn.addEventListener('click', (e) => {
            e.stopPropagation()
            block.classList.toggle('vp-code-wrap')
            syncWrapButtonState(block, wrapBtn!)
          })
          block.appendChild(wrapBtn)
        }
        if (wrapBtn) {
          syncWrapButtonState(block, wrapBtn)
        }

        // 3. 同步自定义起始行号至 CSS 变量（兼容软换行模式下 .line::before 计数器）
        const wrapper = block.querySelector('.line-numbers-wrapper')
        const lineNumbers = block.querySelectorAll('.line-numbers-wrapper .line-number')
        const firstNumText = lineNumbers[0]?.textContent
        const startNum = firstNumText && !isNaN(Number(firstNumText)) ? Number(firstNumText) : 1
        if (codeElement instanceof HTMLElement && startNum !== 1) {
          codeElement.style.setProperty('--vp-code-line-start', String(startNum - 1))
        }

        // 4. 防御性自动修复：若代码块包含行号容器但行号数量不足（如被插件截断），动态补齐缺失行号
        const textLines = (codeElement?.textContent || '').trim().split('\n').length
        const codeLines = block.querySelectorAll('pre > code .line').length
        const lineCount = Math.max(lineNumbers.length, codeLines, textLines)

        if (wrapper && lineNumbers.length < lineCount) {
          let html = ''
          for (let i = 0; i < lineCount; i++) {
            html += `<span class="line-number">${startNum + i}</span><br>`
          }
          wrapper.innerHTML = html
        }
      })
    } finally {
      isSyncing = false
    }
  }

  onMounted(() => {
    nextTick(() => {
      scanAndSyncCodeBlocks()

      // 观察异步或动态渲染的 DOM 变化（跳过按钮自身状态更新引起的抖动）
      const docEl = document.querySelector('.vp-doc')
      if (docEl && typeof MutationObserver !== 'undefined') {
        observer = new MutationObserver((mutations) => {
          const hasRelevantNode = mutations.some(
            (m) =>
              m.type === 'childList' &&
              Array.from(m.addedNodes).some(
                (n) => !(n instanceof HTMLElement && n.classList.contains('vp-code-wrap-toggle'))
              )
          )
          if (hasRelevantNode) {
            scanAndSyncCodeBlocks()
          }
        })
        observer.observe(docEl, { childList: true, subtree: true })
      }
    })
  })

  watch(
    () => route.path,
    () => {
      nextTick(() => {
        scanAndSyncCodeBlocks()
      })
    }
  )

  onUnmounted(() => {
    if (observer) {
      observer.disconnect()
      observer = null
    }
  })
}
