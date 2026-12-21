<!--
 * 高清交互式正文图片灯箱组件 (VpImageLightbox)
 * 对齐 Mermaid 全屏悬浮胶囊视觉语言：支持 1:1 原图切换、光标锚点无级缩放、拖拽平移、旋转、同页画廊切换、复制与下载
 * @author Ateng
 * @since 2026-12-15
-->

<script setup lang="ts">
import { ref, computed, watch, onUnmounted, nextTick } from 'vue'
import { useImageLightbox } from '../composables/useImageLightbox'

const MIN_ZOOM = 0.25
const MAX_ZOOM = 5.0
const ZOOM_STEP = 0.25

const {
  isOpen,
  images,
  currentIndex,
  hoveredTarget,
  closeLightbox,
  prevImage,
  nextImage,
  updateCurrentNaturalSize,
} = useImageLightbox()

const zoomScale = ref(1.0)
const fitScale = ref(1.0)
const rotation = ref(0)
const panOffset = ref({ x: 0, y: 0 })
const imgSize = ref({ width: 800, height: 600 })
const isDragging = ref(false)
const didDrag = ref(false)
const copied = ref(false)
const toastMessage = ref('')

const closeBtnRef = ref<HTMLButtonElement | null>(null)
let lastFocusedBeforeModal: HTMLElement | null = null
const activePointers = new Map<number, { x: number; y: number }>()
let pointerStart = { x: 0, y: 0 }
let panStart = { x: 0, y: 0 }
let pinchStartDist = 0
let pinchStartScale = 1
let toastTimer: ReturnType<typeof setTimeout> | null = null
let copyTimer: ReturnType<typeof setTimeout> | null = null

const currentImage = computed(() => images.value[currentIndex.value] ?? null)
const hasMultiple = computed(() => images.value.length > 1)
const isNearOneToOne = computed(() => Math.abs(zoomScale.value - 1.0) < 0.04)

const hoverBadgeStyle = computed(() => {
  const hovered = hoveredTarget.value
  if (!hovered || typeof window === 'undefined') return null
  // 若图片顶部已滚入固定导航栏（约 64px）下方，自动避让至可见安全区；整图几乎离开视口则隐藏
  if (hovered.rect.top + hovered.rect.height < 96) return null
  const rightOffset = Math.max(window.innerWidth - hovered.rect.right + 10, 12)
  const topOffset = Math.max(hovered.rect.top + 10, 72)
  return {
    top: `${topOffset}px`,
    right: `${rightOffset}px`,
  }
})

/**
 * 根据旋转角度计算逻辑外接盒尺寸
 */
const stageDimensions = computed(() => {
  const isQuarterTurn = Math.abs(rotation.value % 180) === 90
  return {
    width: isQuarterTurn ? imgSize.value.height : imgSize.value.width,
    height: isQuarterTurn ? imgSize.value.width : imgSize.value.height,
  }
})

function showToast(msg: string) {
  toastMessage.value = msg
  if (toastTimer) clearTimeout(toastTimer)
  toastTimer = setTimeout(() => {
    toastMessage.value = ''
  }, 2400)
}

function clampScale(value: number): number {
  return Number(Math.min(Math.max(value, MIN_ZOOM), MAX_ZOOM).toFixed(2))
}

/**
 * 计算视口最大安全铺满倍率（不超过 100% 原图像素，确保大图一屏完整预览且留足边距）
 */
function computeFitScale(): number {
  if (typeof window === 'undefined') return 1.0
  const vw = window.innerWidth
  const vh = window.innerHeight
  const horizontalReserve = hasMultiple.value && vw >= 768 ? 148 : 48
  const safeW = Math.max(vw - horizontalReserve, 240)
  const safeH = Math.max(vh - 136, 200)

  const effW = stageDimensions.value.width || 800
  const effH = stageDimensions.value.height || 600
  const ratio = Math.min(safeW / effW, safeH / effH)

  return clampScale(ratio >= 1.0 ? 1.0 : ratio)
}

function resetViewToFit() {
  const nextFit = computeFitScale()
  fitScale.value = nextFit
  zoomScale.value = nextFit
  panOffset.value = { x: 0, y: 0 }
}

