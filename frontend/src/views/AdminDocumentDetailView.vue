<template>
  <div class="page-container editor-page">
    <!-- Top Bar -->
    <el-card shadow="never" class="top-bar-card">
      <div class="doc-header">
        <div class="doc-meta-left">
          <el-button size="small" @click="router.push('/admin/documents')">← 返回文档列表</el-button>
          <template v-if="docDetail">
            <el-tag size="small" type="primary">{{ docDetail.doc_code }}</el-tag>
            <strong class="doc-title">{{ docDetail.title }}</strong>
            <el-tag
              size="small"
              :type="
                docDetail.parse_status === 'online'
                  ? 'success'
                  : docDetail.parse_status === 'needs_fix'
                    ? 'warning'
                    : 'info'
              "
            >
              {{ docDetail.parse_status }} (v{{ docDetail.parse_version }})
            </el-tag>
          </template>
        </div>

        <div class="block-filter-right">
          <el-radio-group v-model="blockFilter" size="small">
            <el-radio-button value="all">全部块 ({{ blocks.length }})</el-radio-button>
            <el-radio-button value="table">表格 ({{ tableCount }})</el-radio-button>
            <el-radio-button value="issues">含异常 ({{ issueBlockCount }})</el-radio-button>
          </el-radio-group>
          <el-select
            v-model="selectedBlockId"
            size="small"
            filterable
            style="width: 340px"
            placeholder="选择文档解析块"
          >
            <el-option
              v-for="b in filteredBlocks"
              :key="b.block_id"
              :label="`#${b.block_id} [${b.block_type}] P${b.page_start}-${b.page_end} ${b.heading || b.path}${b.issues > 0 ? ` (${b.issues} 异常)` : ''}`"
              :value="b.block_id"
            />
          </el-select>
        </div>
      </div>
    </el-card>

    <!-- Incremental Save Result Banner -->
    <el-alert
      v-if="lastSaveResult"
      type="success"
      show-icon
      style="margin-top: 10px"
      :title="`在线表格保存并增量更新索引成功：重切分 ${lastSaveResult.rechunked} 条切片 ｜ 新调用嵌入 ${lastSaveResult.reembedded} 条 ｜ 按指纹缓存跳过 ${lastSaveResult.skipped_cached} 条 ｜ 文档解析版本升级至 v${lastSaveResult.parse_version}`"
      @close="lastSaveResult = null"
    />

    <!-- Dual Pane Workspace -->
    <div v-if="activeBlock" class="dual-pane">
      <!-- Left Pane: Original PDF / Plain Text & Issues -->
      <el-card shadow="never" class="pane-card left-pane">
        <template #header>
          <div class="pane-head">
            <span>原文定位与异常核对</span>
            <div class="pane-controls">
              <el-radio-group v-model="leftViewMode" size="small">
                <el-radio-button v-if="docDetail?.has_pdf" value="pdf">原 PDF 页</el-radio-button>
                <el-radio-button value="text">解析纯文本</el-radio-button>
              </el-radio-group>
            </div>
          </div>
        </template>

        <!-- Unresolved Issues on this Block -->
        <div v-if="activeBlock.issues_list.length > 0" class="block-issues-box">
          <div class="issues-title">
            当前块存在 {{ activeBlock.issues_list.length }} 条未解决解析异常（保存时勾选即可标为已解决）：
          </div>
          <el-checkbox-group v-model="resolveIssueIds" class="issues-check-list">
            <el-checkbox
              v-for="iss in activeBlock.issues_list"
              :key="iss.issue_id"
              :value="iss.issue_id"
              class="issue-check-item"
            >
              <span class="issue-text">
                <el-tag size="small" type="danger">P{{ iss.page_no ?? '?' }} · {{ iss.issue_type }}</el-tag>
                {{ iss.detail }}
                <code v-if="iss.raw_snippet">（片段：{{ iss.raw_snippet.slice(0, 60) }}）</code>
              </span>
            </el-checkbox>
          </el-checkbox-group>
        </div>

        <div v-if="leftViewMode === 'pdf' && docDetail?.has_pdf" class="pdf-pane">
          <div class="pdf-page-bar">
            <span>当前预览：第 {{ activePdfPage }} 页（该块跨 P{{ activeBlock.page_start }}–P{{ activeBlock.page_end }}）</span>
            <div class="page-btns">
              <el-button
                size="small"
                :disabled="activePdfPage <= 1"
                @click="activePdfPage = Math.max(1, activePdfPage - 1)"
              >
                上一页
              </el-button>
              <el-button
                size="small"
                @click="activePdfPage = activePdfPage + 1"
              >
                下一页
              </el-button>
            </div>
          </div>
          <iframe :key="pdfUrl" :src="pdfUrl" class="pdf-iframe" title="原培养方案 PDF" />
        </div>

        <div v-else class="plain-pane">
          <pre class="plain-pre">{{ activeBlock.text_plain || activeBlock.text_preview }}</pre>
        </div>
      </el-card>

      <!-- Right Pane: Interactive Online Table Editor -->
      <el-card shadow="never" class="pane-card right-pane">
        <template #header>
          <div class="pane-head">
            <span>
              {{ activeBlock.block_type === 'table' ? '在线网格化表格编辑器' : '文本/条款块内容预览' }}
              （{{ activeBlock.heading || activeBlock.path }}）
            </span>
            <div v-if="activeBlock.block_type === 'table'" class="pane-controls">
              <el-button size="small" @click="appendRow">+ 末尾加行</el-button>
              <el-button type="primary" size="small" :loading="saving" @click="saveTableBlock">
                保存并增量更新索引
              </el-button>
            </div>
          </div>
        </template>

        <div v-if="activeBlock.block_type === 'table' && editHeaders.length > 0" class="editor-body">
          <!-- Column Headers Editor -->
          <div class="sub-section-label">表头列名（可直接编辑，同步影响行键值对）</div>
          <div class="headers-row">
            <div v-for="(col, cIdx) in editHeaders" :key="col.col" class="header-chip">
              <span class="col-idx">C{{ cIdx + 1 }}</span>
              <el-input
                :model-value="col.name"
                size="small"
                @change="(val: string) => renameHeaderCol(cIdx, val)"
              />
            </div>
          </div>

          <!-- Grid Rows Editor -->
          <div class="sub-section-label" style="margin-top: 12px">
            表格数据行（共 {{ editRows.length }} 行；标黄为小计行，红框为关联异常页行）
          </div>
          <div class="grid-scroll">
            <table class="edit-table">
              <thead>
                <tr>
                  <th style="width: 50px">行号</th>
                  <th style="width: 64px">页码</th>
                  <th style="width: 120px">所属模块</th>
                  <th style="width: 72px">小计行</th>
                  <th v-for="col in editHeaders" :key="col.col" style="min-width: 115px">
                    {{ col.name }}
                  </th>
                  <th style="width: 145px">行操作</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="(row, rIdx) in editRows"
                  :key="rIdx"
                  :class="{
                    'row-subtotal': row.is_subtotal,
                    'row-issue': isRowNearIssue(row),
                  }"
                >
                  <td class="row-num">{{ rIdx + 1 }}</td>
                  <td>
                    <el-input-number
                      v-model="row.page"
                      :controls="false"
                      size="small"
                      style="width: 54px"
                    />
                  </td>
                  <td>
                    <el-input v-model="row.module_code" size="small" placeholder="模块" />
                  </td>
                  <td style="text-align: center">
                    <el-switch v-model="row.is_subtotal" size="small" />
                  </td>
                  <td v-for="col in editHeaders" :key="col.col">
                    <el-input
                      v-model="row.cells[col.name]"
                      type="textarea"
                      :autosize="{ minRows: 1, maxRows: 3 }"
                      size="small"
                    />
                  </td>
                  <td class="row-ops">
                    <el-button size="small" link type="primary" @click="insertRow(rIdx)">↑插</el-button>
                    <el-button size="small" link type="primary" @click="insertRow(rIdx + 1)">↓插</el-button>
                    <el-button size="small" link type="danger" @click="deleteRow(rIdx)">删</el-button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <!-- Footnotes Editor -->
          <div class="footnotes-editor">
            <div class="fn-head">
              <span class="sub-section-label">表注（footnotes）</span>
              <el-button size="small" link type="primary" @click="editFootnotes.push('')">
                + 添加一条表注
              </el-button>
            </div>
            <div v-for="(_fn, fIdx) in editFootnotes" :key="fIdx" class="fn-edit-row">
              <el-input v-model="editFootnotes[fIdx]" size="small" placeholder="输入表注正文" />
              <el-button size="small" link type="danger" @click="editFootnotes.splice(fIdx, 1)">
                删除
              </el-button>
            </div>
          </div>
        </div>

        <div v-else class="non-table-tip">
          <el-alert
            type="info"
            :closable="false"
            show-icon
            title="当前选中的块为正文段落或条款块（仅 table 类型支持网格化在线编辑）。可在上方切换筛选“表格”或选择含异常的表格块。"
          />
          <pre class="plain-pre" style="margin-top: 12px">{{ activeBlock.text_plain || activeBlock.text_preview }}</pre>
        </div>
      </el-card>
    </div>

    <el-empty v-else-if="!loading" description="当前文档暂无解析块，请先返回文档列表触发解析" />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { apiFetch } from '@/api/http'
