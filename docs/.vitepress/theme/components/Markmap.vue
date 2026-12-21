<!--
 * Markmap 交互式矢量思维导图组件
 * 对齐 Mermaid 卡片设计语言：点阵画板、常驻工具栏、默认概览层级防缩微、导图/源码切换、SVG 下载与全屏沉浸灯箱
 * @author Ateng
 * @since 2026-09-25
-->

<script setup lang="ts">
import { ref, onMounted, onUnmounted, watch, computed, nextTick } from 'vue'
import { useData } from 'vitepress'
import { useThemePalette, type ThemePaletteId } from '../composables/useThemePalette'

const props = withDefaults(
  defineProps<{
    id?: string
    code?: string
    content?: string
    height?: string
    /** 内联卡片初始展开层级（默认 2 层概览，避免 20+ 叶子节点缩成蚂蚁字；全屏模式默认全部展开） */
    initialExpandLevel?: number
  }>(),
  {
    height: '460px',
    initialExpandLevel: 2,
  }
)

const PALETTE_BRANCH_COLORS: Record<ThemePaletteId, string[]> = {
  indigo: ['#6366f1', '#0ea5e9', '#10b981', '#f59e0b', '#ec4899', '#8b5cf6'],
  emerald: ['#10b981', '#06b6d4', '#3b82f6', '#f59e0b', '#8b5cf6', '#14b8a6'],
  rose: ['#f43f5e', '#f97316', '#ec4899', '#8b5cf6', '#0ea5e9', '#10b981'],
  amber: ['#d97706', '#0ea5e9', '#10b981', '#f43f5e', '#8b5cf6', '#64748b'],
}

const { isDark } = useData()
const { currentPalette } = useThemePalette()

const svgRef = ref<SVGSVGElement | null>(null)
const modalSvgRef = ref<SVGSVGElement | null>(null)
const closeBtnRef = ref<HTMLButtonElement | null>(null)

let inlineInstance: any = null
let modalInstance: any = null
let inlineRootData: any = null
let modalRootData: any = null
let resizeObserver: ResizeObserver | null = null
let modalResizeObserver: ResizeObserver | null = null
let lastFocusedBeforeModal: HTMLElement | null = null
let resetCopyTimer: ReturnType<typeof setTimeout> | null = null

const isLoading = ref(true)
const viewMode = ref<'map' | 'source'>('map')
const isAllExpanded = ref(false)
const modalAllExpanded = ref(true)
const isFullscreen = ref(false)
const copied = ref(false)

const markdownText = computed(() => {
  const raw = props.code || props.content || ''
  try {
    return decodeURIComponent(raw)
  } catch {
    return raw
  }
})

/**
 * 递归克隆节点并按目标模式设置折叠态（0 = 展开，1 = 收起）
 */
function cloneAndApplyFold(node: any, expandLevel: number, depth = 1): any {
  const hasChildren = Array.isArray(node.children) && node.children.length > 0
  const cloned: any = {
    ...node,
    payload: { ...(node.payload || {}) },
  }
  if (hasChildren) {
    cloned.payload.fold = depth >= expandLevel ? 1 : 0
    cloned.children = node.children.map((child: any) =>
      cloneAndApplyFold(child, expandLevel, depth + 1)
    )
  }
  return cloned
}

/**
 * 构造联动当前品牌色盘的 Markmap 配置项
 * 开启 autoFit 让节点展开/收起过渡与画布缩放同步并行，消除两段式卡顿感
 */
async function buildMarkmapOptions(expandLevel: number) {
  const { deriveOptions } = await import('markmap-view')
  const colors = PALETTE_BRANCH_COLORS[currentPalette.value] || PALETTE_BRANCH_COLORS.indigo
  return {
    ...deriveOptions({
      color: colors,
      colorFreezeLevel: 2,
      duration: 180,
      fitRatio: 0.92,
      initialExpandLevel: expandLevel,
      maxInitialScale: 1.5,
      paddingX: 12,
      spacingHorizontal: 76,
      spacingVertical: 10,
      pan: true,
      zoom: true,
    }),
    autoFit: true,
  }
}

/**
 * 原位更新现有 Markmap 节点树折叠态（保留 state.id/key/rect 与 DOM 缓存，避免重建与重新测量闪烁）
 */
function mutateFoldInPlace(node: any, expandLevel: number, depth = 1) {
  if (!node) return
  const hasChildren = Array.isArray(node.children) && node.children.length > 0
  if (hasChildren) {
    node.payload = {
      ...(node.payload || {}),
      fold: depth >= expandLevel ? 1 : 0,
    }
    for (const child of node.children) {
      mutateFoldInPlace(child, expandLevel, depth + 1)
    }
  }
}