function setOneToOne() {
  zoomScale.value = 1.0
  panOffset.value = { x: 0, y: 0 }
}

function zoomIn() {
  zoomScale.value = clampScale(zoomScale.value + ZOOM_STEP)
}

function zoomOut() {
  zoomScale.value = clampScale(zoomScale.value - ZOOM_STEP)
}

function rotateLeft() {
  rotation.value = (rotation.value - 90) % 360
  resetViewToFit()
}

function rotateRight() {
  rotation.value = (rotation.value + 90) % 360
  resetViewToFit()
}

/**
 * 双击画布在「自适应铺满」与「100% 原始像素」间快速切换
 */
function handleDoubleClick() {
  if (fitScale.value < 0.96) {
    if (isNearOneToOne.value) {
      resetViewToFit()
    } else {
      setOneToOne()
    }
  } else {
    if (isNearOneToOne.value) {
      zoomScale.value = 2.0
      panOffset.value = { x: 0, y: 0 }
    } else {
      setOneToOne()
    }
  }
}

/**
 * 滚轮以鼠标指针为锚点无级缩放，保证放大目标像素不跑偏
 */
function handleWheel(event: WheelEvent) {
  event.preventDefault()
  if (typeof window === 'undefined') return

  const oldScale = zoomScale.value
  const factor = event.deltaY < 0 ? 1.15 : 1 / 1.15
  const newScale = clampScale(oldScale * factor)
  if (newScale === oldScale) return

  const centerX = window.innerWidth / 2
  const centerY = window.innerHeight / 2
  const cursorX = event.clientX - centerX
  const cursorY = event.clientY - centerY

  const imgX = (cursorX - panOffset.value.x) / oldScale
  const imgY = (cursorY - panOffset.value.y) / oldScale

  zoomScale.value = newScale
  panOffset.value = {
    x: cursorX - imgX * newScale,
    y: cursorY - imgY * newScale,
  }
}

function getPointerDistance(p1: { x: number; y: number }, p2: { x: number; y: number }): number {
  return Math.hypot(p2.x - p1.x, p2.y - p1.y)
}

function handlePointerDown(event: PointerEvent) {
  if (event.button !== 0 && event.pointerType === 'mouse') return
  const target = event.currentTarget as HTMLElement | null
  target?.setPointerCapture?.(event.pointerId)

  activePointers.set(event.pointerId, { x: event.clientX, y: event.clientY })
  didDrag.value = false

  if (activePointers.size === 1) {
    isDragging.value = true
    pointerStart = { x: event.clientX, y: event.clientY }
    panStart = { ...panOffset.value }
  } else if (activePointers.size === 2) {
    isDragging.value = false
    const pts = Array.from(activePointers.values())
    pinchStartDist = getPointerDistance(pts[0], pts[1])
    pinchStartScale = zoomScale.value
  }
}

function handlePointerMove(event: PointerEvent) {
  if (!activePointers.has(event.pointerId)) return
  activePointers.set(event.pointerId, { x: event.clientX, y: event.clientY })

  if (activePointers.size === 2 && pinchStartDist > 0) {
    const pts = Array.from(activePointers.values())
    const dist = getPointerDistance(pts[0], pts[1])
    zoomScale.value = clampScale(pinchStartScale * (dist / pinchStartDist))
    didDrag.value = true
    return
  }

  if (!isDragging.value) return
  const dx = event.clientX - pointerStart.x
  const dy = event.clientY - pointerStart.y
  if (Math.abs(dx) > 4 || Math.abs(dy) > 4) {
    didDrag.value = true
  }
  panOffset.value = {
    x: panStart.x + dx,
    y: panStart.y + dy,
  }
}

function handlePointerUp(event: PointerEvent) {
  activePointers.delete(event.pointerId)
  if (activePointers.size < 2) {
    pinchStartDist = 0
  }
  if (activePointers.size === 0) {
    isDragging.value = false
  }
}

/**
 * 点击遮罩空白区域关闭灯箱（拖拽松手不误关）
 */
function handleBackdropClick(event: MouseEvent) {
  if (didDrag.value) {
    didDrag.value = false
    return
  }
  const target = event.target as HTMLElement | null
  if (target?.classList.contains('lightbox-body')) {
    closeLightbox()
  }
}