import { useAdminStore } from '@/stores/admin'
import { useAuthStore } from '@/stores/auth'
import type {
  AdminDocumentDetailResponse,
  DocumentBlockItem,
  TableBlockEditResponse,
  TableHeaderCol,
  TableRowEdit,
} from '@/types/api'

const route = useRoute()
const router = useRouter()
const adminStore = useAdminStore()
const authStore = useAuthStore()

const docId = computed(() => Number(route.params.id))
const loading = ref(false)
const saving = ref(false)
const docDetail = ref<AdminDocumentDetailResponse | null>(null)
const blockFilter = ref<'all' | 'table' | 'issues'>('all')
const selectedBlockId = ref<number | null>(null)
const leftViewMode = ref<'pdf' | 'text'>('pdf')
const activePdfPage = ref<number>(1)

const editHeaders = ref<TableHeaderCol[]>([])
const editRows = ref<TableRowEdit[]>([])
const editFootnotes = ref<string[]>([])
const resolveIssueIds = ref<number[]>([])
const lastSaveResult = ref<TableBlockEditResponse | null>(null)

const blocks = computed(() => docDetail.value?.items || [])
const tableCount = computed(() => blocks.value.filter((b) => b.block_type === 'table').length)
const issueBlockCount = computed(() => blocks.value.filter((b) => b.issues > 0).length)

