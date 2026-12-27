<!--
  原文证据定位抽屉组件
  职责：展示问答引用切片的所属文档、页码、表格行号及小计行警示，支持「结构化上下文定位」（父表格高亮目标行 / 父段落高亮匹配片段）与「原 PDF 页对照」双视图。
  关联接口：`GET /api/chunks/{id}/context`、`GET /api/documents/{doc_code}/file?token=...`。
  上下游依赖：被 `views/ChatView.vue` 引用；依赖 `api/http.ts`、`stores/auth.ts` 与 `types/api.ts`。
-->
<template>
  <!-- 右侧滑出式原文定位抽屉 -->
  <el-drawer
    :model-value="visible"
    title="原文证据定位抽屉"
    size="min(100%, 720px)"
    direction="rtl"
    destroy-on-close
    @close="emit('update:visible', false)"
  >
    <div v-if="loading" class="drawer-loading">
      <el-skeleton :rows="8" animated />
    </div>

    <div v-else-if="errorMsg" class="drawer-error">
      <el-alert type="error" :title="errorMsg" :closable="false" show-icon />
    </div>

    <!-- 加载成功：元数据卡片 + 结构化/PDF 双标签页 -->
    <div v-else-if="ctx" class="drawer-body">
      <!-- 切片所属文档、路径、页码及小计行风险警示 -->
      <div class="meta-card">
        <div class="meta-title">
          <el-tag size="small" type="primary">{{ ctx.chunk.doc_code }}</el-tag>
          <span>{{ ctx.chunk.doc_title }}</span>
        </div>
        <div class="meta-path">
          <span>目录路径：{{ ctx.block.path || '正文' }}</span>
          <span>｜ 页码：第 {{ ctx.chunk.page_no }} 页</span>
          <span v-if="ctx.chunk.row_no !== null">｜ 表格行号：第 {{ ctx.chunk.row_no }} 行</span>
        </div>
        <div v-if="ctx.chunk.is_subtotal" class="meta-subtotal-warn">
          <el-tag type="warning" size="small" effect="dark">小计行警示</el-tag>
          <span>该切片为选课池列出课程学分之和（小计行），并非毕业要求最低学分。</span>
        </div>
      </div>

      <!-- 结构化上下文定位 / 原 PDF 页对照切换 -->
      <el-tabs v-model="activeTab" class="drawer-tabs">
        <el-tab-pane label="结构化上下文定位" name="structured">
          <div class="chunk-highlight-box">
            <div class="section-label">命中的引用切片（chunk #{{ ctx.chunk.chunk_id }}）</div>
            <pre class="chunk-pre">{{ ctx.chunk.text }}</pre>
          </div>

          <div v-if="ctx.block.table" class="parent-table-box">
            <div class="section-label">
              所属父表格邻近上下文（共 {{ ctx.block.table.total_rows }} 行，高亮为当前引用行）
            </div>
            <div class="table-scroll">
              <table class="ctx-table">
                <thead>
                  <tr>
                    <th style="width: 56px">行号</th>
                    <th v-for="col in ctx.block.table.header" :key="col.col">
                      {{ col.name }}
                    </th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="row in ctx.block.table.rows"
                    :key="row.row_no"
                    :class="{
                      'is-target-row': row.row_no === ctx.block.table.target_row_no,
                      'is-subtotal-row': row.is_subtotal,
                    }"
                  >
                    <td class="row-no-cell">
                      <span>{{ row.row_no }}</span>
                      <el-tag
                        v-if="row.is_subtotal"
                        size="small"
                        type="warning"
                        style="margin-left: 4px"
                      >
                        小计
                      </el-tag>
                    </td>
                    <td v-for="col in ctx.block.table.header" :key="col.col">
                      {{ row.cells[col.name] ?? '' }}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div v-if="ctx.block.table.footnotes.length" class="footnotes-box">
              <div class="section-label">表注</div>
              <p v-for="(fn, idx) in ctx.block.table.footnotes" :key="idx" class="fn-line">
                {{ fn }}
              </p>
            </div>
          </div>

          <div v-else class="parent-prose-box">
            <div class="section-label">所属父块完整文本（第 {{ ctx.block.page_start }}–{{ ctx.block.page_end }} 页）</div>
            <div class="prose-content" v-html="highlightedProseHtml" />
          </div>
        </el-tab-pane>

        <el-tab-pane v-if="ctx.has_pdf" label="原 PDF 页对照" name="pdf">
          <div class="pdf-toolbar">
            <span>已定位至 {{ ctx.chunk.doc_code }} 第 {{ ctx.chunk.page_no }} 页</span>
            <a :href="pdfUrl" target="_blank" rel="noopener" class="pdf-ext-link">
              在新窗口打开 PDF
            </a>
          </div>
          <iframe v-if="visible && activeTab === 'pdf'" :key="pdfUrl" :src="pdfUrl" class="pdf-frame" title="原培养方案 PDF 预览" />
        </el-tab-pane>
      </el-tabs>
    </div>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { apiFetch } from '@/api/http'
import { useAuthStore } from '@/stores/auth'
import type { ChunkContextResponse } from '@/types/api'