function handleLightboxImgLoad(event: Event) {
  const img = event.target as HTMLImageElement | null
  if (!img || img.naturalWidth <= 0 || img.naturalHeight <= 0) return

  const changed =
    imgSize.value.width !== img.naturalWidth || imgSize.value.height !== img.naturalHeight
  imgSize.value = { width: img.naturalWidth, height: img.naturalHeight }
  updateCurrentNaturalSize(img.naturalWidth, img.naturalHeight)

  if (changed) {
    resetViewToFit()
  }
}

/**
 * 下载当前原图（同源/CORS 直下，受限则新标签页打开）
 */
async function downloadImage() {
  const item = currentImage.value
  if (!item || typeof document === 'undefined') return

  const rawName = item.src.split('?')[0].split('#')[0].split('/').pop() || 'zenith-image.png'
  try {
    const resp = await fetch(item.src)
    if (!resp.ok) throw new Error('fetch failed')
    const blob = await resp.blob()
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = rawName
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)
    showToast('已开始下载原图')
  } catch {
    window.open(item.src, '_blank', 'noopener,noreferrer')
    showToast('已在新标签页打开原图')
  }
}

/**
 * 将同源图片转为高清 PNG Blob 以便写入系统剪贴板
 */
async function convertToPngBlob(src: string): Promise<Blob> {
  const resp = await fetch(src)
  if (!resp.ok) throw new Error('fetch failed')
  const blob = await resp.blob()
  if (blob.type === 'image/png') return blob

  const objectUrl = URL.createObjectURL(blob)
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const el = new Image()
      el.onload = () => resolve(el)
      el.onerror = reject
      el.src = objectUrl
    })
    const canvas = document.createElement('canvas')
    canvas.width = img.naturalWidth || imgSize.value.width
    canvas.height = img.naturalHeight || imgSize.value.height
    const ctx = canvas.getContext('2d')
    if (!ctx) throw new Error('canvas context unavailable')
    ctx.drawImage(img, 0, 0)

    const pngBlob = await new Promise<Blob | null>((resolve) =>
      canvas.toBlob((res) => resolve(res), 'image/png')
    )
    if (!pngBlob) throw new Error('png export failed')
    return pngBlob
  } finally {
    URL.revokeObjectURL(objectUrl)
  }
}

/**
 * 复制高清图片到剪贴板；遇跨域或受限环境自动降级复制图片链接
 */
async function copyImage() {
  const item = currentImage.value
  if (!item || typeof window === 'undefined') return

  let copiedAsImage = false
  try {
    if (navigator.clipboard?.write && typeof ClipboardItem !== 'undefined') {
      const pngBlob = await convertToPngBlob(item.src)
      await navigator.clipboard.write([new ClipboardItem({ 'image/png': pngBlob })])
      copiedAsImage = true
      showToast('已复制高清图片到剪贴板')
    }
  } catch {
    copiedAsImage = false
  }

  if (!copiedAsImage) {
    try {
      const absoluteUrl = new URL(item.src, window.location.href).href
      await navigator.clipboard.writeText(absoluteUrl)
      showToast('跨域或浏览器限制，已改为复制图片链接')
    } catch {
      showToast('复制失败，请尝试右键保存图片')
      return
    }
  }

  copied.value = true
  if (copyTimer) clearTimeout(copyTimer)
  copyTimer = setTimeout(() => {
    copied.value = false
  }, 2000)
}

/**
 * 捕获阶段键盘事件监听：灯箱激活时拦截全局 J/K/T/? 与 Esc，防止底层误翻页或提前退出 Zen Mode
 */