const filteredBlocks = computed(() => {
  if (blockFilter.value === 'table') return blocks.value.filter((b) => b.block_type === 'table')
  if (blockFilter.value === 'issues') return blocks.value.filter((b) => b.issues > 0)
  return blocks.value
})

const activeBlock = computed<DocumentBlockItem | null>(
  () => blocks.value.find((b) => b.block_id === selectedBlockId.value) || null,
)

const pdfUrl = computed(() => {
  if (!docDetail.value) return ''
  const code = encodeURIComponent(docDetail.value.doc_code)
  const tok = encodeURIComponent(authStore.accessToken)
  return `/api/documents/${code}/file?token=${tok}#page=${activePdfPage.value}`
})

function loadEditableFromBlock(blk: DocumentBlockItem | null) {
  if (!blk) return
  const queryPage = Number(route.query.page)
  activePdfPage.value =
    queryPage && queryPage >= blk.page_start && queryPage <= blk.page_end
      ? queryPage
      : blk.issues_list[0]?.page_no || blk.page_start || 1
  if (!docDetail.value?.has_pdf) {
    leftViewMode.value = 'text'
  }
  resolveIssueIds.value = blk.issues_list.map((i) => i.issue_id)

  const tbl = blk.structured_json?.table
  if (blk.block_type === 'table' && tbl) {
    editHeaders.value = (tbl.header || []).map((h, i) => ({
      col: h.col ?? i,
      name: h.name,
      span: h.span ?? 1,
    }))
    editRows.value = (tbl.rows || []).map((r, i) => ({
      row_no: r.row_no ?? i + 1,
      page: r.page ?? blk.page_start,
      is_subtotal: !!r.is_subtotal,
      module_code: r.module_code ?? blk.structured_json?.module_code ?? null,
      cells: { ...(r.cells || {}) },
      inherited_fields: [...(r.inherited_fields || [])],
      subtotal_note: r.subtotal_note ?? null,
    }))
    editFootnotes.value = [...(tbl.footnotes || [])]
  } else {
    editHeaders.value = []
    editRows.value = []
    editFootnotes.value = []
  }
}

