<!--
  管理后台 - 文档与解析异常管理视图
  路由：`/admin/documents`（需 admin / super_admin 角色）
  职责：展示已登记培养方案与大纲文档列表及未解决解析异常，支持专业/年份筛选、上传新文档、异步触发文档解析并轮询进度，以及跳转至详情页在线修复异常。
  关联接口：`GET/POST /api/admin/documents`、`POST /api/admin/documents/{id}/parse`、`GET /api/admin/parse-failures`。
  上下游依赖：依赖 `api/http.ts`、`stores/admin.ts` 与 `types/api.ts`。
-->
<template>
  <div class="page-container">
    <el-card shadow="never">
      <!-- 筛选工具条与上传入口 -->
      <template #header>
        <div class="toolbar">
          <div class="toolbar-left">
            <span class="title">培养方案与语料文档管理</span>
            <el-input
              v-model="filterMajor"
              placeholder="筛选专业（如 软件工程）"
              size="small"
              clearable
              style="width: 170px"
            />
            <el-input
              v-model="filterGrade"
              placeholder="筛选年份（如 2024）"
              size="small"
              clearable
              style="width: 150px"
            />
            <el-button size="small" @click="loadAll">查询刷新</el-button>
          </div>
          <el-button type="primary" size="small" @click="uploadVisible = true">
            + 上传新文档 (.pdf / .docx)
          </el-button>
        </div>
      </template>

      <!-- 当前异步解析任务实时进度横幅 -->
      <div v-if="activeTask" class="task-banner">
        <div class="task-head">
          <span>正在执行异步解析任务：<code>{{ activeTask.task_id }}</code></span>
          <el-tag size="small">{{ activeTask.status }}</el-tag>
        </div>
        <el-progress :percentage="Math.round((activeTask.progress || 0) * 100)" />
      </div>

      <!-- 已登记文档列表 / 未解决解析异常双页签 -->
      <el-tabs v-model="activeTab">
        <el-tab-pane :label="`已登记文档 (${filteredDocs.length})`" name="docs">
          <el-table v-loading="loading" :data="filteredDocs" border stripe size="small">
            <el-table-column prop="doc_code" label="文档编码" width="165" />
            <el-table-column prop="title" label="文档标题" min-width="200" />
            <el-table-column prop="major" label="专业" width="115" />
            <el-table-column prop="grade" label="版本" width="70" />
            <el-table-column prop="effective_from_ym" label="适用入学年月起" width="120" />
            <el-table-column prop="parse_status" label="解析状态" width="110">
              <template #default="{ row }">
                <el-tag
                  size="small"
                  :type="
                    row.parse_status === 'online'
                      ? 'success'
                      : row.parse_status === 'needs_fix'
                        ? 'warning'
                        : row.parse_status === 'failed'
                          ? 'danger'
                          : 'info'
                  "
                >
                  {{ row.parse_status }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="issues_unresolved" label="未解异常" width="85">
              <template #default="{ row }">
                <el-tag v-if="row.issues_unresolved > 0" type="danger" size="small">
                  {{ row.issues_unresolved }} 条
                </el-tag>
                <span v-else style="color: #64748b">0</span>
              </template>
            </el-table-column>
            <el-table-column prop="page_count" label="页数" width="65" />
            <el-table-column prop="parse_version" label="v" width="50" />
            <el-table-column label="操作" width="210" fixed="right">
              <template #default="{ row }">
                <el-button
                  size="small"
                  link
                  type="primary"
                  :disabled="!!activeTask"
                  @click="triggerParse(row)"
                >
                  触发解析
                </el-button>
                <el-button
                  size="small"
                  link
                  type="primary"
                  @click="router.push(`/admin/documents/${row.id}`)"
                >
                  预览与在线表格编辑
                </el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-tab-pane>

        <el-tab-pane :label="`未解决解析异常 (${failures.length})`" name="issues">
          <el-table v-loading="loading" :data="failures" border stripe size="small">
            <el-table-column prop="doc_code" label="文档编码" width="160" />
            <el-table-column prop="page_no" label="页码" width="65" />
            <el-table-column prop="table_no" label="表号" width="90" />
            <el-table-column prop="issue_type" label="异常类型" width="150" />
            <el-table-column prop="severity" label="级别" width="80">
              <template #default="{ row }">
                <el-tag
                  size="small"
                  :type="row.severity === 'high' ? 'danger' : row.severity === 'medium' ? 'warning' : 'info'"
                >
                  {{ row.severity }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="detail" label="异常详情" min-width="220" />
            <el-table-column prop="raw_snippet" label="原文片段" min-width="200" show-overflow-tooltip />
            <el-table-column label="定位修复" width="120" fixed="right">
              <template #default="{ row }">
                <el-button
                  size="small"
                  type="warning"
                  plain
                  @click="jumpToFix(row)"
                >
                  定位并修复
                </el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-tab-pane>
      </el-tabs>
    </el-card>

    <!-- 上传培养方案或课程大纲弹窗 -->
    <el-dialog v-model="uploadVisible" title="上传培养方案或课程大纲" width="520px">
      <el-form label-width="110px" size="small">
        <el-form-item label="选择文件" required>
          <input type="file" accept=".pdf,.docx" @change="onFileInput" />
        </el-form-item>
        <el-form-item label="专业 (major)">
          <el-input v-model="uploadForm.major" placeholder="软件工程" />
        </el-form-item>
        <el-form-item label="版本年份" required>
          <el-input-number v-model="uploadForm.grade" :min="2015" :max="2035" />
        </el-form-item>
        <el-form-item label="适用入学年月起">
          <el-input v-model="uploadForm.effective_from_ym" placeholder="如 2024-09" />
        </el-form-item>
        <el-form-item label="文档类型">
          <el-select v-model="uploadForm.doc_type" style="width: 100%">
            <el-option label="培养方案 (plan)" value="plan" />
            <el-option label="课程大纲 (syllabus)" value="syllabus" />
            <el-option label="学分基线 (baseline)" value="baseline" />
          </el-select>
        </el-form-item>
        <el-form-item label="文档编码">
          <el-input v-model="uploadForm.doc_code" placeholder="留空按文件名自动推断" />
        </el-form-item>
        <el-form-item label="文档标题">
          <el-input v-model="uploadForm.title" placeholder="如 软件工程专业培养方案（2024版）" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="uploadVisible = false">取消</el-button>
        <el-button type="primary" :loading="uploading" @click="submitUpload">上传登记</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { ApiError, apiFetch } from '@/api/http'
import { useAdminStore } from '@/stores/admin'
import type {
  DocumentSummary,
  DocumentUploadResponse,
  ParseIssueItem,
  TaskStatusResponse,
} from '@/types/api'

const router = useRouter()
const adminStore = useAdminStore()

// 列表加载状态、当前页签、文档与异常数据、筛选条件及异步解析任务状态
const loading = ref(false)
const activeTab = ref<'docs' | 'issues'>('docs')
const docs = ref<DocumentSummary[]>([])
const failures = ref<ParseIssueItem[]>([])
const filterMajor = ref('')
const filterGrade = ref('')
const activeTask = ref<TaskStatusResponse | null>(null)

// 上传弹窗表单与待上传文件引用
const uploadVisible = ref(false)
const uploading = ref(false)
const selectedFile = ref<File | null>(null)
const uploadForm = reactive({
  major: '软件工程',
  grade: 2024,
  effective_from_ym: '2024-09',
  doc_type: 'plan',
  doc_code: '',
  title: '',
})

// 前端即时按专业关键字与版本年份过滤文档表格
const filteredDocs = computed(() => {
  return docs.value.filter((d) => {
    if (filterMajor.value.trim() && !d.major.includes(filterMajor.value.trim())) return false
    if (filterGrade.value.trim() && String(d.grade) !== filterGrade.value.trim()) return false
    return true
  })
})

/** 并发拉取文档列表与未解决的解析异常记录 */
async function loadAll() {
  loading.value = true
  try {
    const [dList, fRes] = await Promise.all([
      apiFetch<DocumentSummary[]>('/api/admin/documents'),
      apiFetch<{ total: number; items: ParseIssueItem[] }>('/api/admin/parse-failures?resolved=false'),
    ])
    docs.value = dList
    failures.value = fRes.items || []
  } catch (err: unknown) {
    if (!(err instanceof ApiError && err.status === 401)) {
      ElMessage.error(err instanceof Error ? err.message : '加载文档列表失败')
    }
  } finally {
    loading.value = false
  }
}

onMounted(loadAll)

/** 记录文件选择器选中的 `.pdf` / `.docx` 文件 */
function onFileInput(ev: Event) {
  const target = ev.target as HTMLInputElement
  selectedFile.value = target.files?.[0] || null
}

/** 构造 FormData 并上传登记新文档，成功后刷新列表 */
async function submitUpload() {
  if (!selectedFile.value) {
    ElMessage.warning('请先选择 .pdf 或 .docx 文件')
    return
  }
  const fd = new FormData()
  fd.append('file', selectedFile.value)
  fd.append('major', uploadForm.major)
  fd.append('grade', String(uploadForm.grade))
  if (uploadForm.effective_from_ym) fd.append('effective_from_ym', uploadForm.effective_from_ym)
  fd.append('doc_type', uploadForm.doc_type)
  if (uploadForm.doc_code.trim()) fd.append('doc_code', uploadForm.doc_code.trim())
  if (uploadForm.title.trim()) fd.append('title', uploadForm.title.trim())

  uploading.value = true
  try {
    const res = await apiFetch<DocumentUploadResponse>('/api/admin/documents', {
      method: 'POST',
      body: fd,
    })
    ElMessage.success(res.message)
    uploadVisible.value = false
    selectedFile.value = null
    await loadAll()
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '上传失败')
  } finally {
    uploading.value = false
  }
}

/** 触发后端异步解析任务并通过 `adminStore.pollTask` 轮询直至完成（处理 409 串行锁提示） */
async function triggerParse(doc: DocumentSummary) {
  try {
    const res = await apiFetch<{ task_id: string; status: string }>(
      `/api/admin/documents/${doc.id}/parse`,
      { method: 'POST' },
    )
    activeTask.value = { task_id: res.task_id, status: 'running', progress: 0.1, result: null, error: null }
    const finalTask = await adminStore.pollTask(res.task_id, (t) => {
      activeTask.value = t
    })
    if (finalTask.status === 'succeeded') {
      ElMessage.success(`文档 ${doc.doc_code} 解析完成`)
    } else {
      ElMessage.error(`解析失败：${finalTask.error || '未知错误'}`)
    }
    activeTask.value = null
    await loadAll()
    await adminStore.fetchHealth()
  } catch (err: unknown) {
    activeTask.value = null
    if (err instanceof ApiError && err.status === 409) {
      ElMessage.warning('当前已有解析或索引重建任务在运行，请稍后再试 (409)')
    } else {
      ElMessage.error(err instanceof Error ? err.message : '触发解析失败')
    }
  }
}

/** 跳转至对应文档详情页并携带异常块 ID 与页码用于自动定位修复 */
function jumpToFix(iss: ParseIssueItem) {
  if (!iss.document_id) return
  const query: Record<string, string> = {}
  if (iss.block_id) query.block_id = String(iss.block_id)
  if (iss.page_no) query.page = String(iss.page_no)
  router.push({ path: `/admin/documents/${iss.document_id}`, query })
}
</script>

<style scoped>
/* 顶栏筛选布局与异步解析任务进度条样式 */
.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.toolbar-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.title {
  font-size: 15px;
  font-weight: 700;
  color: #0f172a;
  margin-right: 8px;
}

.task-banner {
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  border-radius: 8px;
  padding: 10px 14px;
  margin-bottom: 14px;
}

.task-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 13px;
  margin-bottom: 6px;
}
</style>