/**
 * 渲染或刷新内联 Markmap 实例
 */
async function renderInline() {
  if (typeof window === 'undefined' || !svgRef.value || viewMode.value !== 'map') return
  isLoading.value = true

  try {
    const [{ Transformer }, { Markmap }] = await Promise.all([
      import('markmap-lib'),
      import('markmap-view'),
    ])

    const transformer = new Transformer()
    const { root } = transformer.transform(markdownText.value)
    const targetLevel = isAllExpanded.value ? 99 : props.initialExpandLevel
    inlineRootData = cloneAndApplyFold(root, targetLevel)
    const options = await buildMarkmapOptions(targetLevel)

    if (inlineInstance) {
      inlineInstance.setOptions(options)
      await inlineInstance.setData(inlineRootData)
    } else {
      inlineInstance = Markmap.create(svgRef.value, options, inlineRootData)
    }
  } catch {
    // 静默防御异常 Markdown 语法
  } finally {
    isLoading.value = false
  }
}

/**
 * 渲染全屏灯箱 Markmap 实例（默认全部展开以提供完整全景视野）
 */
async function renderModal() {
  if (typeof window === 'undefined' || !modalSvgRef.value) return

  try {
    const [{ Transformer }, { Markmap }] = await Promise.all([
      import('markmap-lib'),
      import('markmap-view'),
    ])

    const transformer = new Transformer()
    const { root } = transformer.transform(markdownText.value)
    const targetLevel = modalAllExpanded.value ? 99 : props.initialExpandLevel
    modalRootData = cloneAndApplyFold(root, targetLevel)
    const options = await buildMarkmapOptions(targetLevel)

    if (modalInstance) {
      modalInstance.destroy()
      modalInstance = null
    }
    modalInstance = Markmap.create(modalSvgRef.value, options, modalRootData)

    if (modalResizeObserver) {
      modalResizeObserver.disconnect()
    }
    if (typeof ResizeObserver !== 'undefined') {
      let lastW = 0
      let lastH = 0
      modalResizeObserver = new ResizeObserver((entries) => {
        const rect = entries[0]?.contentRect
        if (!rect) return
        const w = Math.round(rect.width)
        const h = Math.round(rect.height)
        if (w === lastW && h === lastH) return
        lastW = w
        lastH = h
        modalInstance?.fit()
      })
      modalResizeObserver.observe(modalSvgRef.value)
    }
  } catch {
    // 静默兜底
  }
}

/**
 * 切换内联导图的全部展开 / 概览层级（原位更新 fold + renderData，复用 DOM 与 state 缓存，零闪烁零卡顿）
 */
async function toggleInlineExpand() {
  isAllExpanded.value = !isAllExpanded.value
  if (!inlineInstance?.state?.data) {
    await renderInline()
    return
  }
  const targetLevel = isAllExpanded.value ? 99 : props.initialExpandLevel
  mutateFoldInPlace(inlineInstance.state.data, targetLevel)
  await inlineInstance.renderData()
}

/**
 * 切换全屏灯箱导图的全部展开 / 概览层级
 */
async function toggleModalExpand() {
  modalAllExpanded.value = !modalAllExpanded.value
  if (!modalInstance?.state?.data) {
    await renderModal()
    return
  }
  const targetLevel = modalAllExpanded.value ? 99 : props.initialExpandLevel
  mutateFoldInPlace(modalInstance.state.data, targetLevel)
  await modalInstance.renderData()
}

function fitInline() {
  inlineInstance?.fit()
}

function zoomInlineIn() {
  inlineInstance?.rescale(1.25)
}

function zoomInlineOut() {
  inlineInstance?.rescale(0.8)
}

function fitModal() {
  modalInstance?.fit()
}

function zoomModalIn() {
  modalInstance?.rescale(1.25)
}

function zoomModalOut() {
  modalInstance?.rescale(0.8)
}

/**
 * 安全销毁内联 Markmap 实例与 ResizeObserver，防止脱离 DOM 后触发 d3-zoom SVGLength 报错
 */
function destroyInline() {
  if (resizeObserver) {
    resizeObserver.disconnect()
    resizeObserver = null
  }
  if (inlineInstance) {
    inlineInstance.destroy()
    inlineInstance = null
  }
}

/**
 * 切换导图 / 源码视图
 */
