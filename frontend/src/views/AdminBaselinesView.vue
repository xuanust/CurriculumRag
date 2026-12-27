<!--
  管理后台 - 毕业要求学分基线建档视图
  路由：`/admin/baselines`（需 admin / super_admin 角色）
  职责：管理各专业/版本课程模块的最低要求学分基线（required_credit），强制要求填写原文依据（evidence_text），支持筛选、新增/编辑、draft 一键转为 confirmed、删除以及 YAML/JSON 批量导入。
  关联接口：`GET/PUT /api/admin/baselines`、`DELETE /api/admin/baselines/{id}`、`POST /api/admin/baselines/import`。
  上下游依赖：依赖 `api/http.ts` 与 `types/api.ts`。
-->
<template>
  <div class="page-container">
    <h1>毕业学分基线</h1>
    <!-- 合规红线提醒：严禁由选课池小计行推导要求学分 -->
    <el-alert
      type="warning"
      show-icon
      :closable="false"
      style="margin-bottom: 16px"
      title="合规红线：要求学分基线（required_credit）严禁使用课程清单小计行自动推导，每条记录必须填写真实培养方案正文原文依据（evidence_text）。"
    />

    <el-card shadow="never">
      <!-- 筛选与批量导入/新增工具栏 -->
      <template #header>
        <div class="toolbar">
          <div class="toolbar-left">
            <el-input
              v-model="filterMajor"
              placeholder="专业"
              size="small"
              clearable
              style="width: 140px"
            />
            <el-input
              v-model="filterGrade"
              placeholder="版本年份"
              size="small"
              clearable
              style="width: 110px"
            />
            <el-button size="small" @click="loadBaselines">刷新查询</el-button>
          </div>
          <div class="toolbar-right">
            <el-button size="small" @click="importVisible = true">批量导入 YAML/JSON</el-button>
            <el-button type="primary" size="small" @click="openCreate">+ 新增模块基线</el-button>
          </div>
        </div>
      </template>

      <el-table v-loading="loading" :data="baselines" border stripe size="small">
        <el-table-column prop="major" label="专业" width="110" />
        <el-table-column prop="grade" label="版本" width="70" />
        <el-table-column prop="module_code" label="模块编码" width="120" />
        <el-table-column prop="module_name" label="模块名称" width="140" />
        <el-table-column prop="required_credit" label="要求学分" width="90">
          <template #default="{ row }">
            <strong>{{ row.required_credit }}</strong>
          </template>
        </el-table-column>
        <el-table-column prop="source_doc_code" label="依据文档" width="150" />
        <el-table-column prop="source_page" label="页码" width="65" />
        <el-table-column prop="evidence_text" label="原文依据摘录" min-width="220" show-overflow-tooltip />
        <el-table-column prop="status" label="状态" width="105">
          <template #default="{ row }">
            <el-tag
              size="small"
              :type="
                row.status === 'confirmed'
                  ? 'success'
                  : row.status === 'draft'
                    ? 'warning'
                    : 'info'
              "
            >
              {{ row.status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="210" fixed="right">
          <template #default="{ row }">
            <el-button
              v-if="row.status === 'draft'"
              size="small"
              link
              type="success"
              @click="confirmRow(row)"
            >
              转为 confirmed
            </el-button>
            <el-button size="small" link type="primary" @click="openEdit(row)">编辑</el-button>
            <el-button size="small" link type="danger" @click="removeRow(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <!-- 新增 / 编辑学分基线弹窗 -->
    <el-dialog v-model="editVisible" :title="isEdit ? '编辑学分基线' : '新增学分基线'" width="580px">
      <el-form label-width="110px" size="small">
        <el-form-item label="专业" required>
          <el-input v-model="form.major" />
        </el-form-item>
        <el-form-item label="版本年份" required>
          <el-input-number v-model="form.grade" :min="2015" :max="2035" />
        </el-form-item>
        <el-form-item label="模块编码" required>
          <el-input v-model="form.module_code" placeholder="如 专业核心课" />
        </el-form-item>
        <el-form-item label="模块名称" required>
          <el-input v-model="form.module_name" placeholder="如 专业核心课程" />
        </el-form-item>
        <el-form-item label="要求学分 (>0)" required>
          <el-input-number v-model="form.required_credit" :min="0.5" :step="0.5" :precision="1" />
        </el-form-item>
        <el-form-item label="来源文档编码" required>
          <el-input v-model="form.source_doc_code" placeholder="如 SE-2024-PLAN-v1" />
        </el-form-item>
        <el-form-item label="来源页码">
          <el-input-number v-model="form.source_page" :min="1" />
        </el-form-item>
        <el-form-item label="原文依据" required>
          <el-input
            v-model="form.evidence_text"
            type="textarea"
            :rows="3"
            placeholder="必填：粘贴培养方案中明确规定最低/要求学分的原文句子"
          />
        </el-form-item>
        <el-form-item label="状态">
          <el-select v-model="form.status" style="width: 100%">
            <el-option label="草稿 (draft)" value="draft" />
            <el-option label="已确认 (confirmed)" value="confirmed" />
            <el-option label="已废弃 (deprecated)" value="deprecated" />
          </el-select>
        </el-form-item>
        <el-form-item label="核对人 / 备注">
          <el-input v-model="form.note" placeholder="可选备注说明" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submitForm">保存基线</el-button>
      </template>
    </el-dialog>

    <!-- YAML / JSON 基线配置文件批量导入弹窗 -->
    <el-dialog v-model="importVisible" title="批量导入基线 (YAML / JSON)" width="460px">
      <p style="font-size: 13px; color: var(--muted-foreground); margin-top: 0">
        支持导入仓库中如 <code>baselines/sample_se_2024.yaml</code> 的基线配置文件。
      </p>
      <input type="file" accept=".yaml,.yml,.json" @change="onImportFile" />
      <template #footer>
        <el-button @click="importVisible = false">取消</el-button>
        <el-button type="primary" :loading="importing" @click="submitImport">开始导入</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ApiError, apiFetch } from '@/api/http'
import type { BaselineInput, BaselineItem } from '@/types/api'

// 列表状态、筛选条件、编辑弹窗与批量导入状态
const loading = ref(false)
const saving = ref(false)
const importing = ref(false)
const baselines = ref<BaselineItem[]>([])
const filterMajor = ref('')
const filterGrade = ref('')

const editVisible = ref(false)
const isEdit = ref(false)
const importVisible = ref(false)
const importFile = ref<File | null>(null)

const form = reactive<BaselineInput>({
  major: '软件工程',
  grade: 2024,
  module_code: '',
  module_name: '',
  required_credit: 10,
  source_doc_code: 'SE-2024-PLAN-v1',
  source_page: 1,
  source_row_no: null,
  evidence_text: '',
  status: 'draft',
  confirmed_by: null,
  note: null,
})

/** 按专业与版本年份筛选拉取学分基线列表 */
async function loadBaselines() {
  loading.value = true
  try {
    const qs = new URLSearchParams()
    if (filterMajor.value.trim()) qs.set('major', filterMajor.value.trim())
    if (filterGrade.value.trim()) qs.set('grade', filterGrade.value.trim())
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    baselines.value = await apiFetch<BaselineItem[]>(`/api/admin/baselines${suffix}`)
  } catch (err: unknown) {
    if (!(err instanceof ApiError && err.status === 401)) {
      ElMessage.error(err instanceof Error ? err.message : '加载基线列表失败')
    }
  } finally {
    loading.value = false
  }
}

onMounted(loadBaselines)

/** 打开新增基线弹窗并重置为默认值 */
function openCreate() {
  isEdit.value = false
  Object.assign(form, {
    major: '软件工程',
    grade: 2024,
    module_code: '',
    module_name: '',
    required_credit: 10,
    source_doc_code: 'SE-2024-PLAN-v1',
    source_page: 1,
    source_row_no: null,
    evidence_text: '',
    status: 'draft',
    confirmed_by: null,
    note: null,
  })
  editVisible.value = true
}

/** 打开编辑弹窗并回填选中行基线数据 */
function openEdit(row: BaselineItem) {
  isEdit.value = true
  Object.assign(form, {
    major: row.major,
    grade: row.grade,
    module_code: row.module_code,
    module_name: row.module_name,
    required_credit: row.required_credit,
    source_doc_code: row.source_doc_code,
    source_page: row.source_page,
    source_row_no: row.source_row_no,
    evidence_text: row.evidence_text,
    status: row.status,
    confirmed_by: row.confirmed_by,
    note: row.note,
  })
  editVisible.value = true
}

/** 校验必填字段与原文依据后新增或更新基线 */
async function submitForm() {
  if (!form.module_code.trim() || !form.module_name.trim() || !form.evidence_text.trim()) {
    ElMessage.warning('模块编码、模块名称与原文依据均不能为空')
    return
  }
  saving.value = true
  try {
    await apiFetch<BaselineItem>('/api/admin/baselines', {
      method: 'PUT',
      body: { ...form },
    })
    ElMessage.success('基线保存成功')
    editVisible.value = false
    await loadBaselines()
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '保存失败')
  } finally {
    saving.value = false
  }
}

