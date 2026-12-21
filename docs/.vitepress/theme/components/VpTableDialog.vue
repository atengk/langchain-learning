<!--
 * 宽表格全屏查看弹窗与横向滑动状态同步组件
 * 基于原生 <dialog> showModal() 实现顶层渲染、焦点归还与 Esc 关闭，零额外 body 滚动锁
 * @author Ateng
 * @date 2026-12-21
-->

<script setup lang="ts">
import { ref, watch, nextTick, onMounted, onUnmounted } from 'vue'
import { useRoute } from 'vitepress'

const route = useRoute()

const dialogRef = ref<HTMLDialogElement | null>(null)
const bodyRef = ref<HTMLDivElement | null>(null)
const dialogTitle = ref('数据表格')
const dialogMeta = ref('')

let resizeObserver: ResizeObserver | null = null
let docObserver: MutationObserver | null = null
let scrollCleanupFns: Array<() => void> = []
let pressedOutside = false

/**
 * 同步单个表格卡片的左右可滑动阴影状态
 */
function updateScrollIndicators(card: HTMLElement, scroller: HTMLElement) {
  const maxScroll = scroller.scrollWidth - scroller.clientWidth
  const hasOverflow = maxScroll > 2
  card.classList.toggle('has-scroll-left', hasOverflow && scroller.scrollLeft > 2)
  card.classList.toggle('has-scroll-right', hasOverflow && scroller.scrollLeft < maxScroll - 2)
}

/**
 * 清理旧页面的滚容器监听
 */
function clearScrollListeners() {
  for (const fn of scrollCleanupFns) fn()
  scrollCleanupFns = []
  resizeObserver?.disconnect()
}

/**
 * 扫描并绑定当前页面内所有 .vp-table-card 滚容器的阴影提示监听
 */
function bindTableCards() {
  if (typeof window === 'undefined') return
  clearScrollListeners()

  const cards = document.querySelectorAll<HTMLElement>('.vp-doc .vp-table-card')
  if (!cards.length) return

  if (typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const scroller = entry.target as HTMLElement
        const card = scroller.closest<HTMLElement>('.vp-table-card')
        if (card) updateScrollIndicators(card, scroller)
      }
    })
  }

  cards.forEach((card) => {
    const scroller = card.querySelector<HTMLElement>('.vp-table-scroll')
    if (!scroller) return
    const onScroll = () => updateScrollIndicators(card, scroller)
    scroller.addEventListener('scroll', onScroll, { passive: true })
    scrollCleanupFns.push(() => scroller.removeEventListener('scroll', onScroll))
    resizeObserver?.observe(scroller)
    updateScrollIndicators(card, scroller)
  })
}

/**
 * 判断指针事件是否落在 dialog 矩形外部（供不支持 closedby 的浏览器降级使用）
 */
function isPointerOutsideDialog(event: PointerEvent, dialog: HTMLDialogElement): boolean {
  const rect = dialog.getBoundingClientRect()
  return (
    event.clientX < rect.left ||
    event.clientX > rect.right ||
    event.clientY < rect.top ||
    event.clientY > rect.bottom
  )
}

/**
 * 打开指定宽表的原生全屏 <dialog>
 */
function openFullscreenTable(card: HTMLElement) {
  if (typeof window === 'undefined') return
  const dialog = dialogRef.value
  const body = bodyRef.value
  const sourceTable = card.querySelector<HTMLTableElement>('.vp-table-scroll > table')
  if (!dialog || !body || !sourceTable) return

  const rawLabel = card.dataset.tableLabel || '数据表格'
  const cols = card.dataset.cols || ''
  const rows = sourceTable.querySelectorAll('tbody tr').length

  // 清除括号里的重复列数后缀，由右上徽标独立显示
  dialogTitle.value = rawLabel.replace(/（\d+\s*列表格）$/, '').trim() || '数据表格'
  dialogMeta.value = cols ? `${cols} 列 · ${rows} 行` : `${rows} 行`

  const cloned = sourceTable.cloneNode(true) as HTMLTableElement
  if (cols) cloned.dataset.cols = cols
  // 移除克隆节点内的 id，避免与底层文档锚点发生 ID 冲突
  cloned.removeAttribute('id')
  cloned.querySelectorAll('[id]').forEach((el) => el.removeAttribute('id'))

  body.replaceChildren(cloned)
  body.scrollTop = 0
  body.scrollLeft = 0

  if (!dialog.open) {
    dialog.showModal()
  }
}