async function toggleViewMode(mode: 'map' | 'source') {
  if (mode === 'source') {
    destroyInline()
    viewMode.value = 'source'
    return
  }
  viewMode.value = 'map'
  await nextTick()
  if (!svgRef.value?.isConnected) return
  await renderInline()
  bindInlineResizeObserver()
}

/**
 * 复制 Markmap Markdown 源码
 */
async function copySource() {
  try {
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(markdownText.value)
    } else if (typeof document !== 'undefined') {
      const textarea = document.createElement('textarea')
      textarea.value = markdownText.value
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
 * 导出完整无裁切、独立自包含的矢量 SVG 文件
 * 去除实时缩放/平移 transform，按 <g>.getBBox()（回退 instance.state.rect）重算精确 viewBox，
 * 并内联当前深浅色变量与纯色背景底板，确保在任意查看器中打开均完整清晰
 */
function downloadSvg(target: 'inline' | 'modal') {
  if (typeof window === 'undefined') return
  const el = target === 'modal' ? modalSvgRef.value : svgRef.value
  const instance = target === 'modal' ? modalInstance : inlineInstance
  if (!el) return

  const liveG = el.querySelector<SVGGElement>('g')
  let x = 0
  let y = 0
  let width = 800
  let height = 460

  // 优先用真实渲染包围盒（覆盖路径、圆点与 foreignObject）；异常时回退 Markmap state.rect
  try {
    const bbox = liveG?.getBBox()
    if (bbox && bbox.width > 0 && bbox.height > 0) {
      x = bbox.x
      y = bbox.y
      width = bbox.width
      height = bbox.height
    } else if (instance?.state?.rect) {
      const r = instance.state.rect
      x = r.x1
      y = r.y1
      width = Math.max(r.x2 - r.x1, 100)
      height = Math.max(r.y2 - r.y1, 100)
    }
  } catch {
    if (instance?.state?.rect) {
      const r = instance.state.rect
      x = r.x1
      y = r.y1
      width = Math.max(r.x2 - r.x1, 100)
      height = Math.max(r.y2 - r.y1, 100)
    }
  }

  const pad = 36
  const vx = Math.floor(x - pad)
  const vy = Math.floor(y - pad)
  const vw = Math.ceil(width + pad * 2)
  const vh = Math.ceil(height + pad * 2)

  const clone = el.cloneNode(true) as SVGSVGElement
  clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg')
  clone.setAttribute('viewBox', `${vx} ${vy} ${vw} ${vh}`)
  clone.setAttribute('width', String(vw))
  clone.setAttribute('height', String(vh))
  clone.removeAttribute('class')
  clone.setAttribute('class', 'markmap')

  // 移除实时交互缩放/平移 transform，还原 1:1 自然坐标系，避免视口外节点被截断
  const clonedG = clone.querySelector('g')
  if (clonedG) {
    clonedG.removeAttribute('transform')
    clonedG.removeAttribute('style')
  }

  // 解析并内联当前深浅色 Markmap 变量，脱离站点 CSS 仍保持高对比配色
  const computedStyle = window.getComputedStyle(el)
  const varNames = [
    '--markmap-text-color',
    '--markmap-code-bg',
    '--markmap-code-color',
    '--markmap-circle-open-bg',
    '--markmap-a-color',
    '--markmap-a-hover-color',
    '--markmap-font',
  ]
  const inlineVars = varNames
    .map((name) => {
      const val = computedStyle.getPropertyValue(name).trim()
      return val ? `${name}: ${val};` : ''
    })
    .filter(Boolean)
    .join(' ')
  const bgColor = isDark.value ? '#0f172a' : '#ffffff'
  clone.setAttribute('style', `background: ${bgColor}; ${inlineVars}`)

  // 插入铺满 viewBox 的背景矩形，确保深色文字导出/浅色导出在第三方工具中不透明丢失对比度
  const bgRect = document.createElementNS('http://www.w3.org/2000/svg', 'rect')
  bgRect.setAttribute('x', String(vx))
  bgRect.setAttribute('y', String(vy))
  bgRect.setAttribute('width', String(vw))
  bgRect.setAttribute('height', String(vh))
  bgRect.setAttribute('fill', bgColor)
  const firstG = clone.querySelector('g')
  if (firstG) {
    clone.insertBefore(bgRect, firstG)
  } else {
    clone.prepend(bgRect)
  }

  const serializer = new XMLSerializer()
  const source = `<?xml version="1.0" encoding="UTF-8"?>\n${serializer.serializeToString(clone)}`
  const blob = new Blob([source], { type: 'image/svg+xml;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `${props.id || 'markmap'}.svg`
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}

/**
 * 打开全屏沉浸预览（记录并转移键盘焦点，默认全展开）
 */
async function openFullscreen() {
  if (typeof document !== 'undefined') {
    lastFocusedBeforeModal =
      document.activeElement instanceof HTMLElement ? document.activeElement : null
    document.body.style.overflow = 'hidden'
    window.addEventListener('keydown', onModalKeyDown)
  }
  modalAllExpanded.value = true
  isFullscreen.value = true
  await nextTick()
  await renderModal()
  closeBtnRef.value?.focus()
}

/**
 * 关闭全屏沉浸预览并还原焦点
 */
function closeFullscreen() {
  isFullscreen.value = false
  if (modalResizeObserver) {
    modalResizeObserver.disconnect()
    modalResizeObserver = null
  }
  if (modalInstance) {
    modalInstance.destroy()
    modalInstance = null
  }
  if (typeof document !== 'undefined') {
    document.body.style.overflow = ''
    window.removeEventListener('keydown', onModalKeyDown)
  }
  nextTick(() => {
    lastFocusedBeforeModal?.focus?.()
    lastFocusedBeforeModal = null
  })
}

function onModalKeyDown(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    closeFullscreen()
  } else if (e.key === '+' || e.key === '=') {
    e.preventDefault()
    zoomModalIn()
  } else if (e.key === '-') {
    e.preventDefault()
    zoomModalOut()
  } else if (e.key === '0') {
    e.preventDefault()
    fitModal()
  }
}

function bindInlineResizeObserver() {
  if (resizeObserver) {
    resizeObserver.disconnect()
    resizeObserver = null
  }
  if (typeof ResizeObserver !== 'undefined' && svgRef.value) {
    let lastW = 0
    let lastH = 0
    resizeObserver = new ResizeObserver((entries) => {
      const rect = entries[0]?.contentRect
      if (!rect || !svgRef.value?.isConnected) return
      const w = Math.round(rect.width)
      const h = Math.round(rect.height)
      if (w <= 0 || h <= 0 || (w === lastW && h === lastH)) return
      lastW = w
      lastH = h
      inlineInstance?.fit()
    })
    resizeObserver.observe(svgRef.value)
  }
}

onMounted(() => {
  renderInline()
  bindInlineResizeObserver()
})

onUnmounted(() => {
  if (resetCopyTimer) clearTimeout(resetCopyTimer)
  destroyInline()
  if (modalResizeObserver) {
    modalResizeObserver.disconnect()
    modalResizeObserver = null
  }
  if (modalInstance) {
    modalInstance.destroy()
    modalInstance = null
  }
  if (typeof document !== 'undefined') {
    document.body.style.overflow = ''
    window.removeEventListener('keydown', onModalKeyDown)
  }
})

watch(() => [markdownText.value, isDark.value, currentPalette.value], () => {
  if (viewMode.value === 'map') {
    renderInline()
  }
  if (isFullscreen.value) {
    renderModal()
  }
})
</script>

<template>
  <figure class="markmap-card markmap-wrapper" :class="{ 'markmap-dark': isDark, 'is-dark': isDark }">
    <!-- 顶部常驻轻量工具栏：不遮挡任何导图分支 -->
    <figcaption class="markmap-toolbar">
      <div class="markmap-toolbar-left">
        <span class="markmap-type-pill">
          <span class="i-lucide-network markmap-type-icon" aria-hidden="true" />
          <span>交互导图</span>
        </span>
        <span v-if="viewMode === 'map'" class="markmap-hint">
          点分支圆点可展开 / 收起
        </span>
      </div>

      <div class="markmap-toolbar-right">
        <div class="markmap-segmented" role="group" aria-label="视图切换">
          <button
            type="button"
            class="seg-btn"
            :class="{ 'is-active': viewMode === 'map' }"
            :aria-pressed="viewMode === 'map'"
            @click="toggleViewMode('map')"
          >
            导图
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

        <template v-if="viewMode === 'map'">
          <button
            type="button"
            class="toolbar-btn is-text"
            :aria-pressed="isAllExpanded"
            :title="isAllExpanded ? '收起为概览层级（字号更大）' : '展开全部节点'"
            @click="toggleInlineExpand"
          >
            <span
              :class="isAllExpanded ? 'i-lucide-chevrons-down-up' : 'i-lucide-chevrons-up-down'"
              aria-hidden="true"
            />
            <span class="toolbar-btn-label">{{ isAllExpanded ? '收起概览' : '全部展开' }}</span>
          </button>
          <button
            type="button"
            class="toolbar-btn"
            title="缩小"
            aria-label="缩小导图"
            @click="zoomInlineOut"
          >
            <span class="i-lucide-zoom-out" aria-hidden="true" />
          </button>
          <button
            type="button"
            class="toolbar-btn"
            title="放大"
            aria-label="放大导图"
            @click="zoomInlineIn"
          >
            <span class="i-lucide-zoom-in" aria-hidden="true" />
          </button>
          <button
            type="button"
            class="toolbar-btn"
            title="居中适应画布"
            aria-label="居中适应画布"
            @click="fitInline"
          >
            <span class="i-lucide-scan" aria-hidden="true" />
          </button>
        </template>

        <button
          type="button"
          class="toolbar-btn"
          :title="copied ? '已复制 Markdown 源码' : '复制源码'"
          :aria-label="copied ? '已复制 Markdown 源码' : '复制源码'"
          @click="copySource"
        >
          <span v-if="copied" class="i-lucide-check is-success" aria-hidden="true" />
          <span v-else class="i-lucide-copy" aria-hidden="true" />
        </button>

        <button
          v-if="viewMode === 'map'"
          type="button"
          class="toolbar-btn"
          title="下载 SVG 矢量图"
          aria-label="下载 SVG 矢量图"
          @click="downloadSvg('inline')"
        >
          <span class="i-lucide-download" aria-hidden="true" />
        </button>

        <button
          type="button"
          class="toolbar-btn is-primary"
          title="全屏沉浸展开全部节点浏览"
          @click="openFullscreen"
        >
          <span class="i-lucide-maximize-2" aria-hidden="true" />
          <span class="toolbar-btn-label">全屏</span>
        </button>
      </div>
    </figcaption>

    <!-- 源码视图 -->
    <div v-if="viewMode === 'source'" class="markmap-source-pane">
      <pre><code>{{ markdownText }}</code></pre>
    </div>

    <!-- 点阵画板视图 -->
    <div v-else class="markmap-stage" :style="{ height }">
      <div v-if="isLoading" class="markmap-loading">
        <span class="loading-spinner" />
        <span>正在构建交互思维导图…</span>
      </div>
      <svg ref="svgRef" class="markmap-svg markmap" />
    </div>

    <!-- 全屏沉浸灯箱（默认全部展开） -->
    <Teleport to="body">
      <div
        v-if="isFullscreen"
        class="markmap-modal-overlay markmap-wrapper"
        :class="{ 'markmap-dark': isDark, 'is-dark': isDark }"
        role="dialog"
        aria-modal="true"
        aria-label="Markmap 交互思维导图全屏预览"
        @click.self="closeFullscreen"
      >
        <div class="modal-floating-header">
          <div class="modal-title">
            <span class="i-lucide-network modal-title-icon" aria-hidden="true" />
            <span class="badge">交互导图全屏预览</span>
          </div>

          <div class="modal-tools">
            <button
              type="button"
              class="modal-btn is-text"
              :aria-pressed="modalAllExpanded"
              :title="modalAllExpanded ? '收起为概览层级' : '展开全部节点'"
              @click="toggleModalExpand"
            >
              <span
                :class="modalAllExpanded ? 'i-lucide-chevrons-down-up' : 'i-lucide-chevrons-up-down'"
                aria-hidden="true"
              />
              <span>{{ modalAllExpanded ? '收起' : '全展开' }}</span>
            </button>
            <span class="modal-divider" aria-hidden="true" />
            <button type="button" class="modal-btn" title="缩小 (-)" aria-label="缩小" @click="zoomModalOut">
              <span class="i-lucide-zoom-out" aria-hidden="true" />
            </button>
            <button type="button" class="modal-btn" title="放大 (+)" aria-label="放大" @click="zoomModalIn">
              <span class="i-lucide-zoom-in" aria-hidden="true" />
            </button>
            <button type="button" class="modal-btn" title="适应视口 (0)" aria-label="适应视口" @click="fitModal">
              <span class="i-lucide-scan" aria-hidden="true" />
            </button>
            <span class="modal-divider" aria-hidden="true" />
            <button type="button" class="modal-btn" title="下载 SVG" aria-label="下载 SVG" @click="downloadSvg('modal')">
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

        <div class="modal-stage">
          <svg ref="modalSvgRef" class="markmap-modal-svg markmap" />
        </div>

        <div class="modal-floating-footer">
          <span>滚轮缩放 · 拖拽平移 · 点圆点折叠/展开 · <kbd>+</kbd>/<kbd>-</kbd> · <kbd>0</kbd> 适应 · <kbd>Esc</kbd> 退出</span>
        </div>
      </div>
    </Teleport>
  </figure>
</template>

<style scoped>
.markmap-card {
  position: relative;
  margin: 22px 0;
  border-radius: 12px;
  border: 1px solid var(--vp-c-divider);
  background-color: var(--vp-c-bg-soft);
  box-shadow: 0 2px 12px rgba(15, 23, 42, 0.04);
  overflow: hidden;
}

.markmap-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 12px;
  background-color: var(--vp-c-bg-alt);
  border-bottom: 1px solid var(--vp-c-divider);
}

.markmap-toolbar-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.markmap-type-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  font-weight: 600;
  color: var(--vp-c-text-1);
}

.markmap-type-icon {
  font-size: 13.5px;
  color: var(--vp-c-brand-1);
}

.markmap-hint {
  font-size: 11.5px;
  color: var(--vp-c-text-3);
}

.markmap-toolbar-right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
}