watch(selectedBlockId, () => {
  loadEditableFromBlock(activeBlock.value)
})

async function fetchDetail(preferBlockId?: number | null) {
  loading.value = true
  try {
    const res = await apiFetch<AdminDocumentDetailResponse>(
      `/api/admin/documents/${docId.value}?view=full&page=1&size=200`,
    )
    docDetail.value = res
    const qBlock = preferBlockId ?? (Number(route.query.block_id) || null)
    if (qBlock && res.items.some((b) => b.block_id === qBlock)) {
      selectedBlockId.value = qBlock
    } else {
      const issueBlk = res.items.find((b) => b.issues > 0 && b.block_type === 'table')
      const firstTbl = res.items.find((b) => b.block_type === 'table')
      selectedBlockId.value = issueBlk?.block_id ?? firstTbl?.block_id ?? res.items[0]?.block_id ?? null
    }
    loadEditableFromBlock(activeBlock.value)
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '加载文档详情失败')
  } finally {
    loading.value = false
  }
}

onMounted(() => fetchDetail())

function renameHeaderCol(colIdx: number, newName: string) {
  const trimmed = newName.trim()
  if (!trimmed) return
  const oldName = editHeaders.value[colIdx].name
  if (oldName === trimmed) return
  editHeaders.value[colIdx].name = trimmed
  for (const r of editRows.value) {
    if (oldName in r.cells) {
      r.cells[trimmed] = r.cells[oldName]
      delete r.cells[oldName]
    }
  }
}

function createEmptyRow(defaultPage: number | null, defaultModule: string | null): TableRowEdit {
  const cells: Record<string, string> = {}
  for (const h of editHeaders.value) {
    cells[h.name] = ''
  }
  return {
    row_no: editRows.value.length + 1,
    page: defaultPage,
    is_subtotal: false,
    module_code: defaultModule,
    cells,
    inherited_fields: [],
    subtotal_note: null,
  }
}

function appendRow() {
  const last = editRows.value[editRows.value.length - 1]
  editRows.value.push(
    createEmptyRow(last?.page ?? activeBlock.value?.page_end ?? 1, last?.module_code ?? null),
  )
}

function insertRow(index: number) {
  const refRow = editRows.value[Math.min(index, editRows.value.length - 1)]
  editRows.value.splice(
    index,
    0,
    createEmptyRow(refRow?.page ?? activeBlock.value?.page_start ?? 1, refRow?.module_code ?? null),
  )
}

function deleteRow(index: number) {
  editRows.value.splice(index, 1)
}

function isRowNearIssue(row: TableRowEdit): boolean {
  if (!activeBlock.value?.issues_list.length) return false
  const rowText = Object.values(row.cells).join(' ')
  return activeBlock.value.issues_list.some((iss) => {
    if (iss.page_no && row.page && iss.page_no !== row.page) return false
    if (iss.raw_snippet) {
      const token = iss.raw_snippet.split('|').map((s) => s.trim()).find((s) => s.length >= 4)
      if (token && rowText.includes(token)) return true
    }
    return iss.page_no !== null && row.page === iss.page_no && !rowText.trim()
  })
}

