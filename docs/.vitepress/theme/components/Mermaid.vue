<!--
 * Mermaid 矢量流程图渲染与交互组件
 * 联动全站深浅色模式与 4 套品牌色盘，提供卡片画板、超长图智能折叠、图表/源码切换、SVG 下载与全屏沉浸缩放灯箱
 * @author Ateng
 * @since 2026-09-27
-->

<script setup lang="ts">
import { ref, onMounted, onUnmounted, watch, computed, nextTick } from 'vue'
import { useData } from 'vitepress'
import { useThemePalette, type ThemePaletteId } from '../composables/useThemePalette'

const props = defineProps<{
  id?: string
  code: string
}>()

interface PaletteTokens {
  primary: string
  primaryStrong: string
  primaryTintLight: string
  primaryTintDark: string
  edgeLight: string
  edgeDark: string
  clusterBgLight: string
  clusterBgDark: string
}

const PALETTE_TOKENS: Record<ThemePaletteId, PaletteTokens> = {
  indigo: {
    primary: '#6366f1',
    primaryStrong: '#4f46e5',
    primaryTintLight: '#eef2ff',
    primaryTintDark: '#1e1b4b',
    edgeLight: '#64748b',
    edgeDark: '#94a3b8',
    clusterBgLight: '#f8fafc',
    clusterBgDark: '#161f33',
  },
  emerald: {
    primary: '#10b981',
    primaryStrong: '#059669',
    primaryTintLight: '#ecfdf5',
    primaryTintDark: '#064e3b',
    edgeLight: '#64748b',
    edgeDark: '#94a3b8',
    clusterBgLight: '#f4fbf8',
    clusterBgDark: '#112521',
  },
  rose: {
    primary: '#f43f5e',
    primaryStrong: '#e11d48',
    primaryTintLight: '#fff1f2',
    primaryTintDark: '#4c0519',
    edgeLight: '#64748b',
    edgeDark: '#94a3b8',
    clusterBgLight: '#fff7f8',
    clusterBgDark: '#2a131c',
  },
  amber: {
    primary: '#d97706',
    primaryStrong: '#b45309',
    primaryTintLight: '#fffbeb',
    primaryTintDark: '#451a03',
    edgeLight: '#64748b',
    edgeDark: '#94a3b8',
    clusterBgLight: '#fffcf2',
    clusterBgDark: '#261b0f',
  },
}

const INLINE_COLLAPSE_THRESHOLD = 540

const { isDark } = useData()
const { currentPalette } = useThemePalette()

const containerRef = ref<HTMLElement | null>(null)
const svgContainerRef = ref<HTMLElement | null>(null)
const closeBtnRef = ref<HTMLButtonElement | null>(null)
let lastFocusedBeforeModal: HTMLElement | null = null

const svgContent = ref('')
const errorMsg = ref('')
const isLoading = ref(true)

// 视图与交互状态
const viewMode = ref<'diagram' | 'source'>('diagram')
const isTallDiagram = ref(false)
const isExpanded = ref(false)
const copied = ref(false)
const isFullscreen = ref(false)
const zoomScale = ref(1.0)
const fitScale = ref(1.0)
const panOffset = ref({ x: 0, y: 0 })
const isDragging = ref(false)
const dragStart = ref({ x: 0, y: 0 })
const svgDimensions = ref({ width: 600, height: 400 })
let resetCopyTimer: ReturnType<typeof setTimeout> | null = null

/**
 * 从 SVG 源码中提取原生 viewBox 真实物理尺寸
 */
