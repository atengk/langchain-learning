<!--
 * 超长代码块全屏查看弹窗组件
 * 基于原生 <dialog> showModal() 实现顶层渲染、焦点归还与 Esc 关闭，零额外 body 滚动锁
 * 与 VpTableDialog.vue 保持一致的交互范式；内容区采用轻量 cloneNode 保留语法高亮、行号与差异样式
 * @author Ateng
 * @date 2026-12-21
-->

<script setup lang="ts">
import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import { useRoute } from 'vitepress'

const route = useRoute()

const dialogRef = ref<HTMLDialogElement | null>(null)
const bodyRef = ref<HTMLDivElement | null>(null)
const dialogTitle = ref('')
const dialogSourcePath = ref('')
const dialogSourceUrl = ref('')
const dialogLang = ref('')
const dialogLines = ref('')
const dialogLineDigits = ref('2')
const isWrapped = ref(false)
const isCopied = ref(false)
const isPathCopied = ref(false)

let pressedOutside = false
let copyTimer: ReturnType<typeof setTimeout> | null = null
let pathCopyTimer: ReturnType<typeof setTimeout> | null = null
let activeBlockClass = ''

/**
 * 将标题拆分为「可左侧省略的目录前缀」与「永不截断的文件名」
 */
const dialogTitleParts = computed(() => {
  const raw = dialogTitle.value.trim()
  if (!raw || !raw.includes('/') || /^https?:\/\//i.test(raw) || raw.endsWith('/')) {
    return { dir: '', file: raw }
  }
  const idx = raw.lastIndexOf('/')
  return { dir: raw.slice(0, idx), file: raw.slice(idx + 1) }
})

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
 * 同步弹窗内代码块的软换行状态
 */
function syncDialogWrap() {
  const block = bodyRef.value?.querySelector<HTMLElement>('div[class*="language-"]')
  if (!block) return
  block.classList.toggle('vp-code-wrap', isWrapped.value)
}

/**
 * 切换弹窗内软换行（仅影响当前弹窗浏览，不反向修改原文档卡片）
 */
function toggleWrap() {
  isWrapped.value = !isWrapped.value
  syncDialogWrap()
}

/**
 * 复制弹窗内代码文本（与 VitePress 原生 copyCode 保持一致：剔除 .diff.remove 与 .vp-copy-ignore，并剥离 Shell 提示符）
 */
async function handleCopy() {
  const pre = bodyRef.value?.querySelector<HTMLElement>('pre')
  if (!pre) return

  const clone = pre.cloneNode(true) as HTMLElement
  clone.querySelectorAll('.vp-copy-ignore, .diff.remove').forEach((node) => node.remove())
  let text = clone.textContent || ''
  if (/language-(shellscript|shell|bash|sh|zsh)/.test(activeBlockClass)) {
    text = text.replace(/^ *(\$|>) /gm, '').trim()
  }

  const ok = await copyText(text)
  if (!ok) return

  isCopied.value = true
  if (copyTimer) clearTimeout(copyTimer)
  copyTimer = setTimeout(() => {
    isCopied.value = false
  }, 2000)
}

/**
 * 复制仓内相对路径，方便本地 IDE 快速跳转
 */
async function handleCopyPath() {
  if (!dialogSourcePath.value) return
  const ok = await copyText(dialogSourcePath.value)
  if (!ok) return
  isPathCopied.value = true
  if (pathCopyTimer) clearTimeout(pathCopyTimer)
  pathCopyTimer = setTimeout(() => {
    isPathCopied.value = false
  }, 1800)
}

/**
 * 打开指定代码卡片的原生全屏 <dialog>
 */