function handleWindowKeyDown(event: KeyboardEvent) {
  if (!isOpen.value) return

  if (event.key === 'Escape') {
    event.preventDefault()
    event.stopPropagation()
    closeLightbox()
    return
  }

  if (event.key === 'ArrowLeft') {
    event.preventDefault()
    event.stopPropagation()
    prevImage()
    return
  }

  if (event.key === 'ArrowRight') {
    event.preventDefault()
    event.stopPropagation()
    nextImage()
    return
  }

  if (event.key === '+' || event.key === '=') {
    event.preventDefault()
    event.stopPropagation()
    zoomIn()
    return
  }

  if (event.key === '-' || event.key === '_') {
    event.preventDefault()
    event.stopPropagation()
    zoomOut()
    return
  }

  if (event.key === '0') {
    event.preventDefault()
    event.stopPropagation()
    setOneToOne()
    return
  }

  if ((event.key === 'f' || event.key === 'F') && !event.altKey && !event.ctrlKey && !event.metaKey) {
    event.preventDefault()
    event.stopPropagation()
    resetViewToFit()
    return
  }

  if ((event.key === 'r' || event.key === 'R') && !event.ctrlKey && !event.metaKey) {
    event.preventDefault()
    event.stopPropagation()
    rotateRight()
    return
  }

  // 屏蔽可能穿透到底层全局阅读快捷键的单键
  if (
    ['j', 'J', 'k', 'K', 't', 'T', '?', '/'].includes(event.key) &&
    !event.ctrlKey &&
    !event.metaKey &&
    !event.altKey
  ) {
    event.stopPropagation()
  }
}

function handleWindowResize() {
  if (!isOpen.value) return
  fitScale.value = computeFitScale()
}

watch(
  [isOpen, currentIndex],
  ([open]) => {
    if (typeof document === 'undefined') return
    if (open && currentImage.value) {
      rotation.value = 0
      copied.value = false
      imgSize.value = {
        width: currentImage.value.naturalWidth || 800,
        height: currentImage.value.naturalHeight || 600,
      }
      resetViewToFit()
    }
  },
  { immediate: true }
)

watch(isOpen, (open) => {
  if (typeof window === 'undefined') return
  if (open) {
    lastFocusedBeforeModal =
      document.activeElement instanceof HTMLElement ? document.activeElement : null
    document.body.style.overflow = 'hidden'
    window.addEventListener('keydown', handleWindowKeyDown, { capture: true })
    window.addEventListener('resize', handleWindowResize)
    nextTick(() => {
      closeBtnRef.value?.focus()
    })
  } else {
    document.body.style.overflow = ''
    window.removeEventListener('keydown', handleWindowKeyDown, { capture: true })
    window.removeEventListener('resize', handleWindowResize)
    activePointers.clear()
    isDragging.value = false
    toastMessage.value = ''
    nextTick(() => {
      lastFocusedBeforeModal?.focus?.()
      lastFocusedBeforeModal = null
    })
  }
})

onUnmounted(() => {
  if (typeof window !== 'undefined') {
    document.body.style.overflow = ''
    window.removeEventListener('keydown', handleWindowKeyDown, { capture: true })
    window.removeEventListener('resize', handleWindowResize)
  }
  if (toastTimer) clearTimeout(toastTimer)
  if (copyTimer) clearTimeout(copyTimer)
})
</script>