const parseSvgDimensions = (svgStr: string) => {
  const match = svgStr.match(/viewBox=["']\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s*["']/)
  if (match) {
    const w = parseFloat(match[3])
    const h = parseFloat(match[4])
    if (w > 0 && h > 0) {
      return { width: w, height: h }
    }
  }
  return { width: 600, height: 400 }
}

const decodedCode = computed(() => {
  try {
    return decodeURIComponent(props.code)
  } catch {
    return props.code
  }
})

/**
 * 根据首行关键字识别图种标签
 */
const diagramTypeLabel = computed(() => {
  const firstLine = decodedCode.value.trim().split(/\r?\n/)[0] || ''
  if (/^flowchart\s+(LR|RL)/i.test(firstLine)) return '横向流程图'
  if (/^flowchart|^graph/i.test(firstLine)) return '流程图'
  if (/^sequenceDiagram/i.test(firstLine)) return '时序图'
  if (/^stateDiagram/i.test(firstLine)) return '状态图'
  if (/^erDiagram/i.test(firstLine)) return 'ER 关系图'
  if (/^classDiagram/i.test(firstLine)) return '类图'
  return '架构图表'
})

/**
 * 构建与全站深浅色 + 4 套品牌色盘完全统一的 Mermaid themeVariables
 */
const buildThemeVariables = () => {
  const tokens = PALETTE_TOKENS[currentPalette.value] || PALETTE_TOKENS.indigo
  if (isDark.value) {
    return {
      darkMode: true,
      background: 'transparent',
      fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans SC", "PingFang SC", "Microsoft YaHei", sans-serif',
      fontSize: '14px',
      primaryColor: tokens.primaryTintDark,
      primaryTextColor: '#f1f5f9',
      primaryBorderColor: tokens.primary,
      secondaryColor: '#1e293b',
      secondaryTextColor: '#e2e8f0',
      secondaryBorderColor: '#475569',
      tertiaryColor: '#292014',
      tertiaryTextColor: '#fef3c7',
      tertiaryBorderColor: '#d97706',
      lineColor: tokens.edgeDark,
      textColor: '#e2e8f0',
      mainBkg: '#1e293b',
      nodeBorder: tokens.primary,
      clusterBkg: tokens.clusterBgDark,
      clusterBorder: '#475569',
      defaultLinkColor: tokens.edgeDark,
      titleColor: '#f8fafc',
      edgeLabelBackground: '#0f172a',
      nodeTextColor: '#f1f5f9',
    }
  }

  return {
    darkMode: false,
    background: 'transparent',
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans SC", "PingFang SC", "Microsoft YaHei", sans-serif',
    fontSize: '14px',
    primaryColor: '#ffffff',
    primaryTextColor: '#0f172a',
    primaryBorderColor: tokens.primary,
    secondaryColor: tokens.primaryTintLight,
    secondaryTextColor: '#1e293b',
    secondaryBorderColor: tokens.primaryStrong,
    tertiaryColor: '#fffbeb',
    tertiaryTextColor: '#78350f',
    tertiaryBorderColor: '#d97706',
    lineColor: tokens.edgeLight,
    textColor: '#1e293b',
    mainBkg: '#ffffff',
    nodeBorder: tokens.primary,
    clusterBkg: tokens.clusterBgLight,
    clusterBorder: '#cbd5e1',
    defaultLinkColor: tokens.edgeLight,
    titleColor: '#0f172a',
    edgeLabelBackground: '#ffffff',
    nodeTextColor: '#0f172a',
  }
}

/**
 * 检测内联渲染高度，决定是否启用超长图折叠预览
 */
const measureInlineHeight = () => {
  nextTick(() => {
    const svgEl = svgContainerRef.value?.querySelector('svg')
    if (!svgEl) return
    const rect = svgEl.getBoundingClientRect()
    // 未展开前若实际高度超出阈值，则启用柔和折叠预览；若页面刚切换隐藏态则用 viewBox 回退
    const renderedH = rect.height > 0 ? rect.height : svgDimensions.value.height
    isTallDiagram.value = renderedH > INLINE_COLLAPSE_THRESHOLD
  })
}

/**
 * 使用 base 主题 + 品牌语义变量渲染纯净矢量 SVG
 */
const renderDiagram = async () => {
  if (typeof window === 'undefined') return
  isLoading.value = true
  errorMsg.value = ''

  try {
    if (document?.fonts?.ready) {
      await document.fonts.ready
    }

    const mermaid = (await import('mermaid')).default
    const uniqueId = (props.id || 'mermaid').replace(/[^a-zA-Z0-9_-]/g, '') + '-' + Math.random().toString(36).slice(2, 8)
    const fontStack = '-apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans SC", "PingFang SC", "Microsoft YaHei", sans-serif'

    mermaid.initialize({
      startOnLoad: false,
      theme: 'base',
      themeVariables: buildThemeVariables(),
      look: 'classic',
      securityLevel: 'loose',
      fontFamily: fontStack,
      fontSize: 14,
      flowchart: {
        htmlLabels: false,
        useMaxWidth: true,
        padding: 18,
        nodeSpacing: 48,
        rankSpacing: 52,
        curve: 'basis',
        wrappingWidth: 560,
      },
      sequence: {
        useMaxWidth: true,
        diagramMarginX: 48,
        diagramMarginY: 12,
        boxTextMargin: 6,
        noteMargin: 10,
        messageMargin: 36,
        actorFontSize: 14,
        noteFontSize: 13,
        messageFontSize: 14,
      },
      gantt: {
        useMaxWidth: true,
        barHeight: 24,
        barGap: 6,
        topPadding: 50,
        sidePadding: 75,
      },
      state: {
        useMaxWidth: true,
      },
    })

    const { svg } = await mermaid.render(uniqueId, decodedCode.value)
    svgContent.value = svg
    svgDimensions.value = parseSvgDimensions(svg)
    measureInlineHeight()
  } catch (err: any) {
    errorMsg.value = err?.message || 'Mermaid 图表解析失败'
  } finally {
    isLoading.value = false
  }
}

/**
 * 复制 Mermaid 源码到剪贴板（带 2 秒反馈与降级兜底）
 */
const copyCode = async () => {
  try {
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(decodedCode.value)
    } else if (typeof document !== 'undefined') {
      const textarea = document.createElement('textarea')
      textarea.value = decodedCode.value
      textarea.setAttribute('readonly', '')
      textarea.style.cssText = 'position:fixed;inset-block-start:0;opacity:0;pointer-events:none'
      document.body.appendChild(textarea)
      textarea.select()
      document.execCommand('copy')
      textarea.remove()
    }
    copied.value = true
    if (resetCopyTimer) clearTimeout(resetCopyTimer)
    resetCopyTimer = setTimeout(() => {
      copied.value = false
    }, 2000)
  } catch {
    // 静默兜底
  }
}

/**
 * 导出纯净矢量 SVG 文件到本地
 */
const downloadSvg = () => {
  if (typeof window === 'undefined' || !svgContent.value) return
  const blob = new Blob([svgContent.value], { type: 'image/svg+xml;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `${props.id || 'diagram'}.svg`
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}

/**
 * 智能计算视口自适应最佳缩放倍率
 */
const computeFitScale = () => {
  if (typeof window === 'undefined') return 1.0
  const viewportW = window.innerWidth
  const viewportH = window.innerHeight

  const svgW = svgDimensions.value.width || 600
  const svgH = svgDimensions.value.height || 400

  const safeW = viewportW * 0.88
  const safeH = Math.max(viewportH - 168, 220)

  const fitRatio = Math.min(safeW / svgW, safeH / svgH)
  const finalScale = fitRatio < 1.0 ? Math.max(fitRatio * 0.96, 0.2) : Math.min(fitRatio * 0.9, 1.35)
  return Number(finalScale.toFixed(2))
}

/**
 * 打开全屏沉浸平铺灯箱（并管理键盘焦点）
 */
const openFullscreen = () => {
  if (!svgContent.value) return
  if (typeof document !== 'undefined') {
    lastFocusedBeforeModal = document.activeElement instanceof HTMLElement ? document.activeElement : null
  }
  svgDimensions.value = parseSvgDimensions(svgContent.value)
  const initialFit = computeFitScale()
  fitScale.value = initialFit
  zoomScale.value = initialFit
  panOffset.value = { x: 0, y: 0 }
  isFullscreen.value = true
  if (typeof document !== 'undefined') {
    document.body.style.overflow = 'hidden'
    window.addEventListener('keydown', onKeyDown)
  }
  nextTick(() => {
    closeBtnRef.value?.focus()
  })
}

/**
 * 关闭全屏灯箱并还原焦点
 */
const closeFullscreen = () => {
  isFullscreen.value = false
  if (typeof document !== 'undefined') {
    document.body.style.overflow = ''
    window.removeEventListener('keydown', onKeyDown)
  }
  nextTick(() => {
    lastFocusedBeforeModal?.focus?.()
    lastFocusedBeforeModal = null
  })
}

const onKeyDown = (e: KeyboardEvent) => {
  if (e.key === 'Escape') {
    closeFullscreen()
  } else if (e.key === '+' || e.key === '=') {
    e.preventDefault()
    zoomIn()
  } else if (e.key === '-') {
    e.preventDefault()
    zoomOut()
  } else if (e.key === '0') {
    e.preventDefault()
    fitToScreen()
  } else if (e.key === '1') {
    e.preventDefault()
    resetZoom()
  }
}

const zoomIn = () => {
  zoomScale.value = Math.min(Number((zoomScale.value + 0.25).toFixed(2)), 6.0)
}

const zoomOut = () => {
  zoomScale.value = Math.max(Number((zoomScale.value - 0.25).toFixed(2)), 0.2)
}

const fitToScreen = () => {
  const newFit = computeFitScale()
  fitScale.value = newFit
  zoomScale.value = newFit
  panOffset.value = { x: 0, y: 0 }
}

const resetZoom = () => {
  zoomScale.value = 1.0
  panOffset.value = { x: 0, y: 0 }
}

const onDoubleClick = () => {
  if (Math.abs(zoomScale.value - fitScale.value) < 0.15) {
    zoomScale.value = 1.0
  } else {
    zoomScale.value = fitScale.value
  }
  panOffset.value = { x: 0, y: 0 }
}

const onWheel = (e: WheelEvent) => {
  e.preventDefault()
  const delta = e.deltaY < 0 ? 0.15 : -0.15
  zoomScale.value = Math.min(Math.max(Number((zoomScale.value + delta).toFixed(2)), 0.2), 6.0)
}

const onPointerDown = (e: PointerEvent) => {
  if (e.button !== 0) return
  isDragging.value = true
  dragStart.value = {
    x: e.clientX - panOffset.value.x,
    y: e.clientY - panOffset.value.y,
  }
}

const onPointerMove = (e: PointerEvent) => {
  if (!isDragging.value) return
  panOffset.value = {
    x: e.clientX - dragStart.value.x,
    y: e.clientY - dragStart.value.y,
  }
}

const onPointerUp = () => {
  isDragging.value = false
}

const toggleViewMode = (mode: 'diagram' | 'source') => {
  viewMode.value = mode
  if (mode === 'diagram') {
    measureInlineHeight()
  }
}

onMounted(() => {
  renderDiagram()
})

onUnmounted(() => {
  if (resetCopyTimer) clearTimeout(resetCopyTimer)
  if (typeof document !== 'undefined') {
    document.body.style.overflow = ''
    window.removeEventListener('keydown', onKeyDown)
  }
})

watch(() => [isDark.value, currentPalette.value, decodedCode.value], () => {
  renderDiagram()
})
</script>

<template>
  <figure class="mermaid-card" :class="{ 'is-dark': isDark }" ref="containerRef">
    <!-- 顶部轻量固定工具栏：常驻清晰、绝不压挡图表节点 -->
    <figcaption class="mermaid-toolbar">
      <div class="mermaid-toolbar-left">
        <span class="mermaid-type-pill">
          <span class="i-lucide-git-branch mermaid-type-icon" aria-hidden="true" />
          <span>{{ diagramTypeLabel }}</span>
        </span>
        <span v-if="isTallDiagram && viewMode === 'diagram'" class="mermaid-size-hint">
          长图 · 可展开或全屏缩放
        </span>
      </div>

      <div class="mermaid-toolbar-right">
        <div class="mermaid-segmented" role="group" aria-label="视图切换">
          <button
            type="button"
            class="seg-btn"
            :class="{ 'is-active': viewMode === 'diagram' }"
            :aria-pressed="viewMode === 'diagram'"
            @click="toggleViewMode('diagram')"
          >
            图表
          </button>
          <button
            type="button"
            class="seg-btn"
            :class="{ 'is-active': viewMode === 'source' }"
            :aria-pressed="viewMode === 'source'"
            @click="toggleViewMode('source')"
          >
            源码
          </button>
        </div>

        <button
          type="button"
          class="toolbar-btn"
          :title="copied ? '已复制 Mermaid 源码' : '复制源码'"
          :aria-label="copied ? '已复制 Mermaid 源码' : '复制源码'"
          @click="copyCode"
        >
          <span v-if="copied" class="i-lucide-check is-success" aria-hidden="true" />
          <span v-else class="i-lucide-copy" aria-hidden="true" />
        </button>

        <button
          v-if="svgContent && !errorMsg"
          type="button"
          class="toolbar-btn"
          title="下载 SVG 矢量图"
          aria-label="下载 SVG 矢量图"
          @click="downloadSvg"
        >
          <span class="i-lucide-download" aria-hidden="true" />
        </button>

        <button
          v-if="svgContent && !errorMsg"
          type="button"
          class="toolbar-btn is-primary"
          title="全屏沉浸缩放预览（也可双击图表）"
          @click="openFullscreen"
        >
          <span class="i-lucide-maximize-2" aria-hidden="true" />
          <span class="toolbar-btn-label">全屏</span>
        </button>
      </div>
    </figcaption>

    <!-- 源码视图 -->
    <div v-if="viewMode === 'source'" class="mermaid-source-pane">
      <pre><code>{{ decodedCode }}</code></pre>
    </div>

    <!-- 图表画板视图 -->
    <div
      v-else
      class="mermaid-stage"
      :class="{ 'is-collapsed': isTallDiagram && !isExpanded }"
      @dblclick="svgContent && !errorMsg ? openFullscreen() : undefined"
    >
      <div v-if="isLoading && !svgContent" class="mermaid-loading">
        <span class="loading-spinner" />
        <span>正在渲染矢量图表…</span>
      </div>

      <div v-else-if="errorMsg" class="mermaid-error">
        <div class="error-title">Mermaid 语法解析异常</div>
        <pre>{{ errorMsg }}</pre>
      </div>

      <div
        v-else
        ref="svgContainerRef"
        class="mermaid-svg-container"
        v-html="svgContent"
      />

      <!-- 超长竖图柔和渐隐遮罩 -->
      <div v-if="isTallDiagram && !isExpanded && !errorMsg" class="mermaid-fade-mask" aria-hidden="true" />
    </div>

    <!-- 超长图展开 / 全屏底部控制栏 -->
    <div v-if="viewMode === 'diagram' && isTallDiagram && svgContent && !errorMsg" class="mermaid-expand-bar">
      <button
        type="button"
        class="expand-btn"
        :aria-expanded="isExpanded"
        @click="isExpanded = !isExpanded"
      >
        <span :class="isExpanded ? 'i-lucide-chevron-up' : 'i-lucide-chevron-down'" aria-hidden="true" />
        <span>{{ isExpanded ? '收起为紧凑预览' : '展开完整图表' }}</span>
      </button>
      <button type="button" class="expand-btn is-subtle" @click="openFullscreen">
        <span class="i-lucide-scan" aria-hidden="true" />
        <span>全屏缩放浏览</span>
      </button>
    </div>

    <!-- 全屏沉浸灯箱 -->
    <Teleport to="body">
      <div
        v-if="isFullscreen"
        class="mermaid-modal-overlay"
        :class="{ 'is-dark': isDark }"
        role="dialog"
        aria-modal="true"
        :aria-label="`${diagramTypeLabel}全屏预览`"
        @click.self="closeFullscreen"
      >
        <div class="modal-floating-header">
          <div class="modal-title">
            <span class="i-lucide-git-branch modal-title-icon" aria-hidden="true" />
            <span class="badge">{{ diagramTypeLabel }}</span>
            <span class="scale-text">{{ Math.round(zoomScale * 100) }}%</span>
          </div>
          <div class="modal-tools">
            <button type="button" class="modal-btn" title="缩小 (-)" aria-label="缩小" @click="zoomOut">
              <span class="i-lucide-zoom-out" aria-hidden="true" />
            </button>
            <button type="button" class="modal-btn" title="放大 (+)" aria-label="放大" @click="zoomIn">
              <span class="i-lucide-zoom-in" aria-hidden="true" />
            </button>
            <button type="button" class="modal-btn" title="自适应视口 (0)" aria-label="自适应视口" @click="fitToScreen">
              <span class="i-lucide-scan" aria-hidden="true" />
            </button>
            <button type="button" class="modal-btn" title="还原 100% (1)" aria-label="还原 100%" @click="resetZoom">
              <span class="i-lucide-rotate-ccw" aria-hidden="true" />
            </button>
            <span class="modal-divider" aria-hidden="true" />
            <button type="button" class="modal-btn" title="下载 SVG" aria-label="下载 SVG" @click="downloadSvg">
              <span class="i-lucide-download" aria-hidden="true" />
            </button>
            <button
              ref="closeBtnRef"
              type="button"
              class="modal-btn close-btn"
              title="退出全屏 (Esc)"
              aria-label="退出全屏"
              @click="closeFullscreen"
            >
              <span class="i-lucide-x" aria-hidden="true" />
            </button>
          </div>
        </div>

        <div
          class="modal-body"
          @wheel="onWheel"
          @pointerdown="onPointerDown"
          @pointermove="onPointerMove"
          @pointerup="onPointerUp"
          @pointerleave="onPointerUp"
          @dblclick="onDoubleClick"
        >
          <div
            class="modal-canvas"
            :style="{
              width: `${svgDimensions.width}px`,
              height: `${svgDimensions.height}px`,
              transform: `translate(${panOffset.x}px, ${panOffset.y}px) scale(${zoomScale})`,
              cursor: isDragging ? 'grabbing' : 'grab',
            }"
            v-html="svgContent"
          />
        </div>

        <div class="modal-floating-footer">
          <span>滚轮缩放 · 按住拖拽平移 · 双击切换自适应 · <kbd>+</kbd>/<kbd>-</kbd> · <kbd>Esc</kbd> 退出</span>
        </div>
      </div>
    </Teleport>
  </figure>
</template>

<style scoped>
/* 卡片式图表画板：微点阵底纹 + 克制边框 + 深浅色无缝适应 */
.mermaid-card {
  position: relative;
  margin: 22px 0;
  border-radius: 12px;
  border: 1px solid var(--vp-c-divider);
  background-color: var(--vp-c-bg-soft);
  box-shadow: 0 2px 12px rgba(15, 23, 42, 0.04);
  overflow: hidden;
}

.mermaid-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 12px;
  background-color: var(--vp-c-bg-alt);
  border-bottom: 1px solid var(--vp-c-divider);
}

.mermaid-toolbar-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.mermaid-type-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  font-weight: 600;
  color: var(--vp-c-text-1);
}

