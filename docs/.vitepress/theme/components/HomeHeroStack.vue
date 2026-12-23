<!--
 * 首页 Hero 右侧官方三层运行时栈交互拓扑卡片
 * 展示品牌新徽标与 LangGraph -> LangChain v1 -> Deep Agents / OpsPilot 分层导览入口
 * @author Ateng
 * @since 2026-12-23
-->

<script setup lang="ts">
import { computed } from 'vue'
import { withBase } from 'vitepress'
import { normalizeThemeLink } from '../utils/link'

interface StackLayer {
  code: string
  title: string
  summary: string
  scope: string
  link: string
}

const logoSrc = computed(() => withBase('/logo.svg'))

const layers: StackLayer[] = [
  {
    code: 'L3',
    title: 'Deep Agents 0.7 & OpsPilot',
    summary: '长任务规划、沙箱文件系统与综合实战',
    scope: 'Lab 11–16',
    link: '/guide/06-capstone/',
  },
  {
    code: 'L2',
    title: 'LangChain 1.7 & Built-in MCP',
    summary: 'create_agent、洋葱中间件栈、Milvus 混合精排',
    scope: 'Lab 01–03, 08–10',
    link: '/guide/01-foundations/',
  },
  {
    code: 'L1',
    title: 'LangGraph 1.3 Runtime',
    summary: 'StateGraph、检查点时间旅行、跨线程长期记忆',
    scope: 'Lab 04–07',
    link: '/guide/02-langgraph/',
  },
]
</script>

<template>
  <div class="hero-stack-card" role="region" aria-label="官方三层运行时栈架构导航">
    <div class="stack-header">
      <div class="stack-brand">
        <img :src="logoSrc" alt="LangChain Learning 品牌徽标" class="stack-logo" width="26" height="26" />
        <span class="stack-title">官方三层运行时栈</span>
      </div>
      <span class="stack-meta">16 Labs + OpsPilot</span>
    </div>

    <div class="stack-layers">
      <a
        v-for="layer in layers"
        :key="layer.code"
        :href="normalizeThemeLink(layer.link)"
        class="stack-layer-item"
      >
        <div class="layer-main">
          <div class="layer-heading">
            <span class="layer-code">{{ layer.code }}</span>
            <span class="layer-name">{{ layer.title }}</span>
          </div>
          <p class="layer-summary">{{ layer.summary }}</p>
        </div>
        <div class="layer-aside">
          <span class="layer-scope">{{ layer.scope }}</span>
          <span class="i-lucide-arrow-up-right layer-arrow" aria-hidden="true" />
        </div>
      </a>
    </div>

    <div class="stack-footer">
      <span class="footer-item">Python 3.12 – 3.14 · uv workspace</span>
      <span class="footer-status">
        <span class="status-dot" aria-hidden="true" />
        100% 离线可测
      </span>
    </div>
  </div>
</template>

<style scoped>
.hero-stack-card {
  width: 100%;
  background-color: var(--vp-c-bg-soft);
  border: 1px solid var(--vp-c-divider);
  border-radius: 14px;
  padding: 18px;
  text-align: left;
  box-shadow: 0 12px 32px -18px rgba(15, 23, 42, 0.22);
}

.dark .hero-stack-card {
  box-shadow: 0 16px 36px -18px rgba(0, 0, 0, 0.55);
}

.stack-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 12px;
  margin-bottom: 12px;
  border-bottom: 1px solid var(--vp-c-divider);
}

.stack-brand {
  display: inline-flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
}

.stack-logo {
  width: 26px;
  height: 26px;
  border-radius: 6px;
  flex-shrink: 0;
}

.stack-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--vp-c-text-1);
}

.stack-meta {
  font-family: var(--vp-font-family-mono);
  font-size: 12px;
  color: var(--vp-c-text-2);
  white-space: nowrap;
}

.stack-layers {
  display: flex;
  flex-direction: column;
  gap: 9px;
}

.stack-layer-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 14px;
  border-radius: 10px;
  border: 1px solid var(--vp-c-divider);
  background-color: var(--vp-c-bg);
  text-decoration: none;
  color: inherit;
  transition: border-color 0.2s ease, transform 0.2s ease, box-shadow 0.2s ease;
}

.stack-layer-item:hover {
  border-color: var(--vp-c-brand-1);
  transform: translateY(-1px);
  box-shadow: 0 8px 18px -12px var(--vp-c-brand-soft);
}

.stack-layer-item:focus-visible {
  outline: 2px solid var(--vp-c-brand-1);
  outline-offset: 2px;
}

.layer-main {
  min-width: 0;
  flex: 1;
}

.layer-heading {
  display: flex;
  align-items: center;
  gap: 7px;
  flex-wrap: wrap;
}

.layer-code {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 1px 6px;
  border-radius: 5px;
  font-family: var(--vp-font-family-mono);
  font-size: 11px;
  font-weight: 700;
  color: var(--vp-c-brand-1);
  background-color: var(--vp-c-brand-soft);
}

.layer-name {
  font-family: var(--vp-font-family-mono);
  font-size: 12.5px;
  font-weight: 600;
  color: var(--vp-c-text-1);
}

.layer-summary {
  margin: 4px 0 0;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--vp-c-text-2);
}

.layer-aside {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.layer-scope {
  font-family: var(--vp-font-family-mono);
  font-size: 11.5px;
  color: var(--vp-c-text-3);
  white-space: nowrap;
}

.layer-arrow {
  font-size: 14px;
  color: var(--vp-c-text-3);
  transition: color 0.2s ease, transform 0.2s ease;
}

.stack-layer-item:hover .layer-arrow {
  color: var(--vp-c-brand-1);
  transform: translate(1.5px, -1.5px);
}

.stack-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 12px;
  padding-top: 11px;
  border-top: 1px solid var(--vp-c-divider);
  font-family: var(--vp-font-family-mono);
  font-size: 11.5px;
  color: var(--vp-c-text-2);
}

.footer-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--vp-c-brand-1);
  font-weight: 600;
  white-space: nowrap;
}

.status-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background-color: var(--vp-c-brand-1);
}

@media (max-width: 639px) {
  .hero-stack-card {
    padding: 14px;
  }

  .layer-scope {
    display: none;
  }

  .stack-footer {
    flex-wrap: wrap;
  }
}
</style>