async function saveTableBlock() {
  if (!activeBlock.value) return
  saving.value = true
  try {
    const normalizedRows = editRows.value.map((r, idx) => ({
      row_no: idx + 1,
      page: r.page ?? activeBlock.value?.page_start ?? 1,
      is_subtotal: !!r.is_subtotal,
      module_code: r.module_code || null,
      cells: r.cells,
      inherited_fields: r.inherited_fields || [],
      subtotal_note: r.is_subtotal
        ? r.subtotal_note || '本组列出的课程学分之和，非要求学分'
        : null,
    }))
    const res = await apiFetch<TableBlockEditResponse>(
      `/api/admin/blocks/${activeBlock.value.block_id}/table`,
      {
        method: 'PUT',
        body: {
          header: editHeaders.value,
          rows: normalizedRows,
          footnotes: editFootnotes.value.map((s) => s.trim()).filter(Boolean),
          resolve_issue_ids: resolveIssueIds.value,
        },
      },
    )
    lastSaveResult.value = res
    ElMessage.success(
      `保存成功：重切 ${res.rechunked} 条，重嵌入 ${res.reembedded} 条，缓存复用 ${res.skipped_cached} 条`,
    )
    await fetchDetail(activeBlock.value.block_id)
    await adminStore.fetchHealth()
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '保存表格失败')
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
.editor-page {
  max-width: 1440px;
}

.doc-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}

.doc-meta-left {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.doc-title {
  font-size: 15px;
  color: var(--foreground);
}

.block-filter-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.dual-pane {
  margin-top: 12px;
  display: grid;
  grid-template-columns: 42% 58%;
  gap: 12px;
  align-items: start;
}

@media (max-width: 1100px) {
  .dual-pane {
    grid-template-columns: 1fr;
  }
}

.pane-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-weight: 600;
  font-size: 14px;
  gap: 8px;
}

.pane-controls {
  display: flex;
  align-items: center;
  gap: 8px;
}

.block-issues-box {
  background: var(--el-color-danger-light-9);
  border: 1px solid var(--el-color-danger-light-5);
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 10px;
}

.issues-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--danger-text);
  margin-bottom: 6px;
}

.issues-check-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.issue-check-item {
  height: auto;
  white-space: normal;
  align-items: flex-start;
}

.issue-text {
  font-size: 12px;
  color: var(--danger-text);
  line-height: 1.45;
  white-space: normal;
}

.pdf-page-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
  font-size: 12px;
  color: var(--muted-foreground);
}

.pdf-iframe {
  width: 100%;
  height: 580px;
  border: 1px solid var(--border);
  border-radius: 8px;
}

.plain-pre {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: inherit;
  font-size: 13px;
  line-height: 1.6;
  max-height: 580px;
  overflow: auto;
  background: var(--muted);
  padding: 12px;
  border-radius: 8px;
  border: 1px solid var(--border);
}

.sub-section-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--muted-foreground);
  margin-bottom: 6px;
}

.headers-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.header-chip {
  display: flex;
  align-items: center;
  gap: 4px;
  width: 150px;
}

.col-idx {
  font-size: 11px;
  color: var(--muted-foreground);
  font-weight: 600;
}

.grid-scroll {
  max-height: 460px;
  overflow: auto;
  border: 1px solid var(--border);
  border-radius: 8px;
}

.edit-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}

.edit-table th {
  position: sticky;
  top: 0;
  z-index: 2;
  background: var(--muted);
  padding: 7px 6px;
  text-align: left;
  border-bottom: 1px solid var(--border);
  white-space: nowrap;
}

.edit-table td {
  padding: 5px;
  border-bottom: 1px solid var(--muted);
  vertical-align: middle;
}

.edit-table tr.row-subtotal td {
  background: var(--el-color-warning-light-9);
}

.edit-table tr.row-issue td:first-child {
  border-left: 4px solid var(--danger-text);
}

.row-num {
  text-align: center;
  color: var(--muted-foreground);
  font-weight: 600;
}

.row-ops {
  white-space: nowrap;
}

.footnotes-editor {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px dashed var(--border);
}

.fn-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.fn-edit-row {
  display: flex;
  gap: 8px;
  margin-top: 6px;
}
</style>