const authStore = useAuthStore()

const props = defineProps<{
  visible: boolean
  chunkId: number | null
}>()

const emit = defineEmits<{
  (e: 'update:visible', val: boolean): void
}>()

// 抽屉开关、错误信息、切片上下文数据与当前视图页签
const loading = ref(false)
const errorMsg = ref('')
const ctx = ref<ChunkContextResponse | null>(null)
const activeTab = ref<'structured' | 'pdf'>('structured')

// 抽屉打开或目标切片 ID 变化时拉取原文上下文并重置至结构化视图
watch(
  () => [props.visible, props.chunkId] as const,
  async ([vis, cid]) => {
    if (!vis || !cid) return
    activeTab.value = 'structured'
    loading.value = true
    errorMsg.value = ''
    ctx.value = null
    try {
      ctx.value = await apiFetch<ChunkContextResponse>(`/api/chunks/${cid}/context`)
    } catch (err: unknown) {
      errorMsg.value = err instanceof Error ? err.message : '加载原文证据失败'
    } finally {
      loading.value = false
    }
  },
  { immediate: true },
)

/** 构造带 JWT 参数与页码锚点的原 PDF 预览地址 */
const pdfUrl = computed(() => {
  if (!ctx.value) return ''
  const code = encodeURIComponent(ctx.value.chunk.doc_code)
  const tok = encodeURIComponent(authStore.accessToken)
  return `/api/documents/${code}/file?token=${tok}#page=${ctx.value.chunk.page_no || 1}`
})

/** HTML 转义，防止渲染父段落文本时触发 XSS */
function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

/** 按后端返回的字符区间高亮父块正文中的命中片段 */
const highlightedProseHtml = computed(() => {
  if (!ctx.value) return ''
  const plain = ctx.value.block.text_plain || ''
  const span = ctx.value.block.highlight_span
  if (!span || span.start < 0 || span.end <= span.start || span.end > plain.length) {
    return escapeHtml(plain).replace(/\n/g, '<br/>')
  }
  const before = escapeHtml(plain.slice(0, span.start)).replace(/\n/g, '<br/>')
  const mid = escapeHtml(plain.slice(span.start, span.end)).replace(/\n/g, '<br/>')
  const after = escapeHtml(plain.slice(span.end)).replace(/\n/g, '<br/>')
  return `${before}<mark class="hl-mark">${mid}</mark>${after}`
})
</script>

<style scoped>
/* 证据元数据卡片、父表格高亮行及 PDF 内嵌预览样式 */
.meta-card {
  background: var(--muted);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 12px 14px;
  margin-bottom: 12px;
}

.meta-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
  font-size: 14px;
  color: var(--foreground);
}

.meta-path {
  margin-top: 6px;
  font-size: 13px;
  color: var(--muted-foreground);
}

.meta-subtotal-warn {
  margin-top: 8px;
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--warning-text);
  background: var(--el-color-warning-light-9);
  padding: 6px 10px;
  border-radius: 6px;
}

.section-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--muted-foreground);
  margin-bottom: 6px;
}

.chunk-highlight-box {
  margin-bottom: 16px;
}

.chunk-pre {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: inherit;
  font-size: 13px;
  line-height: 1.6;
  background: var(--muted);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 10px 12px;
  color: var(--primary);
}

.table-scroll {
  max-height: 440px;
  overflow: auto;
  border: 1px solid var(--border);
  border-radius: 8px;
}

.ctx-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.ctx-table th {
  position: sticky;
  top: 0;
  background: var(--muted);
  text-align: left;
  padding: 8px;
  border-bottom: 1px solid var(--border);
  color: var(--foreground);
  white-space: nowrap;
}

.ctx-table td {
  padding: 7px 8px;
  border-bottom: 1px solid var(--muted);
  color: var(--foreground);
  vertical-align: top;
}

.ctx-table tr.is-subtotal-row td {
  background: var(--el-color-warning-light-9);
  color: var(--warning-text);
}

.ctx-table tr.is-target-row td {
  background: var(--muted);
  color: var(--primary);
  font-weight: 600;
}

.row-no-cell {
  white-space: nowrap;
  color: var(--muted-foreground);
}

.footnotes-box {
  margin-top: 10px;
  background: var(--muted);
  padding: 8px 10px;
  border-radius: 6px;
}

.fn-line {
  margin: 2px 0;
  font-size: 12px;
  color: var(--muted-foreground);
}

.prose-content {
  background: var(--background);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 12px;
  font-size: 13px;
  line-height: 1.7;
  max-height: 440px;
  overflow: auto;
}

.prose-content :deep(.hl-mark) {
  background: #fef08a;
  color: #854d0e;
  padding: 1px 2px;
  border-radius: 3px;
}

.pdf-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
  font-size: 13px;
  color: var(--muted-foreground);
}

.pdf-ext-link {
  color: var(--primary);
  text-decoration: none;
}

.pdf-frame {
  width: 100%;
  height: calc(100vh - 280px);
  min-height: 460px;
  border: 1px solid var(--border);
  border-radius: 8px;
}
</style>
