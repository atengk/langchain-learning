/**
 * 高清交互图片灯箱状态管理与正文图片自动接管 Composable
 * 替代 medium-zoom，支持 1:1 原始像素、无级缩放、拖拽平移、画廊切换与悬浮高清提示
 * @author Ateng
 * @since 2026-12-15
 */

import { ref, watch, nextTick, onMounted, onUnmounted, type Ref } from 'vue'
import { useRoute, useData } from 'vitepress'

/**
 * 灯箱画廊中的单张图片元数据
 */
export interface LightboxImageItem {
  /** 图片有效地址 */
  src: string
  /** 替代文本 */
  alt: string
  /** 展示图注（优先取 figcaption，回退 alt） */
  caption: string
  /** 原图自然宽度（像素） */
  naturalWidth: number
  /** 原图自然高度（像素） */
  naturalHeight: number
}

/**
 * 当前鼠标悬停正文图片的信息与视口定位坐标
 */
export interface HoveredImageInfo {
  /** 目标图片 DOM 元素 */
  element: HTMLImageElement
  /** 视口矩形坐标 */
  rect: { top: number; right: number; width: number; height: number }
  /** 原图自然宽度（像素） */
  naturalWidth: number
  /** 原图自然高度（像素） */
  naturalHeight: number
}

const isOpen = ref(false)
const images = ref<LightboxImageItem[]>([])
const currentIndex = ref(0)
const hoveredTarget = ref<HoveredImageInfo | null>(null)

let isGlobalBound = false
let activeEnabledRef: Ref<boolean> | null = null
let rafId: number | null = null

const EXCLUDED_ANCESTORS = '.mermaid-card, .mermaid-wrapper, .markmap-wrapper, .vp-lightbox-overlay'

/**
 * 判断图片元素是否符合进入高清灯箱的资格
 * 自动排除 .no-zoom/.logo、隐藏图（如深浅色双模非当前图）、链接包裹图及微型图标/徽章
 * @param img 正文图片 DOM 元素
 * @returns 是否允许加入灯箱交互
 */
export function isEligibleLightboxImage(img: HTMLImageElement): boolean {
  if (typeof window === 'undefined') return false
  if (!img.closest('.vp-doc')) return false
  if (img.classList.contains('no-zoom') || img.classList.contains('logo')) return false
  if (img.closest(EXCLUDED_ANCESTORS)) return false
  if (img.closest('a')) return false

  const src = img.currentSrc || img.getAttribute('src') || ''
  if (!src) return false

  const style = window.getComputedStyle(img)
  if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') {
    return false
  }
  if (img.offsetParent === null && style.position !== 'fixed') {
    return false
  }

  // 兼容 loading="lazy" 尚未进入视口加载完成的图片提前入列画廊
  if (!img.complete) {
    const attrW = Number(img.getAttribute('width'))
    const attrH = Number(img.getAttribute('height'))
    if ((attrW > 0 && attrW < 40) || (attrH > 0 && attrH < 40)) {
      return false
    }
    return true
  }

  if (img.naturalWidth <= 0 || img.naturalHeight <= 0) {
    return false
  }

  if (
    img.naturalWidth < 40 ||
    img.naturalHeight < 40 ||
    (img.naturalWidth < 64 && img.naturalHeight < 64)
  ) {
    return false
  }

  const rect = img.getBoundingClientRect()
  if (rect.width < 40 || rect.height < 40 || (rect.width < 64 && rect.height < 64)) {
    return false
  }

  return true
}

/**
 * 提取图片元数据与关联图注
 */
function extractImageMeta(img: HTMLImageElement): LightboxImageItem {
  const src = img.currentSrc || img.src
  const alt = (img.getAttribute('alt') || '').trim()
  const figure = img.closest('figure')
  const figcaption = figure?.querySelector('figcaption')?.textContent?.trim() || ''
  const rect = img.getBoundingClientRect()
  const fallbackW = rect.width >= 40 ? Math.round(rect.width) : 0
  const fallbackH = rect.height >= 40 ? Math.round(rect.height) : 0

  return {
    src,
    alt,
    caption: figcaption || alt,
    naturalWidth: img.naturalWidth || fallbackW,
    naturalHeight: img.naturalHeight || fallbackH,
  }
}

/**
 * 为当前页面合格正文图片打上缩放光标标记
 */
function refreshZoomableMarkers() {
  if (typeof document === 'undefined') return
  const enabled = activeEnabledRef ? activeEnabledRef.value : true
  const docImages = document.querySelectorAll<HTMLImageElement>('.vp-doc img')
  docImages.forEach((img) => {
    const eligible = enabled && isEligibleLightboxImage(img)
    img.classList.toggle('vp-zoomable', eligible)
  })
}

/**
 * 更新悬浮图片的高清提示微标坐标
 */
function updateHoveredRect() {
  const current = hoveredTarget.value
  if (!current || !document.contains(current.element) || isOpen.value) {
    hoveredTarget.value = null
    return
  }
  if (!isEligibleLightboxImage(current.element)) {
    hoveredTarget.value = null
    return
  }
  const rect = current.element.getBoundingClientRect()
  hoveredTarget.value = {
    element: current.element,
    rect: {
      top: rect.top,
      right: rect.right,
      width: rect.width,
      height: rect.height,
    },
    naturalWidth: current.element.naturalWidth || Math.round(rect.width),
    naturalHeight: current.element.naturalHeight || Math.round(rect.height),
  }
}