function closeDialog() {
  const dialog = dialogRef.value
  if (dialog && dialog.open) {
    dialog.close()
  }
}

function handleDocumentClick(event: MouseEvent) {
  const target = event.target as HTMLElement | null
  const trigger = target?.closest<HTMLButtonElement>('[data-vp-table-fullscreen]')
  if (!trigger) return
  const card = trigger.closest<HTMLElement>('.vp-table-card')
  if (!card) return
  event.preventDefault()
  openFullscreenTable(card)
}

/**
 * 弹窗内点击站内链接时自动关闭弹窗，防止路由切换后旧弹窗滞留
 */
function handleDialogBodyClick(event: MouseEvent) {
  const target = event.target as HTMLElement | null
  const link = target?.closest<HTMLAnchorElement>('a[href]')
  if (!link) return
  if (link.target === '_blank' || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
  closeDialog()
}

function handleDialogClose() {
  const dialog = dialogRef.value
  if (dialog) dialog.returnValue = ''
  bodyRef.value?.replaceChildren()
}

function handleDialogPointerDown(event: PointerEvent) {
  const dialog = dialogRef.value
  if (!dialog || 'closedBy' in HTMLDialogElement.prototype) return
  pressedOutside = isPointerOutsideDialog(event, dialog)
}

function handleDialogPointerUp(event: PointerEvent) {
  const dialog = dialogRef.value
  if (!dialog || 'closedBy' in HTMLDialogElement.prototype) return
  if (pressedOutside && isPointerOutsideDialog(event, dialog)) {
    dialog.close()
  }
  pressedOutside = false
}

watch(
  () => route.path,
  () => {
    closeDialog()
    nextTick(() => bindTableCards())
  }
)

onMounted(() => {
  if (typeof window === 'undefined') return
  document.addEventListener('click', handleDocumentClick)
  nextTick(() => {
    bindTableCards()
    const docEl = document.querySelector('.vp-doc')
    if (docEl && typeof MutationObserver !== 'undefined') {
      docObserver = new MutationObserver((mutations) => {
        const hasTableChange = mutations.some(
          (m) =>
            m.type === 'childList' &&
            Array.from(m.addedNodes).some(
              (n) =>
                n instanceof HTMLElement &&
                (n.classList.contains('vp-table-card') || Boolean(n.querySelector('.vp-table-card')))
            )
        )
        if (hasTableChange) bindTableCards()
      })
      docObserver.observe(docEl, { childList: true, subtree: true })
    }
  })
})

onUnmounted(() => {
  if (typeof window === 'undefined') return
  document.removeEventListener('click', handleDocumentClick)
  clearScrollListeners()
  docObserver?.disconnect()
})
</script>

<template>
  <dialog
    ref="dialogRef"
    class="vp-table-dialog"
    closedby="any"
    aria-labelledby="vp-table-dialog-title"
    @close="handleDialogClose"
    @pointerdown="handleDialogPointerDown"
    @pointerup="handleDialogPointerUp"
  >
    <div class="vp-table-dialog-header">
      <div class="vp-table-dialog-heading">
        <h1 id="vp-table-dialog-title" class="vp-table-dialog-title">{{ dialogTitle }}</h1>
        <span v-if="dialogMeta" class="vp-table-dialog-badge">{{ dialogMeta }}</span>
      </div>
      <button
        type="button"
        class="vp-table-dialog-close"
        autofocus
        aria-label="关闭全屏表格"
        @click="closeDialog"
      >
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="14"
          height="14"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <path d="M18 6 6 18" />
          <path d="m6 6 12 12" />
        </svg>
        <span>关闭</span>
        <kbd>Esc</kbd>
      </button>
    </div>
    <div ref="bodyRef" class="vp-table-dialog-body" @click="handleDialogBodyClick"></div>
  </dialog>
</template>