function openFullscreenCode(card: HTMLElement) {
  if (typeof window === 'undefined') return
  const dialog = dialogRef.value
  const body = bodyRef.value
  const sourceBlock = card.querySelector<HTMLElement>(':scope > div[class*="language-"]')
  if (!dialog || !body || !sourceBlock) return

  dialogTitle.value = card.dataset.title || ''
  dialogSourcePath.value = card.dataset.sourcePath || ''
  dialogSourceUrl.value = card.dataset.sourceUrl || ''
  dialogLang.value = card.dataset.langLabel || (card.dataset.lang || 'CODE').toUpperCase()
  const lines = card.dataset.lines || ''
  const lineRange = card.dataset.lineRange || ''
  dialogLines.value = lineRange ? `${lineRange} · ${lines} 行` : (lines ? `${lines} 行` : '')
  dialogLineDigits.value = card.dataset.lineDigits || '2'
  isWrapped.value = sourceBlock.classList.contains('vp-code-wrap')
  isCopied.value = false
  isPathCopied.value = false
  activeBlockClass = sourceBlock.className

  const cloned = sourceBlock.cloneNode(true) as HTMLElement
  // 移除克隆节点内的 id，避免与底层文档锚点发生冲突
  cloned.removeAttribute('id')
  cloned.querySelectorAll('[id]').forEach((el) => el.removeAttribute('id'))
  // 移除隐藏的原生复制与语言角标节点，由弹窗顶栏统一承接
  cloned.querySelector(':scope > button.copy')?.remove()
  cloned.querySelector(':scope > span.lang')?.remove()
  // 移除无法在非 Vue 挂载克隆节点上交互的 Twoslash 浮层模板与 popper 空壳
  cloned.querySelectorAll('template, .v-popper__popper').forEach((el) => el.remove())
  cloned.removeAttribute('tabindex')

  // 优先从卡片 dataset 同步真实起始行号变量至弹窗内克隆节点
  const datasetStart = Number(card.dataset.lineStart || 0)
  const firstNumText = cloned.querySelector('.line-numbers-wrapper .line-number')?.textContent
  const wrapperStart = firstNumText && !Number.isNaN(Number(firstNumText)) ? Number(firstNumText) : 1
  const startNum = datasetStart > 0 ? datasetStart : wrapperStart
  const codeEl = cloned.querySelector<HTMLElement>('pre > code')
  if (codeEl && startNum !== 1) {
    codeEl.style.setProperty('--vp-code-line-start', String(startNum - 1))
  }

  body.dataset.lineDigits = dialogLineDigits.value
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
  const trigger = target?.closest<HTMLButtonElement>('[data-vp-code-fullscreen]')
  if (!trigger) return
  const card = trigger.closest<HTMLElement>('.vp-code-card')
  if (!card) return
  event.preventDefault()
  openFullscreenCode(card)
}

function handleDialogClose() {
  const dialog = dialogRef.value
  if (dialog) dialog.returnValue = ''
  if (copyTimer) {
    clearTimeout(copyTimer)
    copyTimer = null
  }
  if (pathCopyTimer) {
    clearTimeout(pathCopyTimer)
    pathCopyTimer = null
  }
  isCopied.value = false
  isPathCopied.value = false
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
  }
)

onMounted(() => {
  if (typeof window === 'undefined') return
  document.addEventListener('click', handleDocumentClick)
})

onUnmounted(() => {
  if (typeof window === 'undefined') return
  document.removeEventListener('click', handleDocumentClick)
  if (copyTimer) {
    clearTimeout(copyTimer)
    copyTimer = null
  }
  if (pathCopyTimer) {
    clearTimeout(pathCopyTimer)
    pathCopyTimer = null
  }
})
</script>