<template>
  <Teleport to="body">
    <!-- 正文图片悬停右上角高清微标（不破坏 Markdown 段落 DOM 结构） -->
    <Transition name="vp-hover-pill-fade">
      <div
        v-if="hoveredTarget && hoverBadgeStyle && !isOpen"
        class="vp-image-hover-pill"
        :style="hoverBadgeStyle"
        aria-hidden="true"
      >
        <span class="i-lucide-maximize-2 hover-pill-icon" />
        <span v-if="hoveredTarget.naturalWidth > 0" class="hover-pill-dims">
          {{ hoveredTarget.naturalWidth }}×{{ hoveredTarget.naturalHeight }}
        </span>
        <span>高清查看</span>
      </div>
    </Transition>

    <!-- 全屏高清交互灯箱 -->
    <Transition name="vp-lightbox-fade">
      <div
        v-if="isOpen && currentImage"
        class="vp-lightbox-overlay"
        role="dialog"
        aria-modal="true"
        :aria-label="currentImage.caption || '图片高清预览'"
      >
        <!-- 顶部悬浮胶囊工具栏 -->
        <div class="lightbox-floating-header">
          <div class="lightbox-meta">
            <span v-if="hasMultiple" class="counter-pill">
              {{ currentIndex + 1 }} / {{ images.length }}
            </span>
            <span
              class="caption-text"
              :title="currentImage.caption || '高清图片预览'"
            >
              {{ currentImage.caption || '高清图片预览' }}
            </span>
            <span v-if="imgSize.width > 0" class="dims-pill">
              {{ imgSize.width }}×{{ imgSize.height }}
            </span>
            <span class="scale-pill">{{ Math.round(zoomScale * 100) }}%</span>
          </div>

          <div class="lightbox-divider" />

          <div class="lightbox-tools">
            <button type="button" class="lightbox-btn" title="缩小 (-)" aria-label="缩小" @click="zoomOut">
              <span class="i-lucide-zoom-out" aria-hidden="true" />
            </button>
            <button type="button" class="lightbox-btn" title="放大 (+)" aria-label="放大" @click="zoomIn">
              <span class="i-lucide-zoom-in" aria-hidden="true" />
            </button>
            <button type="button" class="lightbox-btn" title="自适应铺满 (F)" aria-label="自适应铺满" @click="resetViewToFit">
              <span class="i-lucide-scan" aria-hidden="true" />
            </button>
            <button
              type="button"
              class="lightbox-btn text-btn"
              :class="{ active: isNearOneToOne }"
              title="1:1 原始像素尺寸 (0 / 双击)"
              aria-label="切换至 1:1 原始像素尺寸"
              @click="setOneToOne"
            >
              1:1
            </button>

            <span class="tools-sep" aria-hidden="true" />

            <button type="button" class="lightbox-btn" title="逆时针旋转 90°" aria-label="逆时针旋转 90 度" @click="rotateLeft">
              <span class="i-lucide-rotate-ccw" aria-hidden="true" />
            </button>
            <button type="button" class="lightbox-btn" title="顺时针旋转 90° (R)" aria-label="顺时针旋转 90 度" @click="rotateRight">
              <span class="i-lucide-rotate-cw" aria-hidden="true" />
            </button>

            <span class="tools-sep" aria-hidden="true" />

            <button
              type="button"
              class="lightbox-btn"
              :title="copied ? '已复制' : '复制高清图片'"
              :aria-label="copied ? '已复制图片' : '复制高清图片'"
              @click="copyImage"
            >
              <span v-if="copied" class="i-lucide-check is-success" aria-hidden="true" />
              <span v-else class="i-lucide-copy" aria-hidden="true" />
            </button>
            <button type="button" class="lightbox-btn" title="下载原图" aria-label="下载原图" @click="downloadImage">
              <span class="i-lucide-download" aria-hidden="true" />
            </button>
            <button
              ref="closeBtnRef"
              type="button"
              class="lightbox-btn close-btn"
              title="退出灯箱 (Esc)"
              aria-label="退出灯箱"
              @click="closeLightbox"
            >
              <span class="i-lucide-x" aria-hidden="true" />
            </button>
          </div>
        </div>

        <!-- 画廊左右切图悬浮按钮 -->
        <button
          v-if="hasMultiple"
          type="button"
          class="lightbox-nav-btn prev-btn"
          title="上一张 (←)"
          aria-label="上一张"
          @click="prevImage"
        >
          <span class="i-lucide-chevron-left" />
        </button>
        <button
          v-if="hasMultiple"
          type="button"
          class="lightbox-nav-btn next-btn"
          title="下一张 (→)"
          aria-label="下一张"
          @click="nextImage"
        >
          <span class="i-lucide-chevron-right" />
        </button>

        <!-- 交互画布主体 -->
        <div
          class="lightbox-body"
          @wheel="handleWheel"
          @pointerdown="handlePointerDown"
          @pointermove="handlePointerMove"
          @pointerup="handlePointerUp"
          @pointercancel="handlePointerUp"
          @dblclick="handleDoubleClick"
          @click="handleBackdropClick"
        >
          <div
            class="lightbox-stage"
            :style="{
              width: `${stageDimensions.width}px`,
              height: `${stageDimensions.height}px`,
              transform: `translate3d(${panOffset.x}px, ${panOffset.y}px, 0) scale(${zoomScale})`,
              cursor: isDragging ? 'grabbing' : 'grab',
            }"
          >
            <img
              :key="currentImage.src"
              :src="currentImage.src"
              :alt="currentImage.alt"
              class="lightbox-img"
              draggable="false"
              :style="{
                width: `${imgSize.width}px`,
                height: `${imgSize.height}px`,
                transform: rotation ? `rotate(${rotation}deg)` : undefined,
              }"
              @load="handleLightboxImgLoad"
            />
          </div>
        </div>

        <!-- 操作反馈 Toast -->
        <Transition name="vp-hover-pill-fade">
          <div v-if="toastMessage" class="lightbox-toast" role="status" aria-live="polite">
            {{ toastMessage }}
          </div>
        </Transition>

        <!-- 底部悬浮快捷手势引导栏 -->
        <div class="lightbox-floating-footer">
          <span>
            滚轮缩放 · 拖拽平移 · 双击切换 <kbd>1:1</kbd>
            <template v-if="hasMultiple"> · <kbd>←</kbd>/<kbd>→</kbd> 切图</template>
            · <kbd>F</kbd> 适应 · <kbd>R</kbd> 旋转 · <kbd>Esc</kbd> 退出
          </span>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