/** 将草稿态基线快速确认升级为 `confirmed` */
async function confirmRow(row: BaselineItem) {
  try {
    await apiFetch<BaselineItem>('/api/admin/baselines', {
      method: 'PUT',
      body: {
        major: row.major,
        grade: row.grade,
        module_code: row.module_code,
        module_name: row.module_name,
        required_credit: row.required_credit,
        source_doc_code: row.source_doc_code,
        source_page: row.source_page,
        source_row_no: row.source_row_no,
        evidence_text: row.evidence_text,
        status: 'confirmed',
        confirmed_by: 'admin-ui',
        note: row.note,
      },
    })
    ElMessage.success(`已将 ${row.module_name} 设为 confirmed`)
    await loadBaselines()
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '操作失败')
  }
}

/** 二次确认后删除指定学分基线记录 */
async function removeRow(row: BaselineItem) {
  try {
    await ElMessageBox.confirm(`确认删除基线 ${row.major} ${row.grade} ${row.module_name}？`, '删除确认', {
      type: 'warning',
    })
    await apiFetch(`/api/admin/baselines/${row.id}`, { method: 'DELETE' })
    ElMessage.success('已删除')
    await loadBaselines()
  } catch {
    // cancelled
  }
}

/** 记录选中的 YAML/JSON 基线导入文件 */
function onImportFile(ev: Event) {
  const input = ev.target as HTMLInputElement
  importFile.value = input.files?.[0] || null
}

/** 上传 YAML/JSON 配置文件执行批量导入 */
async function submitImport() {
  if (!importFile.value) {
    ElMessage.warning('请选择 YAML 或 JSON 文件')
    return
  }
  const fd = new FormData()
  fd.append('file', importFile.value)
  importing.value = true
  try {
    const res = await apiFetch<Record<string, number>>('/api/admin/baselines/import', {
      method: 'POST',
      body: fd,
    })
    if (typeof res.imported === 'number') {
      ElMessage.success(`导入完成：共导入 ${res.imported} 条基线`)
    } else {
      ElMessage.success(`导入完成：新增 ${res.inserted ?? 0} 条，更新 ${res.updated ?? 0} 条`)
    }
    importVisible.value = false
    importFile.value = null
    await loadBaselines()
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '批量导入失败')
  } finally {
    importing.value = false
  }
}
</script>

<style scoped>
/* 顶栏筛选与操作按钮组布局样式 */
.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.toolbar-left,
.toolbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
</style>