<template>
  <dialog
    ref="dialogRef"
    class="vp-code-dialog"
    closedby="any"
    aria-labelledby="vp-code-dialog-title"
    @close="handleDialogClose"
    @pointerdown="handleDialogPointerDown"
    @pointerup="handleDialogPointerUp"
  >
    <div class="vp-code-dialog-header">
      <div class="vp-code-dialog-heading">
        <button
          v-if="dialogTitle && dialogSourcePath"
          id="vp-code-dialog-title"
          type="button"
          class="vp-code-dialog-title vp-code-title-btn"
          :class="{ 'is-copied': isPathCopied }"
          :title="isPathCopied ? `已复制路径：${dialogSourcePath}` : `点击复制路径：${dialogSourcePath}`"
          :aria-label="isPathCopied ? `已复制路径：${dialogSourcePath}` : `点击复制路径：${dialogSourcePath}`"
          @click="handleCopyPath"
        >
          <span v-if="dialogTitleParts.dir" class="vp-code-title-dir"><bdi>{{ dialogTitleParts.dir }}</bdi></span>
          <span v-if="dialogTitleParts.dir" class="vp-code-title-sep">/</span>
          <span class="vp-code-title-file">{{ dialogTitleParts.file }}</span>
        </button>
        <span
          v-else-if="dialogTitle"
          id="vp-code-dialog-title"
          class="vp-code-dialog-title"
          :title="dialogTitle"
        >
          <span v-if="dialogTitleParts.dir" class="vp-code-title-dir"><bdi>{{ dialogTitleParts.dir }}</bdi></span>
          <span v-if="dialogTitleParts.dir" class="vp-code-title-sep">/</span>
          <span class="vp-code-title-file">{{ dialogTitleParts.file }}</span>
        </span>
        <span
          :id="dialogTitle ? undefined : 'vp-code-dialog-title'"
          class="vp-code-dialog-lang"
        >{{ dialogLang || 'CODE' }}</span>
        <span v-if="dialogLines" class="vp-code-dialog-badge">{{ dialogLines }}</span>
      </div>

      <div class="vp-code-dialog-actions">
        <a
          v-if="dialogSourceUrl"
          class="vp-code-dialog-btn"
          :href="dialogSourceUrl"
          target="_blank"
          rel="noopener noreferrer"
          aria-label="在 GitHub 查看完整源码"
          :title="`在 GitHub 查看完整源码（${dialogSourcePath}）`"
        >
          <svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M15 3h6v6" />
            <path d="M10 14 21 3" />
            <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" />
          </svg>
          <span class="vp-code-dialog-btn-label">源码</span>
        </a>

        <button
          type="button"
          class="vp-code-dialog-btn"
          :class="{ 'is-active': isWrapped }"
          :aria-pressed="String(isWrapped)"
          :title="isWrapped ? '切换为横向滚动（保留行号）' : '切换为自动换行'"
          :aria-label="isWrapped ? '切换为横向滚动（保留行号）' : '切换为自动换行'"
          @click="toggleWrap"
        >
          <svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M3 6h18" />
            <path d="M3 12h15a3 3 0 1 1 0 6h-4" />
            <polyline points="16 16 14 18 16 20" />
            <path d="M3 18h7" />
          </svg>
          <span class="vp-code-dialog-btn-label">{{ isWrapped ? '横向滚动' : '自动换行' }}</span>
        </button>

        <button
          type="button"
          class="vp-code-dialog-btn"
          :class="{ 'is-copied': isCopied }"
          :aria-label="isCopied ? '已复制代码' : '复制代码'"
          :title="isCopied ? '已复制代码' : '复制代码'"
          @click="handleCopy"
        >
          <svg v-if="isCopied" xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M20 6 9 17l-5-5" />
          </svg>
          <svg v-else xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <rect width="14" height="14" x="8" y="8" rx="2" ry="2" />
            <path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2" />
          </svg>
          <span class="vp-code-dialog-btn-label">{{ isCopied ? '已复制' : '复制' }}</span>
        </button>

        <button
          type="button"
          class="vp-code-dialog-close"
          autofocus
          aria-label="关闭全屏代码"
          @click="closeDialog"
        >
          <svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M18 6 6 18" />
            <path d="m6 6 12 12" />
          </svg>
          <span>关闭</span>
          <kbd>Esc</kbd>
        </button>
      </div>
    </div>

    <div ref="bodyRef" class="vp-code-dialog-body vp-doc"></div>
  </dialog>
</template>