.mermaid-type-icon {
  font-size: 13px;
  color: var(--vp-c-brand-1);
}

.mermaid-size-hint {
  font-size: 11.5px;
  color: var(--vp-c-text-3);
}

.mermaid-toolbar-right {
  display: flex;
  align-items: center;
  gap: 6px;
}

.mermaid-segmented {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border-radius: 7px;
  background-color: var(--vp-c-bg-mute);
  border: 1px solid var(--vp-c-divider);
}

.seg-btn {
  padding: 2px 9px;
  border-radius: 5px;
  font-size: 11.5px;
  font-weight: 500;
  color: var(--vp-c-text-2);
  background: transparent;
  border: none;
  cursor: pointer;
  line-height: 1.5;
  transition: color 0.15s ease, background-color 0.15s ease, box-shadow 0.15s ease;
}

.seg-btn:hover {
  color: var(--vp-c-text-1);
}

.seg-btn.is-active {
  color: var(--vp-c-text-1);
  background-color: var(--vp-c-bg);
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}

.toolbar-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  min-width: 28px;
  height: 28px;
  padding: 0 7px;
  border-radius: 7px;
  border: 1px solid var(--vp-c-divider);
  background-color: var(--vp-c-bg);
  color: var(--vp-c-text-2);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: border-color 0.15s ease, color 0.15s ease, background-color 0.15s ease;
}

