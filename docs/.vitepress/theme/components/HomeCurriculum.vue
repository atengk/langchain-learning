<!--
 * 首页六篇递进课程体系直达卡片矩阵
 * 在首页工程支柱下方展示第 1 篇至 OpsPilot 综合实战的模块化入口
 * @author Ateng
 * @since 2026-12-23
-->

<script setup lang="ts">
import { normalizeThemeLink } from '../utils/link'

interface CurriculumModule {
  part: string
  range: string
  title: string
  summary: string
  link: string
  featured?: boolean
}

const modules: CurriculumModule[] = [
  {
    part: '第 1 篇',
    range: 'Lab 01–03',
    title: 'LangChain v1 原语与单 Agent',
    summary: '统一模型工厂、结构化输出契约、洋葱中间件护栏与百工具动态路由。',
    link: '/guide/01-foundations/',
  },
  {
    part: '第 2 篇',
    range: 'Lab 04–07',
    title: 'LangGraph 状态机内核',
    summary: 'StateGraph 编排、四通道原生流式、检查点时间旅行与跨线程长期记忆存储。',
    link: '/guide/02-langgraph/',
  },
  {
    part: '第 3 篇',
    range: 'Lab 08–10',
    title: 'Agentic RAG 与 MCP 生态',
    summary: 'Milvus 向量知识库混合精排、自反思检索拒答与内置双传输 FastMCP 桥接。',
    link: '/guide/03-rag-and-mcp/',
  },
  {
    part: '第 4 篇',
    range: 'Lab 11–13',
    title: '人工介入、多智能体与 Deep Agents',
    summary: '强校验审批中断恢复、四大协作拓扑、隔离子图与深度智能体沙箱规划。',
    link: '/guide/04-multi-agent/',
  },
  {
    part: '第 5 篇',
    range: 'Lab 14–16',
    title: '可观测性、评测与服务化',
    summary: 'Phoenix / Langfuse 跨中断追踪串联、四维评测裁判与 FastAPI 原生 SSE 网关。',
    link: '/guide/05-production/',
  },
  {
    part: '第 6 篇',
    range: 'Capstone',
    title: '综合实战 · OpsPilot',
    summary: '100% 仓库自包含的企业级研发故障应急与变更审批多智能体平台全栈交付。',
    link: '/guide/06-capstone/',
    featured: true,
  },
]
</script>

<template>
  <section class="home-curriculum" aria-labelledby="curriculum-heading">
    <div class="curriculum-inner">
      <div class="curriculum-header">
        <div class="curriculum-heading-group">
          <span class="curriculum-eyebrow">CURRICULUM MATRIX</span>
          <h2 id="curriculum-heading" class="curriculum-title">六篇递进实战体系</h2>
        </div>
        <a :href="normalizeThemeLink('/guide/getting-started')" class="curriculum-roadmap-link">
          查看全景思维导图与环境自检
          <span class="i-lucide-arrow-right" aria-hidden="true" />
        </a>
      </div>

      <div class="curriculum-grid">
        <a
          v-for="item in modules"
          :key="item.link"
          :href="normalizeThemeLink(item.link)"
          class="curriculum-card"
          :class="{ 'is-featured': item.featured }"
        >
          <div class="card-top">
            <span class="card-part">{{ item.part }}</span>
            <span class="card-range">{{ item.range }}</span>
          </div>
          <h3 class="card-title">
            <span>{{ item.title }}</span>
            <span class="i-lucide-arrow-up-right card-arrow" aria-hidden="true" />
          </h3>
          <p class="card-summary">{{ item.summary }}</p>
        </a>
      </div>
    </div>
  </section>
</template>

<style scoped>
.home-curriculum {
  padding: 16px 24px 72px;
}

@media (min-width: 640px) {
  .home-curriculum {
    padding: 20px 48px 80px;
  }
}

@media (min-width: 960px) {
  .home-curriculum {
    padding: 24px 64px 88px;
  }
}

.curriculum-inner {
  max-width: 1152px;
  margin: 0 auto;
  padding-top: 40px;
  border-top: 1px solid var(--vp-c-divider);
}

.curriculum-header {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  justify-content: space-between;
  gap: 12px 24px;
  margin-bottom: 24px;
}

.curriculum-eyebrow {
  display: block;
  font-family: var(--vp-font-family-mono);
  font-size: 11.5px;
  font-weight: 700;
  letter-spacing: 0.08em;
  color: var(--vp-c-brand-1);
  margin-bottom: 4px;
}

.curriculum-title {
  margin: 0;
  border: none;
  padding: 0;
  font-size: 22px;
  font-weight: 700;
  line-height: 1.35;
  color: var(--vp-c-text-1);
}

.curriculum-roadmap-link {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--vp-c-brand-1);
  text-decoration: none;
  transition: opacity 0.2s ease;
}

.curriculum-roadmap-link:hover {
  opacity: 0.82;
}

.curriculum-grid {
  display: grid;
  grid-template-columns: repeat(1, minmax(0, 1fr));
  gap: 16px;
}

@media (min-width: 640px) {
  .curriculum-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (min-width: 960px) {
  .curriculum-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

.curriculum-card {
  display: flex;
  flex-direction: column;
  padding: 20px;
  border-radius: 12px;
  border: 1px solid var(--vp-c-divider);
  background-color: var(--vp-c-bg-soft);
  text-decoration: none;
  color: inherit;
  transition: border-color 0.22s ease, transform 0.22s ease, box-shadow 0.22s ease;
}

.curriculum-card.is-featured {
  border-color: color-mix(in oklab, var(--vp-c-brand-1) 42%, var(--vp-c-divider));
}

.curriculum-card:hover {
  border-color: var(--vp-c-brand-1);
  transform: translateY(-2px);
  box-shadow: 0 12px 24px -14px var(--vp-c-brand-soft);
}

.curriculum-card:focus-visible {
  outline: 2px solid var(--vp-c-brand-1);
  outline-offset: 2px;
}

.card-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
}

.card-part {
  font-size: 12px;
  font-weight: 700;
  color: var(--vp-c-brand-1);
}

.card-range {
  font-family: var(--vp-font-family-mono);
  font-size: 11.5px;
  padding: 2px 8px;
  border-radius: 6px;
  color: var(--vp-c-text-2);
  background-color: var(--vp-c-bg);
  border: 1px solid var(--vp-c-divider);
}

.card-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin: 0 0 8px;
  font-size: 15.5px;
  font-weight: 600;
  line-height: 1.4;
  color: var(--vp-c-text-1);
}

.card-arrow {
  font-size: 15px;
  color: var(--vp-c-text-3);
  flex-shrink: 0;
  transition: color 0.2s ease, transform 0.2s ease;
}

.curriculum-card:hover .card-arrow {
  color: var(--vp-c-brand-1);
  transform: translate(1.5px, -1.5px);
}

.card-summary {
  margin: 0;
  font-size: 13.5px;
  line-height: 1.65;
  color: var(--vp-c-text-2);
}
</style>