.markmap-segmented {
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
.modal-btn:focus-visible {
  outline: 2px solid var(--vp-c-brand-1);
  outline-offset: 2px;
}

/* 源码视图 */
.markmap-source-pane {
  padding: 16px 18px;
  background-color: var(--vp-code-block-bg);
  overflow-x: auto;
  max-height: 520px;
}

.markmap-source-pane pre {
  margin: 0;
  font-family: var(--vp-font-family-mono);
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--vp-c-text-1);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

/* 微点阵画板主体 */
.markmap-stage {
  position: relative;
  width: 100%;
  background-color: var(--vp-c-bg);
  background-image: radial-gradient(color-mix(in oklab, var(--vp-c-text-3) 26%, transparent) 1px, transparent 1px);
  background-size: 18px 18px;
}

.markmap-svg,
.markmap-modal-svg {
  display: block;
  width: 100%;
  height: 100%;
  cursor: grab;
}

.markmap-card :deep(.markmap-svg > g),
.markmap-modal-overlay :deep(.markmap-modal-svg > g) {
  will-change: transform;
}

.markmap-svg:active,
.markmap-modal-svg:active {
  cursor: grabbing;
}

.markmap-loading {
  position: absolute;
  inset: 0;
  z-index: 2;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  color: var(--vp-c-text-2);
  font-size: 13.5px;
  background-color: color-mix(in oklab, var(--vp-c-bg) 82%, transparent);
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

/* 节点文字与内联代码胶囊深浅色高对比适配 */
.markmap-card :deep(.markmap-node code),
.markmap-modal-overlay :deep(.markmap-node code) {
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 0.9em;
  font-family: var(--vp-font-family-mono);
}

/* 深色模式 foreignObject 节点文本覆盖见末尾非 scoped <style>（html.dark 作用域），规避 SSG 水合丢失 .is-dark class */

/* 全屏沉浸灯箱 */
.markmap-modal-overlay {
  position: fixed;
  inset: 0;
  width: 100vw;
  height: 100vh;
  z-index: 99999;
  background-color: var(--vp-c-bg);
  background-image: radial-gradient(color-mix(in oklab, var(--vp-c-text-3) 22%, transparent) 1px, transparent 1px);
  background-size: 22px 22px;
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
  gap: 12px;
  white-space: nowrap;
  padding: 6px 12px 6px 14px;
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
  gap: 7px;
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
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  min-width: 32px;
  height: 32px;
  padding: 0 7px;
  border-radius: 9999px;
  background-color: transparent;
  border: 1px solid transparent;
  color: var(--vp-c-text-2);
  font-size: 12px;
  font-weight: 500;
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

.modal-stage {
  width: 100vw;
  height: 100vh;
  padding: 72px 28px 60px;
  box-sizing: border-box;
  overflow: hidden;
}

.markmap-modal-svg {
  overflow: visible;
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
  .markmap-hint,
  .toolbar-btn-label {
    display: none;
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
 * 避免 SSG 水合阶段 .markmap-card 尚未挂载 .is-dark class 导致首屏节点文字对比度偏低。
 */
html.dark .markmap-card .markmap-node > g > foreignObject div,
html.dark .markmap-modal-overlay .markmap-node > g > foreignObject div {
  color: #e2e8f0;
}
</style>