.toolbar-btn:hover {
  border-color: var(--vp-c-brand-1);
  color: var(--vp-c-brand-1);
  background-color: var(--vp-c-brand-soft);
}

.toolbar-btn.is-primary {
  color: var(--vp-c-brand-1);
  border-color: color-mix(in oklab, var(--vp-c-brand-1) 35%, var(--vp-c-divider));
  background-color: color-mix(in oklab, var(--vp-c-brand-soft) 65%, var(--vp-c-bg));
}

.toolbar-btn.is-primary:hover {
  border-color: var(--vp-c-brand-1);
  background-color: var(--vp-c-brand-soft);
}

.toolbar-btn .is-success {
  color: #10b981;
}

.seg-btn:focus-visible,
.toolbar-btn:focus-visible,
.expand-btn:focus-visible,
.modal-btn:focus-visible {
  outline: 2px solid var(--vp-c-brand-1);
  outline-offset: 2px;
}

/* 源码视图 */
.mermaid-source-pane {
  padding: 16px 18px;
  background-color: var(--vp-code-block-bg);
  overflow-x: auto;
}

.mermaid-source-pane pre {
  margin: 0;
  font-family: var(--vp-font-family-mono);
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--vp-c-text-1);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

/* 点阵网格画板主体 */
.mermaid-stage {
  position: relative;
  display: flex;
  justify-content: center;
  align-items: center;
  min-height: 120px;
  padding: 20px 16px;
  background-color: var(--vp-c-bg);
  background-image: radial-gradient(color-mix(in oklab, var(--vp-c-text-3) 26%, transparent) 1px, transparent 1px);
  background-size: 18px 18px;
  overflow-x: auto;
  cursor: zoom-in;
}