/* 正文图片悬停右上角高清查看微标 */
.vp-image-hover-pill {
  position: fixed;
  z-index: 40;
  pointer-events: none;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border-radius: 9999px;
  font-size: 12px;
  font-weight: 500;
  line-height: 1;
  color: #f8fafc;
  background: rgba(15, 23, 42, 0.78);
  border: 1px solid rgba(255, 255, 255, 0.16);
  box-shadow: 0 6px 18px rgba(0, 0, 0, 0.22);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  white-space: nowrap;
}

.hover-pill-icon {
  font-size: 13px;
  flex-shrink: 0;
}

.hover-pill-dims {
  font-family: var(--vp-font-family-mono);
  font-size: 11px;
  opacity: 0.85;
}

@media (hover: none) {
  .vp-image-hover-pill {
    display: none;
  }
}

/* 全屏高清灯箱遮罩（对齐 Mermaid 全屏沉浸设计语言：微点阵画板 + oklab 混色 + 深浅色自适应） */
.vp-lightbox-overlay {
  position: fixed;
  inset: 0;
  width: 100vw;
  height: 100vh;
  z-index: 99999;
  background-color: color-mix(in oklab, var(--vp-c-bg) 95%, var(--vp-c-text-1) 5%);
  background-image: radial-gradient(color-mix(in oklab, var(--vp-c-text-3) 20%, transparent) 1px, transparent 1px);
  background-size: 22px 22px;
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

/* 顶部悬浮控制胶囊 */
.lightbox-floating-header {
  position: absolute;
  top: 16px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 100;
  max-width: calc(100vw - 32px);
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 12px 6px 14px;
  background-color: color-mix(in oklab, var(--vp-c-bg-elv) 92%, transparent);
  border: 1px solid var(--vp-c-divider);
  border-radius: 9999px;
  box-shadow: 0 10px 30px rgba(15, 23, 42, 0.14);
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
  user-select: none;
  overflow-x: auto;
  scrollbar-width: none;
}

.lightbox-floating-header::-webkit-scrollbar {
  display: none;
}

.lightbox-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex-shrink: 1;
}

.counter-pill,
.dims-pill,
.scale-pill {
  font-size: 12px;
  font-weight: 500;
  font-family: var(--vp-font-family-mono);
  color: var(--vp-c-text-2);
  background: var(--vp-c-bg-mute);
  padding: 2px 8px;
  border-radius: 9999px;
  border: 1px solid var(--vp-c-divider);
  white-space: nowrap;
  flex-shrink: 0;
}

.counter-pill {
  color: var(--vp-c-brand-1);
  background: var(--vp-c-brand-soft);
  border-color: transparent;
  font-weight: 600;
}

.scale-pill {
  min-width: 48px;
  text-align: center;
}

.caption-text {
  font-size: 13px;
  font-weight: 600;
  color: var(--vp-c-text-1);
  max-width: 240px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.lightbox-divider,
.tools-sep {
  width: 1px;
  height: 18px;
  background-color: var(--vp-c-divider);
  flex-shrink: 0;
}

.lightbox-tools {
  display: flex;
  align-items: center;
  gap: 3px;
  flex-shrink: 0;
}

.lightbox-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: 9999px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--vp-c-text-2);
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
  font-size: 15px;
}

