/**
 * Markdown 表格构建期语义增强插件（基于 markdown-it core rule）
 * 为全站表格自动包裹语义滚动容器、按列数分级注入表头标签 CSS 变量与无障碍名称，
 * 将 4+ 列宽表首列升级为 <th scope="row">，并为 5+ 列超宽表附加轻量「全屏查看」工具栏。
 *
 * @author Ateng
 * @date 2026-12-21
 */

import type MarkdownIt from 'markdown-it'

type Token = MarkdownIt.Token

/**
 * 剥离内联 Token 中的 HTML 标签，提取纯可读文本（用于表头标签与无障碍名称）
 */
function extractInlineText(token: Token | undefined): string {
  if (!token) return ''
  if (token.children && token.children.length > 0) {
    let text = ''
    for (const child of token.children) {
      if (child.type === 'text' || child.type === 'code_inline') {
        text += child.content
      } else if (child.type === 'softbreak' || child.type === 'hardbreak') {
        text += ' '
      }
    }
    return text.replace(/\s+/g, ' ').trim()
  }
  return (token.content || '').replace(/\s+/g, ' ').trim()
}

/**
 * 转义 CSS 单引号字符串中的特殊字符（HTML 属性引号转义由 markdown-it renderAttrs 统一处理）
 */
function escapeCssString(value: string): string {
  return value
    .replace(/\\/g, '\\\\')
    .replace(/'/g, "\\'")
    .replace(/[\r\n]+/g, ' ')
    .trim()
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
 * 从当前表格向前查找最近的同级标题文本作为表格无障碍区域名称
 */
function findNearestHeadingText(tokens: Token[], tableStartIdx: number): string {
  for (let i = tableStartIdx - 1; i >= 0; i--) {
    const t = tokens[i]
    if (t.type === 'heading_close') {
      // heading_open -> inline -> heading_close
      const inlineToken = tokens[i - 1]
      if (inlineToken && inlineToken.type === 'inline') {
        const text = extractInlineText(inlineToken)
        if (text) return text
      }
    }
  }
  return ''
}

/**
 * 解析表格表头文本列表与列数
 */
function inspectTable(tokens: Token[], startIdx: number, endIdx: number): { headers: string[]; colCount: number } {
  const headers: string[] = []
  let inThead = false
  let inFirstHeaderRow = false
  let firstRowFallbackCount = 0
  let inFirstRow = false
  let sawFirstRow = false

  for (let i = startIdx + 1; i < endIdx; i++) {
    const tok = tokens[i]
    if (tok.type === 'thead_open') {
      inThead = true
    } else if (tok.type === 'thead_close') {
      inThead = false
      if (headers.length > 0) break
    } else if (inThead && tok.type === 'tr_open' && headers.length === 0) {
      inFirstHeaderRow = true
    } else if (inThead && tok.type === 'tr_close' && inFirstHeaderRow) {
      inFirstHeaderRow = false
      break
    } else if (inFirstHeaderRow && tok.type === 'th_open') {
      const next = tokens[i + 1]
      headers.push(next && next.type === 'inline' ? extractInlineText(next) : '')
    } else if (!inThead && !sawFirstRow && tok.type === 'tr_open') {
      inFirstRow = true
    } else if (inFirstRow && tok.type === 'tr_close') {
      inFirstRow = false
      sawFirstRow = true
    } else if (inFirstRow && (tok.type === 'td_open' || tok.type === 'th_open')) {
      firstRowFallbackCount++
    }
  }

  const colCount = headers.length > 0 ? headers.length : firstRowFallbackCount
  return { headers, colCount }
}

/**
 * 对 4+ 列宽表将 tbody 每行第 1 列从 td 升级为语义行头 <th scope="row">
 */
function promoteFirstColumnToRowHeader(tokens: Token[], startIdx: number, endIdx: number): void {
  let inTbody = false
  let depth = 0
  let isFirstCellInRow = false
  let promotedOpen = false

  for (let i = startIdx + 1; i < endIdx; i++) {
    const tok = tokens[i]
    if (tok.type === 'tbody_open') {
      inTbody = true
      continue
    }
    if (tok.type === 'tbody_close') {
      inTbody = false
      continue
    }
    if (!inTbody) continue

    if (tok.type === 'tr_open') {
      depth = 1
      isFirstCellInRow = true
      promotedOpen = false
    } else if (tok.type === 'tr_close') {
      depth = 0
      isFirstCellInRow = false
      promotedOpen = false
    } else if (depth === 1 && isFirstCellInRow && tok.type === 'td_open') {
      tok.type = 'th_open'
      tok.tag = 'th'
      tok.attrSet('scope', 'row')
      isFirstCellInRow = false
      promotedOpen = true
    } else if (depth === 1 && promotedOpen && tok.type === 'td_close') {
      tok.type = 'th_close'
      tok.tag = 'th'
      promotedOpen = false
    }
  }
}

/**
 * 向 markdown-it 实例注册通用表格增强规则
 */
export function enhanceMarkdownTables(md: MarkdownIt): void {
  md.core.ruler.push('vp_table_enhance', (state) => {
    const srcTokens = state.tokens
    if (!srcTokens.length) return

    const out: Token[] = []
    let i = 0

    while (i < srcTokens.length) {
      const tok = srcTokens[i]
      if (tok.type !== 'table_open') {
        out.push(tok)
        i++
        continue
      }

      // 定位匹配的 table_close（兼容理论上嵌套表格的深度计数）
      let depth = 1
      let endIdx = i + 1
      while (endIdx < srcTokens.length && depth > 0) {
        if (srcTokens[endIdx].type === 'table_open') depth++
        else if (srcTokens[endIdx].type === 'table_close') depth--
        if (depth === 0) break
        endIdx++
      }
      if (endIdx >= srcTokens.length) {
        out.push(tok)
        i++
        continue
      }

      const { headers, colCount } = inspectTable(srcTokens, i, endIdx)
      const isScrollableTier = colCount >= 4
      const isWideTier = colCount >= 5
      const heading = findNearestHeadingText(srcTokens, i)
      const ariaLabel = heading ? `${heading}（${colCount} 列表格）` : `${colCount} 列数据表格`

      // 仅对 4+ 列宽表升级首列为语义行头 <th scope="row">
      if (isScrollableTier) {
        promoteFirstColumnToRowHeader(srcTokens, i, endIdx)
      }

      // 将卡片标签 CSS 变量挂在 100% 受控的外层 .vp-table-card 上（避免被 VitePress 内置 table_open 渲染规则丢弃），变量会自动继承至内部 td::before
      const cssVars =
        headers.length > 0 && isScrollableTier
          ? headers.map((label, idx) => `--vp-th-${idx + 1}:'${escapeCssString(label)}'`).join(';')
          : ''
      const cardStyleAttr = cssVars ? ` style="${escapeHtmlAttr(cssVars)}"` : ''

      const openCard = new state.Token('html_block', '', 0)
      const safeLabel = escapeHtmlAttr(ariaLabel)
      const expandIconSvg =
        '<svg xmlns="http://www.w3.org/2000/svg" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
        '<polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/>' +
        '<line x1="21" x2="14" y1="3" y2="10"/><line x1="3" x2="10" y1="21" y2="14"/>' +
        '</svg>'

      const toolbarHtml = isWideTier
        ? `<div class="vp-table-toolbar">` +
          `<span class="vp-table-meta">${colCount} 列对照表 · 可左右滑动或全屏浏览</span>` +
          `<button type="button" class="vp-table-fullscreen-btn" data-vp-table-fullscreen aria-label="全屏查看：${safeLabel}">` +
          expandIconSvg +
          `<span>全屏查看</span>` +
          `</button>` +
          `</div>`
        : ''

      openCard.content =
        `<div class="vp-table-card" data-cols="${colCount}" data-wide="${isWideTier ? 'true' : 'false'}" data-table-label="${safeLabel}"${cardStyleAttr}>` +
        toolbarHtml +
        `<div class="vp-table-scroll" role="region" tabindex="0" aria-label="${safeLabel}">\n`

      const closeCard = new state.Token('html_block', '', 0)
      closeCard.content = `</div></div>\n`

      out.push(openCard)
      for (let k = i; k <= endIdx; k++) {
        out.push(srcTokens[k])
      }
      out.push(closeCard)

      i = endIdx + 1
    }

    state.tokens = out
  })

  // 移除 VitePress 内置 table_open 强制附加的重复 tabindex="0"（已由外层 .vp-table-scroll 承载键盘滚动焦点）
  const prevTableOpen = md.renderer.rules.table_open
  md.renderer.rules.table_open = (tokens, idx, options, env, self) => {
    const rendered = prevTableOpen
      ? prevTableOpen(tokens, idx, options, env, self)
      : self.renderToken(tokens, idx, options)
    return rendered.replace(/\s*tabindex="0"/, '')
  }
}