.mermaid-stage.is-collapsed {
  max-height: 460px;
  overflow: hidden;
  align-items: flex-start;
}

.mermaid-fade-mask {
  position: absolute;
  inset-inline: 0;
  bottom: 0;
  height: 92px;
  background: linear-gradient(to bottom, transparent, var(--vp-c-bg) 88%);
  pointer-events: none;
}

/* 超长图底部展开栏 */
.mermaid-expand-bar {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 10px 14px;
  background-color: var(--vp-c-bg-alt);
  border-top: 1px solid var(--vp-c-divider);
}

.expand-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 14px;
  border-radius: 9999px;
  border: 1px solid color-mix(in oklab, var(--vp-c-brand-1) 40%, var(--vp-c-divider));
  background-color: var(--vp-c-bg);
  color: var(--vp-c-brand-1);
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.expand-btn:hover {
  background-color: var(--vp-c-brand-soft);
  border-color: var(--vp-c-brand-1);
}

.expand-btn.is-subtle {
  border-color: var(--vp-c-divider);
  color: var(--vp-c-text-2);
}

.expand-btn.is-subtle:hover {
  color: var(--vp-c-text-1);
  border-color: var(--vp-c-text-3);
  background-color: var(--vp-c-bg-mute);
}

.mermaid-svg-container {
  width: 100%;
  display: flex;
  justify-content: center;
}