.lightbox-btn.text-btn {
  width: auto;
  padding: 0 9px;
  font-size: 12px;
  font-weight: 600;
  font-family: var(--vp-font-family-mono);
}

.lightbox-btn:focus-visible,
.lightbox-nav-btn:focus-visible {
  outline: 2px solid var(--vp-c-brand-1);
  outline-offset: 2px;
}

.lightbox-btn .is-success {
  color: #10b981;
}

.lightbox-btn:hover {
  background-color: var(--vp-c-bg-mute);
  color: var(--vp-c-text-1);
}

.lightbox-btn.active {
  background-color: var(--vp-c-brand-soft);
  color: var(--vp-c-brand-1);
}

.lightbox-btn.close-btn:hover {
  background-color: var(--vp-c-danger-soft);
  color: var(--vp-c-danger-1);
}

/* 画廊左右切图按钮 */
.lightbox-nav-btn {
  position: absolute;
  top: 50%;
  transform: translateY(-50%);
  z-index: 95;
  width: 42px;
  height: 42px;
  border-radius: 9999px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 20px;
  color: var(--vp-c-text-1);
  background-color: var(--vp-c-bg-elv);
  border: 1px solid var(--vp-c-divider);
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.14);
  backdrop-filter: blur(10px);
  cursor: pointer;
  transition: transform 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.lightbox-nav-btn:hover {
  border-color: var(--vp-c-brand-1);
  color: var(--vp-c-brand-1);
  transform: translateY(-50%) scale(1.06);
}

.lightbox-nav-btn.prev-btn {
  left: 18px;
}

.lightbox-nav-btn.next-btn {
  right: 18px;
}

/* 交互画布容器 */
.lightbox-body {
  width: 100vw;
  height: 100vh;
  overflow: hidden;
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  user-select: none;
  touch-action: none;
}

.lightbox-stage {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  transform-origin: center center;
  will-change: transform;
}

.lightbox-img {
  display: block;
  max-width: none !important;
  max-height: none !important;
  border-radius: 6px;
  border: 1px solid var(--vp-c-divider);
  background-color: var(--vp-c-bg);
  box-shadow: 0 20px 56px rgba(0, 0, 0, 0.22);
  pointer-events: auto;
  user-select: none;
  image-rendering: auto;
}

/* Toast 与底部提示条 */
.lightbox-toast {
  position: absolute;
  bottom: 58px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 105;
  padding: 6px 14px;
  border-radius: 9999px;
  font-size: 12px;
  font-weight: 500;
  color: #f8fafc;
  background: rgba(15, 23, 42, 0.9);
  border: 1px solid rgba(255, 255, 255, 0.14);
  box-shadow: 0 8px 20px rgba(0, 0, 0, 0.22);
  white-space: nowrap;
}

.lightbox-floating-footer {
  position: absolute;
  bottom: 16px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 100;
  max-width: calc(100vw - 32px);
  pointer-events: none;
  font-size: 12px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  color: var(--vp-c-text-2);
  background: color-mix(in oklab, var(--vp-c-bg-elv) 92%, transparent);
  border: 1px solid var(--vp-c-divider);
  padding: 6px 14px;
  border-radius: 9999px;
  box-shadow: 0 4px 12px rgba(15, 23, 42, 0.08);
  backdrop-filter: blur(10px);
}

.lightbox-floating-footer kbd {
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

@media (max-width: 768px) {
  .caption-text,
  .dims-pill,
  .lightbox-divider {
    display: none;
  }

  .lightbox-nav-btn {
    width: 36px;
    height: 36px;
    font-size: 18px;
  }

  .lightbox-nav-btn.prev-btn {
    left: 10px;
  }

  .lightbox-nav-btn.next-btn {
    right: 10px;
  }
}

/* 过渡动效 */
@media (prefers-reduced-motion: no-preference) {
  .vp-lightbox-fade-enter-active,
  .vp-lightbox-fade-leave-active,
  .vp-hover-pill-fade-enter-active,
  .vp-hover-pill-fade-leave-active {
    transition: opacity 0.18s ease;
  }
}

.vp-lightbox-fade-enter-from,
.vp-lightbox-fade-leave-to,
.vp-hover-pill-fade-enter-from,
.vp-hover-pill-fade-leave-to {
  opacity: 0;
}
</style>