/**
 * 节流同步悬浮坐标（响应页面滚动与窗口缩放）
 */
function scheduleHoverSync() {
  if (!hoveredTarget.value || rafId !== null) return
  rafId = window.requestAnimationFrame(() => {
    rafId = null
    updateHoveredRect()
  })
}

/**
 * 打开灯箱并聚焦目标图片，同时收集同页画廊队列
 */
function openLightboxForImage(targetImg: HTMLImageElement) {
  if (typeof document === 'undefined') return
  const allDocImages = Array.from(document.querySelectorAll<HTMLImageElement>('.vp-doc img'))
  const eligibleElements = allDocImages.filter(isEligibleLightboxImage)

  if (eligibleElements.length === 0) {
    images.value = [extractImageMeta(targetImg)]
    currentIndex.value = 0
  } else {
    const idx = eligibleElements.indexOf(targetImg)
    images.value = eligibleElements.map(extractImageMeta)
    currentIndex.value = idx >= 0 ? idx : 0
  }

  hoveredTarget.value = null
  isOpen.value = true
}

function handleDocumentClick(event: MouseEvent) {
  if (activeEnabledRef && !activeEnabledRef.value) return
  const target = event.target as HTMLElement | null
  if (!target || target.tagName !== 'IMG') return

  const img = target as HTMLImageElement
  if (!isEligibleLightboxImage(img)) return

  event.preventDefault()
  openLightboxForImage(img)
}

function handleDocumentPointerOver(event: PointerEvent) {
  if (activeEnabledRef && !activeEnabledRef.value) return
  if (isOpen.value || event.pointerType === 'touch') return

  const target = event.target as HTMLElement | null
  if (!target || target.tagName !== 'IMG') return

  const img = target as HTMLImageElement
  if (!isEligibleLightboxImage(img)) {
    hoveredTarget.value = null
    return
  }

  const rect = img.getBoundingClientRect()
  hoveredTarget.value = {
    element: img,
    rect: {
      top: rect.top,
      right: rect.right,
      width: rect.width,
      height: rect.height,
    },
    naturalWidth: img.naturalWidth || Math.round(rect.width),
    naturalHeight: img.naturalHeight || Math.round(rect.height),
  }
}

function handleDocumentPointerOut(event: PointerEvent) {
  const current = hoveredTarget.value
  if (!current) return
  const target = event.target as HTMLElement | null
  if (target === current.element) {
    hoveredTarget.value = null
  }
}

function handleImageLoad(event: Event) {
  const target = event.target as HTMLElement | null
  if (!target || target.tagName !== 'IMG') return
  const img = target as HTMLImageElement
  if (!img.closest('.vp-doc')) return
  const enabled = activeEnabledRef ? activeEnabledRef.value : true
  img.classList.toggle('vp-zoomable', enabled && isEligibleLightboxImage(img))
  if (hoveredTarget.value?.element === img) {
    updateHoveredRect()
  }
}

/**
 * 绑定全局图片灯箱交互监听器与路由/主题同步
 * @param enabled 控制灯箱是否启用（兼容全局与 Frontmatter 开关）
 */
export function useImageLightbox(enabled?: Ref<boolean>) {
  const route = useRoute()
  const { isDark } = useData()

  if (enabled) {
    activeEnabledRef = enabled
  }

  const syncMarkers = () => {
    if (typeof window === 'undefined') return
    hoveredTarget.value = null
    nextTick(() => {
      refreshZoomableMarkers()
    })
  }

  onMounted(() => {
    if (typeof window === 'undefined') return
    if (!isGlobalBound) {
      isGlobalBound = true
      document.addEventListener('click', handleDocumentClick)
      document.addEventListener('pointerover', handleDocumentPointerOver)
      document.addEventListener('pointerout', handleDocumentPointerOut)
      document.addEventListener('load', handleImageLoad, true)
      window.addEventListener('scroll', scheduleHoverSync, { passive: true })
      window.addEventListener('resize', scheduleHoverSync, { passive: true })
    }
    syncMarkers()
  })

  watch(
    () => [route.path, enabled?.value, isDark.value],
    ([, isEnabled]) => {
      if (isEnabled === false && isOpen.value) {
        isOpen.value = false
      }
      syncMarkers()
    }
  )

  onUnmounted(() => {
    if (rafId !== null && typeof window !== 'undefined') {
      window.cancelAnimationFrame(rafId)
      rafId = null
    }
  })

  const closeLightbox = () => {
    isOpen.value = false
  }

  const prevImage = () => {
    if (images.value.length <= 1) return
    currentIndex.value = (currentIndex.value - 1 + images.value.length) % images.value.length
  }

  const nextImage = () => {
    if (images.value.length <= 1) return
    currentIndex.value = (currentIndex.value + 1) % images.value.length
  }

  const updateCurrentNaturalSize = (width: number, height: number) => {
    const item = images.value[currentIndex.value]
    if (!item || width <= 0 || height <= 0) return
    if (item.naturalWidth !== width || item.naturalHeight !== height) {
      item.naturalWidth = width
      item.naturalHeight = height
    }
  }

  return {
    isOpen,
    images,
    currentIndex,
    hoveredTarget,
    closeLightbox,
    prevImage,
    nextImage,
    updateCurrentNaturalSize,
  }
}