:deep(.mermaid-svg-container svg) {
  display: block;
  margin: 0 auto;
  max-width: 100%;
  height: auto;
}

/* 统一高品质中文字体栈 */
:deep(.mermaid-svg-container text),
:deep(.mermaid-svg-container .label),
:deep(.modal-canvas text),
:deep(.modal-canvas .label) {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans SC", "PingFang SC", "Microsoft YaHei", sans-serif !important;
  -webkit-font-smoothing: antialiased;
}

/* 常规流程节点：圆角卡片 + 细腻描边 + 轻盈立体投影 */
:deep(.mermaid-svg-container .node rect),
:deep(.modal-canvas .node rect) {
  rx: 10px;
  ry: 10px;
  stroke-width: 1.5px !important;
  filter: drop-shadow(0 2px 5px rgba(15, 23, 42, 0.06));
  transition: stroke-width 0.15s ease, filter 0.15s ease;
}

/* 决策菱形：琥珀语义高亮，一眼区分“步骤”与“分支判断” */
:deep(.mermaid-svg-container .node polygon),
:deep(.modal-canvas .node polygon) {
  fill: #fffbeb !important;
  stroke: #d97706 !important;
  stroke-width: 1.6px !important;
  filter: drop-shadow(0 2px 6px rgba(217, 119, 6, 0.14));
}

:deep(.mermaid-svg-container .node polygon + .label text),
:deep(.modal-canvas .node polygon + .label text),
:deep(.mermaid-svg-container .node polygon ~ .label foreignObject),
:deep(.modal-canvas .node polygon ~ .label foreignObject),
:deep(.mermaid-svg-container .node polygon ~ .label foreignObject span),
:deep(.modal-canvas .node polygon ~ .label foreignObject span),
:deep(.mermaid-svg-container .node polygon ~ .label foreignObject p),
:deep(.modal-canvas .node polygon ~ .label foreignObject p),
:deep(.mermaid-svg-container .node polygon ~ .label foreignObject div),
:deep(.modal-canvas .node polygon ~ .label foreignObject div) {
  fill: #78350f !important;
  color: #78350f !important;
  font-weight: 600;
}

/* 深色模式决策菱形与边标签覆盖见末尾非 scoped <style>（html.dark 作用域），避免 SSG 水合丢失 .is-dark class 及 Vue scoped + :global + :deep 嵌套失效 */

/* 节点悬浮轻微提亮反馈（中性柔和投影，兼容全 4 套调色盘） */
:deep(.mermaid-svg-container .node:hover rect) {
  stroke-width: 2.2px !important;
  filter: drop-shadow(0 4px 12px rgba(15, 23, 42, 0.14));
}

/* 分组 Subgraph 虚线圆角柔和分区 */
:deep(.mermaid-svg-container .cluster rect),
:deep(.modal-canvas .cluster rect) {
  rx: 12px;
  ry: 12px;
  stroke-dasharray: 5 4;
  stroke-width: 1.25px !important;
}

/* 边线更加顺滑利落 */
:deep(.mermaid-svg-container .edgePath .path),
:deep(.modal-canvas .edgePath .path),
:deep(.mermaid-svg-container .flowchart-link),
:deep(.modal-canvas .flowchart-link) {
  stroke-width: 1.6px !important;
  stroke-linecap: round;
  stroke-linejoin: round;
}

/* 分支边标签（如“是 / 否”）：胶囊圆角底 + 细腻边框 */
:deep(.mermaid-svg-container .edgeLabel rect),
:deep(.modal-canvas .edgeLabel rect) {
  fill: var(--vp-c-bg) !important;
  stroke: var(--vp-c-divider) !important;
  stroke-width: 1px !important;
  rx: 5px;
  ry: 5px;
  opacity: 1 !important;
}

:deep(.mermaid-svg-container .edgeLabel text),
:deep(.modal-canvas .edgeLabel text),
:deep(.mermaid-svg-container .edgeLabel tspan),
:deep(.modal-canvas .edgeLabel tspan) {
  fill: var(--vp-c-text-1) !important;
  font-size: 12.5px !important;
  font-weight: 600 !important;
}

/* 兼容多行 foreignObject 文本居中 */
:deep(.node foreignObject) {
  overflow: visible !important;
}

:deep(.node foreignObject div) {
  display: flex !important;
  flex-direction: column !important;
  align-items: center !important;
  justify-content: center !important;
  width: 100% !important;
  height: 100% !important;
}

:deep(.node foreignObject p) {
  margin: 0 !important;
  padding: 0 !important;
  font-size: 14px !important;
  line-height: 1.45 !important;
  text-align: center !important;
}

:deep(.node foreignObject span.nodeLabel) {
  display: inline-block !important;
  text-align: center !important;
}

.mermaid-loading {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--vp-c-text-2);
  font-size: 13.5px;
}

.loading-spinner {
  width: 16px;
  height: 16px;
  border: 2px solid var(--vp-c-divider);
  border-top-color: var(--vp-c-brand-1);
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

.mermaid-error {
  padding: 12px 16px;
  background-color: var(--vp-c-danger-soft);
  border-left: 3px solid var(--vp-c-danger-1);
  border-radius: 6px;
  color: var(--vp-c-danger-1);
  font-size: 13px;
  width: 100%;
}

.error-title {
  font-weight: 600;
  margin-bottom: 4px;
}

.mermaid-error pre {
  margin: 0;
  white-space: pre-wrap;
  font-family: var(--vp-font-family-mono);
}

/* 全屏沉浸灯箱 */
.mermaid-modal-overlay {
  position: fixed;
  inset: 0;
  width: 100vw;
  height: 100vh;
  z-index: 99999;
  background-color: var(--vp-c-bg);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  animation: fadeIn 0.18s ease-out;
}

.modal-floating-header {
  position: absolute;
  top: 16px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 100;
  display: flex;
  align-items: center;
  gap: 14px;
  white-space: nowrap;
  padding: 6px 14px;
  background-color: color-mix(in oklab, var(--vp-c-bg-elv) 92%, transparent);
  border: 1px solid var(--vp-c-divider);
  border-radius: 9999px;
  box-shadow: 0 10px 30px rgba(15, 23, 42, 0.14);
  backdrop-filter: blur(12px);
  user-select: none;
}

.modal-title {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.modal-title-icon {
  font-size: 14px;
  color: var(--vp-c-brand-1);
}

.badge {
  font-size: 13px;
  font-weight: 600;
  color: var(--vp-c-text-1);
}

.scale-text {
  font-size: 12px;
  font-weight: 500;
  color: var(--vp-c-text-2);
  font-family: var(--vp-font-family-mono);
  background: var(--vp-c-bg-mute);
  padding: 2px 8px;
  border-radius: 9999px;
  border: 1px solid var(--vp-c-divider);
  min-width: 48px;
  text-align: center;
}

.modal-tools {
  display: flex;
  align-items: center;
  gap: 3px;
  flex-shrink: 0;
}

.modal-divider {
  width: 1px;
  height: 18px;
  background-color: var(--vp-c-divider);
  margin: 0 4px;
}

.modal-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border-radius: 9999px;
  background-color: transparent;
  border: 1px solid transparent;
  color: var(--vp-c-text-2);
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.modal-btn:hover {
  background-color: var(--vp-c-bg-mute);
  color: var(--vp-c-text-1);
}

.modal-btn.close-btn:hover {
  background-color: var(--vp-c-danger-soft);
  color: var(--vp-c-danger-1);
}

.modal-body {
  width: 100vw;
  height: 100vh;
  overflow: hidden;
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  user-select: none;
  touch-action: none;
  background-color: var(--vp-c-bg);
  background-image: radial-gradient(color-mix(in oklab, var(--vp-c-text-3) 22%, transparent) 1px, transparent 1px);
  background-size: 22px 22px;
}

.modal-canvas {
  position: relative;
  transform-origin: center center;
  will-change: transform;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

:deep(.modal-canvas svg) {
  width: 100% !important;
  height: 100% !important;
  max-width: none !important;
  max-height: none !important;
  display: block;
}

.modal-floating-footer {
  position: absolute;
  bottom: 18px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 100;
  pointer-events: none;
  font-size: 12px;
  white-space: nowrap;
  color: var(--vp-c-text-2);
  background: color-mix(in oklab, var(--vp-c-bg-elv) 92%, transparent);
  border: 1px solid var(--vp-c-divider);
  padding: 6px 14px;
  border-radius: 9999px;
  box-shadow: 0 4px 12px rgba(15, 23, 42, 0.08);
  backdrop-filter: blur(10px);
}

.modal-floating-footer kbd {
  display: inline-block;
  padding: 0 5px;
  margin: 0 1px;
  border-radius: 4px;
  border: 1px solid var(--vp-c-divider);
  background-color: var(--vp-c-bg-mute);
  font-family: var(--vp-font-family-mono);
  font-size: 11px;
  line-height: 1.5;
  color: var(--vp-c-text-1);
}

@media (max-width: 640px) {
  .mermaid-size-hint,
  .toolbar-btn-label {
    display: none;
  }

  .mermaid-stage {
    padding: 14px 10px;
  }

  .modal-floating-footer {
    max-width: calc(100vw - 24px);
    white-space: normal;
    text-align: center;
  }
}

@keyframes fadeIn {
  from {
    opacity: 0;
  }
  to {
    opacity: 1;
  }
}
</style>

<style>
/*
 * 非 scoped 深色模式覆盖：直接匹配 VitePress 内联脚本注入的 html.dark，
 * 避免 SSG 水合阶段 .mermaid-card 尚未挂载 .is-dark class 导致首屏菱形闪烁/白底黑字。
 */
html.dark .mermaid-card .mermaid-svg-container .node polygon,
html.dark .mermaid-modal-overlay .modal-canvas .node polygon {
  fill: #2e1f09 !important;
  stroke: #f59e0b !important;
  filter: drop-shadow(0 2px 8px rgba(0, 0, 0, 0.35));
}

html.dark .mermaid-card .mermaid-svg-container .node polygon + .label text,
html.dark .mermaid-modal-overlay .modal-canvas .node polygon + .label text,
html.dark .mermaid-card .mermaid-svg-container .node polygon ~ .label text,
html.dark .mermaid-modal-overlay .modal-canvas .node polygon ~ .label text,
html.dark .mermaid-card .mermaid-svg-container .node polygon ~ .label tspan,
html.dark .mermaid-modal-overlay .modal-canvas .node polygon ~ .label tspan,
html.dark .mermaid-card .mermaid-svg-container .node polygon ~ .label foreignObject,
html.dark .mermaid-modal-overlay .modal-canvas .node polygon ~ .label foreignObject,
html.dark .mermaid-card .mermaid-svg-container .node polygon ~ .label foreignObject span,
html.dark .mermaid-modal-overlay .modal-canvas .node polygon ~ .label foreignObject span,
html.dark .mermaid-card .mermaid-svg-container .node polygon ~ .label foreignObject p,
html.dark .mermaid-modal-overlay .modal-canvas .node polygon ~ .label foreignObject p,
html.dark .mermaid-card .mermaid-svg-container .node polygon ~ .label foreignObject div,
html.dark .mermaid-modal-overlay .modal-canvas .node polygon ~ .label foreignObject div {
  fill: #fef3c7 !important;
  color: #fef3c7 !important;
}

html.dark .mermaid-card .mermaid-svg-container .edgeLabel rect,
html.dark .mermaid-modal-overlay .modal-canvas .edgeLabel rect {
  fill: #1e293b !important;
  stroke: #475569 !important;
}

html.dark .mermaid-card .mermaid-svg-container .edgeLabel text,
html.dark .mermaid-modal-overlay .modal-canvas .edgeLabel text,
html.dark .mermaid-card .mermaid-svg-container .edgeLabel tspan,
html.dark .mermaid-modal-overlay .modal-canvas .edgeLabel tspan {
  fill: #f8fafc !important;
}
</style>
