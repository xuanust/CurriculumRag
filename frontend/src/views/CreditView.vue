<!--
  学分归集分析视图
  路由：`/credit`（需登录）
  职责：支持教务网页分页粘贴去重累加或 Excel/CSV 上传导入成绩单，展示有效已修学分、加权 GPA、学分守恒对账（reconciliation）、通识分类与未通过课程、歧义/未匹配人工归集覆盖及选课池未修课程清单。
  关联接口：`POST /api/credit/parse-paste`、`POST /api/credit/analyze`、`GET /api/credit/gap`、`GET /api/credit/latest`、`DELETE /api/credit/transcript`。
  上下游依赖：依赖 `api/http.ts`、`stores/auth.ts` 与 `stores/student.ts`。
-->
<template>
  <div class="page-container">
    <h1>学分归集分析</h1>
    <!-- 顶部适用口径栏与示例/清空操作工具条 -->
    <el-card shadow="never" class="top-card">
      <div class="profile-bar">
        <div class="profile-controls">
          <div class="ctrl-item">
            <span class="ctrl-label">专业</span>
            <el-select
              :model-value="studentStore.major"
              size="small"
              style="width: 150px"
              @change="onMajorChange"
            >
              <el-option
                v-for="m in studentStore.availableMajors"
                :key="m"
                :label="m"
                :value="m"
              />
            </el-select>
          </div>

          <div class="ctrl-item">
            <span class="ctrl-label">入学年月</span>
            <el-date-picker
              :model-value="studentStore.enrollmentYm"
              type="month"
              format="YYYY年MM月"
              value-format="YYYY-MM"
              :clearable="false"
              size="small"
              style="width: 145px"
              @update:model-value="onYmChange"
            />
          </div>

          <el-tag v-if="studentStore.resolvedGrade" type="primary" size="small">
            适用 {{ studentStore.resolvedGrade }} 版培养方案
          </el-tag>
          <el-tag v-else type="danger" size="small">
            {{ studentStore.versionMissingError || '当前年月暂无方案' }}
          </el-tag>

          <span class="hash-pill" title="当前登录账号，成绩记录按账号严格隔离">
            当前账号: <code>{{ authStore.user?.display_name || authStore.user?.username || '-' }}</code>
          </span>
        </div>

        <div class="profile-actions">
          <el-button size="small" plain @click="loadDemoTranscript">
            载入示例成绩单
          </el-button>
          <el-button size="small" type="danger" plain @click="clearTranscript">
            清空成绩记录
          </el-button>
        </div>
      </div>
    </el-card>

    <!-- 第一步：成绩单采集页签（网页粘贴去重 / Excel/CSV 上传） -->
    <el-card shadow="never" style="margin-top: 16px">
      <template #header>
        <div class="card-header-flex">
          <span>导入成绩单</span>
          <span class="sub-tip">支持分批粘贴，自动去重。成绩仅保存在当前账号下。</span>
        </div>
      </template>

      <el-tabs v-model="inputTab">
        <el-tab-pane label="粘贴教务成绩" name="paste">
          <div class="paste-zone" @paste="handlePaste">
            <el-input
              v-model="pasteText"
              type="textarea"
              :rows="5"
              placeholder="请在教务系统成绩页面全选/框选表格内容（Ctrl+C），然后在此处按 Ctrl+V 粘贴；支持第1页～第4页分批粘贴自动去重累加。"
            />
            <div class="paste-toolbar">
              <div class="paste-stats">
                <el-tag size="small" type="info">
                  当前暂存有效课程：{{ studentStore.transcriptRows.length }} 门
                </el-tag>
                <el-tag v-if="lastPasteInfo" size="small" type="success">
                  最近一次：新增 {{ lastPasteInfo.added_count }} 门 · 去重跳过
                  {{ lastPasteInfo.dedup_skipped }} 门
                </el-tag>
              </div>
              <div class="paste-btns">
                <el-button
                  size="small"
                  :loading="parsingPaste"
                  :disabled="!pasteText.trim()"
                  @click="manualParseText"
                >
                  手动解析文本框内容并追加
                </el-button>
                <el-button
                  type="primary"
                  size="small"
                  :loading="analyzing"
                  :disabled="studentStore.transcriptRows.length === 0"
                  @click="analyzeCurrentRows"
                >
                  开始学分归集分析
                </el-button>
              </div>
            </div>
          </div>

          <el-alert
            v-if="incompleteWarnings.length > 0"
            type="warning"
            show-icon
            :closable="false"
            style="margin-top: 12px"
            :title="`检测到 ${incompleteWarnings.length} 条末尾截断/残缺行，已拦截未计入正式汇总，请补复制对应页面：`"
          >
            <ul class="warn-list">
              <li v-for="(w, i) in incompleteWarnings" :key="i">
                序号 {{ w.seq ?? '-' }} · {{ w.course_name || '未知课程' }}（{{ w.reason }}）
              </li>
            </ul>
          </el-alert>

          <el-collapse v-if="studentStore.transcriptRows.length > 0" style="margin-top: 12px">
            <el-collapse-item
              :title="`查看或删改已采集的 ${studentStore.transcriptRows.length} 门课程明细`"
              name="rows"
            >
              <el-table :data="studentStore.transcriptRows" size="small" border max-height="280">
                <el-table-column prop="course_code" label="课程编号" width="110" />
                <el-table-column prop="course_name" label="课程名称" min-width="160" />
                <el-table-column prop="credit" label="学分" width="75" />
                <el-table-column prop="score_raw" label="成绩" width="80" />
                <el-table-column prop="semester" label="学期" width="140" />
                <el-table-column prop="course_nature" label="教务课程性质" min-width="140" />
                <el-table-column prop="course_attr" label="属性" width="80" />
                <el-table-column label="操作" width="70">
                  <template #default="{ $index }">
                    <el-button link type="danger" size="small" @click="removeRow($index)">
                      删除
                    </el-button>
                  </template>
                </el-table-column>
              </el-table>
            </el-collapse-item>
          </el-collapse>
        </el-tab-pane>

        <el-tab-pane label="Excel / CSV 文件上传" name="file">
          <el-upload
            drag
            action="#"
            :auto-upload="false"
            :show-file-list="false"
            accept=".xlsx,.csv"
            :on-change="handleFileSelect"
          >
            <el-icon class="el-icon--upload"><UploadFilled /></el-icon>
            <div class="el-upload__text">
              将教务导出的 <code>.xlsx</code> 或 <code>.csv</code> 成绩单拖到此处，或
              <em>点击选择上传</em>
            </div>
            <template #tip>
              <div class="el-upload__tip">
                仅支持 .xlsx / .csv 表格文件；为保证学分计算准确，PDF/Word 成绩单将予以拒收。
              </div>
            </template>
          </el-upload>
        </el-tab-pane>
      </el-tabs>
    </el-card>

    <!-- 第二步：学分归集分析结果展示区 -->
    <template v-if="summary">
      <!-- 必显免责声明 -->
      <el-alert
        type="info"
        show-icon
        :closable="false"
        style="margin-top: 16px"
        :title="summary.disclaimer"
      />

      <!-- 后端归集告警信息 -->
      <el-alert
        v-for="(w, idx) in summary.warnings"
        :key="idx"
        type="warning"
        show-icon
        :closable="false"
        style="margin-top: 10px"
        :title="w"
      />

      <!-- 核心指标与分项学分守恒对账卡片 -->
      <el-row :gutter="16" style="margin-top: 16px">
        <el-col :xs="24" :md="6">
          <el-card shadow="never" class="metric-card">
            <div class="metric-label">有效已归集学分（去重且通过）</div>
            <div class="metric-val">{{ summary.total_earned }}</div>
            <div class="metric-sub">
              适用方案：{{ summary.major }} · {{ summary.grade ?? '未绑定版本' }} 版
            </div>
          </el-card>
        </el-col>
        <el-col :xs="24" :md="6">
          <el-card shadow="never" class="metric-card">
            <div class="metric-label">加权平均绩点（GPA，已剔除 P 课程）</div>
            <div class="metric-val" style="color: var(--status-online-fg)">
              {{ summary.gpa_summary?.weighted_gpa ?? '—' }}
            </div>
            <div class="metric-sub">
              加权均分 {{ summary.gpa_summary?.weighted_avg_score ?? '—' }} · 通过
              {{ summary.gpa_summary?.passed_course_count ?? 0 }} 门 / 未通过
              {{ summary.gpa_summary?.failed_course_count ?? 0 }} 门
            </div>
          </el-card>
        </el-col>
        <el-col :xs="24" :md="12">
          <el-card shadow="never" class="metric-card">
            <div class="recon-head">
              <span class="metric-label">§6.4.1 分项学分守恒对账（原始导入 = 已归集 + 待定 + 重修 + 不及格）</span>
              <el-tag :type="summary.reconciliation.passed ? 'success' : 'danger'" size="small">
                {{ summary.reconciliation.passed ? '分项账目守恒校验通过' : '对账存在偏差' }}
              </el-tag>
            </div>
            <div class="recon-grid">
              <div class="recon-cell">
                <span>原始导入总学分</span>
                <strong>{{ summary.reconciliation.raw_total_credit }}</strong>
              </div>
              <div class="recon-cell">
                <span>已归集去重</span>
                <strong>{{ summary.reconciliation.earned_credit }}</strong>
              </div>
              <div class="recon-cell">
                <span>待确认/未归集</span>
                <strong>{{ summary.reconciliation.unmatched_credit }}</strong>
              </div>
              <div class="recon-cell">
                <span>重修去重剔除</span>
                <strong>{{ summary.reconciliation.retake_dedup }}</strong>
              </div>
              <div class="recon-cell">
                <span>不及格剔除</span>
                <strong>{{ summary.reconciliation.failed_excluded }}</strong>
              </div>
              <div class="recon-cell">
                <span>守恒误差 diff</span>
                <strong>{{ summary.reconciliation.diff }}</strong>
              </div>
            </div>
          </el-card>
        </el-col>
      </el-row>

      <!-- 通识已通过类别与未通过/待重修课程明细 -->
      <el-row
        v-if="(summary.gen_ed_breakdown?.length || 0) > 0 || (summary.failed_courses?.length || 0) > 0"
        :gutter="16"
        style="margin-top: 16px"
      >
        <el-col v-if="(summary.gen_ed_breakdown?.length || 0) > 0" :xs="24" :md="12">
          <el-card shadow="never">
            <template #header>
              <span>通识教育已通过类别（不含未通过课程）</span>
            </template>
            <div style="display: flex; flex-wrap: wrap; gap: 8px">
              <el-tag
                v-for="cat in summary.gen_ed_breakdown"
                :key="cat.category"
                type="success"
                effect="plain"
              >
                {{ cat.category }}：{{ cat.earned_credit }} 学分（{{ cat.courses.map((c) => c.course_name).join('、') }}）
              </el-tag>
            </div>
          </el-card>
        </el-col>
        <el-col v-if="(summary.failed_courses?.length || 0) > 0" :xs="24" :md="12">
          <el-card shadow="never" style="border-color: var(--el-color-danger-light-5)">
            <template #header>
              <span style="color: var(--danger-text)">
                未通过 / 待重修课程（共 {{ summary.failed_courses!.length }} 门，不计入已修学分）
              </span>
            </template>
            <div style="display: flex; flex-wrap: wrap; gap: 8px">
              <el-tag
                v-for="fc in summary.failed_courses"
                :key="`${fc.course_code}-${fc.course_name}`"
                type="danger"
                effect="plain"
              >
                {{ fc.course_name }}（{{ fc.credit }} 学分 · 成绩 {{ fc.score_raw ?? '未通过' }}）
              </el-tag>
            </div>
          </el-card>
        </el-col>
      </el-row>

      <!-- 多模块歧义与未匹配课程人工指定归集面板 -->
      <el-card
        v-if="pendingOverrideRows.length > 0"
        shadow="never"
        style="margin-top: 16px; border-color: var(--el-color-warning-light-5)"
      >
        <template #header>
          <div class="card-header-flex">
            <span>待人工确认归集课程（共 {{ pendingOverrideRows.length }} 门，选择模块后点击重算）</span>
            <el-button type="primary" size="small" :loading="analyzing" @click="applyManualOverrides">
              应用手动归集并重算
            </el-button>
          </div>
        </template>
        <el-table :data="pendingOverrideRows" size="small" border>
          <el-table-column prop="kindLabel" label="类型" width="110">
            <template #default="{ row }">
              <el-tag :type="row.kind === 'ambiguous' ? 'warning' : 'info'" size="small">
                {{ row.kindLabel }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="course_code" label="课程编号" width="115">
            <template #default="{ row }">{{ row.course_code || '无编号' }}</template>
          </el-table-column>
          <el-table-column prop="course_name" label="课程名称" min-width="170" />
          <el-table-column prop="credit" label="学分" width="75" />
          <el-table-column prop="hint" label="参考线索" min-width="160" />
          <el-table-column label="手动指定所属模块" min-width="220">
            <template #default="{ row }">
              <el-select
                v-model="studentStore.manualOverrides[row.overrideKey]"
                size="small"
                filterable
                allow-create
                clearable
                placeholder="请选择或输入模块名"
                style="width: 100%"
              >
                <el-option
                  v-for="opt in getOverrideOptions(row.candidates)"
                  :key="opt"
                  :label="opt"
                  :value="opt"
                />
              </el-select>
            </template>
          </el-table-column>
        </el-table>
      </el-card>

      <!-- 模块学分汇总与选课池缺口对照主表 -->
      <el-card shadow="never" style="margin-top: 16px">
        <template #header>
          <div class="card-header-flex">
            <span>模块学分汇总与选课池缺口对照</span>
            <el-button type="primary" plain size="small" @click="goAskWithTranscript">
              带着成绩去智能问答分析 →
            </el-button>
          </div>
        </template>

        <el-alert
          v-if="allBaselineMissing"
          type="info"
          show-icon
          :closable="false"
          style="margin-bottom: 12px"
          title="当前适用版本暂未建档要求学分基线，按合规原则隐藏“要求学分”与“学分差值”列，仅展示已修学分汇总。"
        />

        <el-table :data="summary.modules" border stripe>
          <el-table-column prop="module_name" label="课程模块" min-width="180" />
          <el-table-column prop="module_code" label="模块编码" width="140" />
          <el-table-column prop="earned_credit" label="已修学分" width="120">
            <template #default="{ row }">
              <strong>{{ row.earned_credit }}</strong>
            </template>
          </el-table-column>

          <el-table-column
            v-if="!allBaselineMissing"
            prop="required_credit"
            label="方案要求学分"
            width="130"
          >
            <template #default="{ row }">
              {{ row.required_credit !== null ? row.required_credit : '未建档' }}
            </template>
          </el-table-column>

          <el-table-column v-if="!allBaselineMissing" prop="gap" label="数值差值（要求 - 已修）" width="180">
            <template #default="{ row }">
              <span v-if="row.gap === null">—</span>
              <span v-else-if="row.gap > 0" class="gap-pos">差 {{ row.gap }} 学分</span>
              <span v-else class="gap-neg">
                {{ row.gap === 0 ? '差值 0' : `超出 ${Math.abs(row.gap)} 学分` }}
              </span>
            </template>
          </el-table-column>

          <el-table-column prop="baseline_status" label="基线建档状态" width="140">
            <template #default="{ row }">
              <el-tag
                size="small"
                :type="
                  row.baseline_status === 'confirmed'
                    ? 'success'
                    : row.baseline_status === 'draft'
                      ? 'warning'
                      : 'info'
                "
              >
                {{
                  row.baseline_status === 'confirmed'
                    ? '已确认 confirmed'
                    : row.baseline_status === 'draft'
                      ? '草稿参考 draft'
                      : '未建档 missing'
                }}
              </el-tag>
            </template>
          </el-table-column>

          <el-table-column label="选课池课程对照" width="160">
            <template #default="{ row }">
              <el-button size="small" link type="primary" @click="openGapModal(row.module_code)">
                查看未修课程清单
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-card>
    </template>

    <!-- 选课池未修课程清单弹窗 -->
    <el-dialog v-model="gapDialogVisible" title="模块选课池未见修读课程清单" width="720px">
      <div v-if="gapLoading">
        <el-skeleton :rows="5" animated />
      </div>
      <div v-else-if="gapData">
        <el-alert
          type="info"
          :closable="false"
          show-icon
          style="margin-bottom: 10px"
          :title="gapData.note"
        />
        <div class="gap-summary-line">
          <span>模块：<strong>{{ gapData.module_name }}</strong></span>
          <span>｜ 已修：<strong>{{ gapData.earned_credit }}</strong></span>
          <span v-if="gapData.required_credit !== null">
            ｜ 要求：<strong>{{ gapData.required_credit }}</strong>
          </span>
          <span v-if="gapData.gap !== null">｜ 差值：<strong>{{ gapData.gap }}</strong></span>
        </div>
        <el-table :data="gapData.missing_courses" size="small" border max-height="360">
          <el-table-column prop="course_code" label="课程编号" width="110" />
          <el-table-column prop="course_name" label="课程名称" min-width="160" />
          <el-table-column prop="credit" label="学分" width="75" />
          <el-table-column prop="open_semester" label="开课学期" width="90">
            <template #default="{ row }">{{ row.open_semester || '—' }}</template>
          </el-table-column>
          <el-table-column prop="note" label="说明" min-width="150" />
        </el-table>
        <div class="gap-disclaimer">{{ gapData.disclaimer }}</div>
      </div>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { UploadFilled } from '@element-plus/icons-vue'
import type { UploadFile } from 'element-plus'
import { apiFetch } from '@/api/http'
import { useAuthStore } from '@/stores/auth'
import { useStudentStore } from '@/stores/student'
import type {
  CreditAnalyzeResponse,
  GapReportResponse,
  IncompleteRowWarning,
  ParsePasteResponse,
  PasteTranscriptRow,
} from '@/types/api'

const router = useRouter()
const authStore = useAuthStore()
const studentStore = useStudentStore()

// 进入页面时向服务端同步当前账号最新成绩记录
onMounted(async () => {
  await studentStore.loadServerCredit()
})

// 采集表单、解析/分析状态及未修课程清单弹窗状态
const inputTab = ref<'paste' | 'file'>('paste')
const pasteText = ref('')
const parsingPaste = ref(false)
const analyzing = ref(false)
const lastPasteInfo = ref<{ added_count: number; dedup_skipped: number } | null>(null)
const incompleteWarnings = ref<IncompleteRowWarning[]>([])

const gapDialogVisible = ref(false)
const gapLoading = ref(false)
const gapData = ref<GapReportResponse | null>(null)

// 当全部模块均无基线建档时隐藏「要求学分 / 数值差值」列以保持口径严谨
const summary = computed(() => studentStore.creditSummary)
const allBaselineMissing = computed(
  () => !!summary.value && summary.value.modules.length > 0 && summary.value.modules.every((m) => m.baseline_status === 'missing'),
)

// 人工归集下拉框兜底模块名清单
const DEFAULT_MODULES = [
  '通识教育课',
  '学科基础课',
  '专业基础课',
  '专业核心课',
  '专业选修课',
  '集中实践环节',
  '创新创业实践',
]

/** 待人工确认模块归属的表格行视图模型 */
interface PendingOverrideRow {
  overrideKey: string
  kind: 'ambiguous' | 'unmatched'
  kindLabel: string
  course_code: string | null
  course_name: string
  credit: number
  hint: string
  candidates: string[]
}

// 汇总歧义与未匹配课程为统一的人工归集确认列表
const pendingOverrideRows = computed<PendingOverrideRow[]>(() => {
  if (!summary.value) return []
  const list: PendingOverrideRow[] = []
  for (const a of summary.value.ambiguous || []) {
    const key = a.course_code ? a.course_code.toUpperCase() : `${a.course_name}|${a.credit}`
    list.push({
      overrideKey: key,
      kind: 'ambiguous',
      kindLabel: '多模块歧义',
      course_code: a.course_code,
      course_name: a.course_name,
      credit: a.credit,
      hint: `候选模块：${(a.candidates || []).join(' / ')}`,
      candidates: a.candidates || [],
    })
  }
  for (const u of summary.value.unmatched || []) {
    const key = u.course_code ? u.course_code.toUpperCase() : `${u.course_name}|${u.credit}`
    list.push({
      overrideKey: key,
      kind: 'unmatched',
      kindLabel: '未匹配模块',
      course_code: u.course_code,
      course_name: u.course_name,
      credit: u.credit,
      hint: u.course_nature ? `教务性质：${u.course_nature}` : '无课程编号且未匹配教务性质',
      candidates: [],
    })
  }
  return list
})

/** 合并候选模块、当前方案已有模块及默认模块作为下拉选项 */
function getOverrideOptions(cands: string[]): string[] {
  const existingMods = (summary.value?.modules || []).map((m) => m.module_code)
  return Array.from(new Set([...cands, ...existingMods, ...DEFAULT_MODULES]))
}

/** 切换专业后同步口径并自动重算已有成绩 */
async function onMajorChange(val: string) {
  await studentStore.createSessionForProfile(val, studentStore.enrollmentYm)
  if (studentStore.transcriptRows.length > 0) {
    await analyzeCurrentRows()
  }
}

/** 切换入学年月后同步口径并自动重算已有成绩 */
async function onYmChange(val: string | null) {
  if (!val) return
  await studentStore.createSessionForProfile(studentStore.major, val)
  if (studentStore.transcriptRows.length > 0) {
    await analyzeCurrentRows()
  }
}

/** 调用后端粘贴解析接口，支持 HTML 表格或纯文本并自动与已有课程去重累加 */
async function submitPastePayload(html: string | null, text: string) {
  if (!html && !text.trim()) return
  parsingPaste.value = true
  try {
    const res = await apiFetch<ParsePasteResponse>('/api/credit/parse-paste', {
      method: 'POST',
      body: {
        html,
        text,
        existing_rows: studentStore.transcriptRows,
      },
    })
    studentStore.transcriptRows = res.parsed_rows
    lastPasteInfo.value = {
      added_count: res.added_count,
      dedup_skipped: res.dedup_skipped,
    }
    incompleteWarnings.value = res.incomplete_rows || []
    if (res.added_count > 0) {
      ElMessage.success(`成功追加 ${res.added_count} 门课程（去重跳过 ${res.dedup_skipped} 条）`)
    } else if (res.dedup_skipped > 0) {
      ElMessage.info(`粘贴的 ${res.dedup_skipped} 门课程均已存在，未重复计入`)
    } else if (res.warnings.length > 0) {
      ElMessage.warning(res.warnings[0])
    }
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '粘贴解析失败')
  } finally {
    parsingPaste.value = false
  }
}

/** 捕获粘贴事件：优先提取教务网页 HTML 表格，纯文本则延迟读取文本框后解析 */
async function handlePaste(ev: ClipboardEvent) {
  const html = ev.clipboardData?.getData('text/html') || ''
  const text = ev.clipboardData?.getData('text/plain') || ''
  if (html && html.includes('<tr')) {
    ev.preventDefault()
    pasteText.value = text || '（已捕获教务网页 HTML 表格并提交解析）'
    await submitPastePayload(html, text)
  } else if (text.trim()) {
    // 放行默认粘贴写入文本框后再触发纯文本解析
    setTimeout(() => {
      submitPastePayload(null, pasteText.value)
    }, 50)
  }
}

/** 手动触发文本框内容解析并追加到暂存课程列表 */
async function manualParseText() {
  await submitPastePayload(null, pasteText.value)
}

/** 删除指定序号的暂存课程行 */
function removeRow(idx: number) {
  const copy = [...studentStore.transcriptRows]
  copy.splice(idx, 1)
  studentStore.transcriptRows = copy
}

/** 将暂存课程行与手动归集覆盖提交后端执行学分汇总与对账 */
async function analyzeCurrentRows() {
  if (studentStore.transcriptRows.length === 0) return
  if (studentStore.versionMissingError) {
    ElMessage.warning(studentStore.versionMissingError)
    return
  }
  analyzing.value = true
  try {
    const res = await apiFetch<CreditAnalyzeResponse>('/api/credit/analyze', {
      method: 'POST',
      body: {
        student_hash: studentStore.studentHash,
        major: studentStore.major,
        enrollment_ym: studentStore.enrollmentYm || null,
        grade: studentStore.resolvedGrade,
        rows: studentStore.transcriptRows,
        manual_overrides: studentStore.manualOverrides,
      },
    })
    studentStore.creditSummary = res
    ElMessage.success('学分归集分析已完成')
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '学分归集分析失败')
  } finally {
    analyzing.value = false
  }
}

/** 携带当前学分汇总上下文跳转至智能问答页 */
function goAskWithTranscript() {
  studentStore.attachCreditToChat = true
  router.push('/')
}

/** 应用人工归集覆盖并重新执行分析 */
async function applyManualOverrides() {
  await analyzeCurrentRows()
}

/** 校验并上传 `.xlsx` / `.csv` 成绩单文件（拦截 PDF/Word） */
async function handleFileSelect(uploadFile: UploadFile) {
  const raw = uploadFile.raw
  if (!raw) return
  const lowerName = raw.name.toLowerCase()
  if (!lowerName.endsWith('.xlsx') && !lowerName.endsWith('.csv')) {
    ElMessage.error('不支持的文件格式：仅允许上传 .xlsx 或 .csv 成绩单（PDF/Word 已禁收）')
    return
  }
  if (studentStore.versionMissingError) {
    ElMessage.warning(studentStore.versionMissingError)
    return
  }
  const fd = new FormData()
  fd.append('file', raw)
  fd.append('student_hash', studentStore.studentHash)
  fd.append('major', studentStore.major)
  if (studentStore.enrollmentYm) fd.append('enrollment_ym', studentStore.enrollmentYm)
  if (studentStore.resolvedGrade !== null) fd.append('grade', String(studentStore.resolvedGrade))
  fd.append('manual_overrides', JSON.stringify(studentStore.manualOverrides))

  analyzing.value = true
  try {
    const res = await apiFetch<CreditAnalyzeResponse>('/api/credit/analyze', {
      method: 'POST',
      body: fd,
    })
    studentStore.creditSummary = res
    await studentStore.loadServerCredit()
    lastPasteInfo.value = null
    incompleteWarnings.value = []
    ElMessage.success(`文件 ${raw.name} 上传并归集成功`)
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '文件解析与归集失败')
  } finally {
    analyzing.value = false
  }
}

/** 载入内置演示成绩单（覆盖重修、不及格及未匹配场景）并立即分析 */
async function loadDemoTranscript() {
  const sampleRows: PasteTranscriptRow[] = [
    {
      seq: 1,
      semester: '2024-2025秋季学期',
      course_code: '720GS001',
      course_name: '思想道德与法治',
      credit: 3.0,
      score_raw: '84',
      score_num: 84,
      grade_point: 3.3,
      course_attr: '必修',
      course_nature: '公共基础课程/思政类',
    },
    {
      seq: 2,
      semester: '2024-2025秋季学期',
      course_code: '800JC001',
      course_name: '高等数学（一）',
      credit: 5.0,
      score_raw: '78',
      score_num: 78,
      grade_point: 2.7,
      course_attr: '必修',
      course_nature: '公共基础课程/数学类',
    },
    {
      seq: 3,
      semester: '2024-2025秋季学期',
      course_code: '800ZP001',
      course_name: '程序设计基础',
      credit: 4.0,
      score_raw: '88',
      score_num: 88,
      grade_point: 3.7,
      course_attr: '必修',
      course_nature: '专业基础课',
    },
    {
      seq: 4,
      semester: '2024-2025春季学期',
      course_code: '800ZP023',
      course_name: '数据结构',
      credit: 4.0,
      score_raw: '62',
      score_num: 62,
      grade_point: 1.7,
      exam_nature: '正常考试',
      course_attr: '必修',
      course_nature: '专业核心课',
    },
    {
      seq: 5,
      semester: '2025-2026秋季学期',
      course_code: '800ZP023',
      course_name: '数据结构',
      credit: 4.0,
      score_raw: '85',
      score_num: 85,
      grade_point: 3.7,
      exam_nature: '重修',
      course_attr: '必修',
      course_nature: '专业核心课',
    },
    {
      seq: 6,
      semester: '2025-2026秋季学期',
      course_code: '800ZP026',
      course_name: '操作系统',
      credit: 3.5,
      score_raw: '48',
      score_num: 48,
      grade_point: 0.0,
      course_attr: '必修',
      course_nature: '专业核心课',
    },
    {
      seq: 7,
      semester: '2025-2026春季学期',
      course_code: '',
      course_name: '校际交流拓展专题课',
      credit: 2.0,
      score_raw: '91',
      score_num: 91,
      grade_point: 4.0,
      course_attr: '选修',
      course_nature: '',
    },
  ]
  studentStore.transcriptRows = sampleRows
  studentStore.manualOverrides = {}
  lastPasteInfo.value = { added_count: sampleRows.length, dedup_skipped: 0 }
  incompleteWarnings.value = []
  await analyzeCurrentRows()
}

/** 清空当前账号在服务端与本地的成绩单记录与暂存提示 */
async function clearTranscript() {
  await studentStore.clearCreditOnly()
  pasteText.value = ''
  lastPasteInfo.value = null
  incompleteWarnings.value = []
  ElMessage.info('已清空当前账号的成绩记录')
}

/** 打开并拉取指定模块选课池中尚未修读的课程清单 */
async function openGapModal(moduleCode: string) {
  gapDialogVisible.value = true
  gapLoading.value = true
  gapData.value = null
  try {
    const qs = new URLSearchParams({
      student_hash: studentStore.studentHash,
      major: studentStore.major,
      module_code: moduleCode,
    })
    if (studentStore.enrollmentYm) qs.set('enrollment_ym', studentStore.enrollmentYm)
    if (studentStore.resolvedGrade !== null) qs.set('grade', String(studentStore.resolvedGrade))
    gapData.value = await apiFetch<GapReportResponse>(`/api/credit/gap?${qs.toString()}`)
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '加载缺口课程清单失败')
  } finally {
    gapLoading.value = false
  }
}
</script>

<style scoped>
/* 顶栏口径条、守恒对账指标卡与缺口差值语义色样式 */
.profile-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}

.profile-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}

.ctrl-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.ctrl-label {
  font-size: 13px;
  color: var(--muted-foreground);
  font-weight: 500;
}

.hash-pill {
  font-size: 12px;
  color: var(--muted-foreground);
}

.profile-actions {
  display: flex;
  gap: 8px;
}

.card-header-flex {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-weight: 600;
}

.sub-tip {
  font-size: 12px;
  font-weight: 400;
  color: var(--muted-foreground);
}

.paste-toolbar {
  margin-top: 10px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.paste-stats {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  max-width: 100%;
}

.paste-stats :deep(.el-tag) {
  max-width: 100%;
  white-space: normal;
  height: auto;
  line-height: 1.4;
  padding: 3px 8px;
}

.paste-btns {
  display: flex;
  gap: 8px;
}

.warn-list {
  margin: 6px 0 0;
  padding-left: 18px;
  font-size: 13px;
}

.metric-card {
  height: 100%;
}

.metric-label {
  font-size: 13px;
  color: var(--muted-foreground);
}

.metric-val {
  margin-top: 8px;
  font-size: 30px;
  font-weight: 700;
  color: var(--primary);
}

.metric-sub {
  margin-top: 4px;
  font-size: 13px;
  color: var(--muted-foreground);
}

.recon-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}

.recon-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(110px, 1fr));
  gap: 10px;
}

.recon-cell {
  background: var(--muted);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.recon-cell span {
  font-size: 12px;
  color: var(--muted-foreground);
}

.recon-cell strong {
  font-size: 16px;
  color: var(--foreground);
}

.gap-pos {
  color: var(--warning-text);
  font-weight: 600;
}

.gap-neg {
  color: var(--status-online-fg);
  font-weight: 600;
}

.gap-summary-line {
  margin-bottom: 10px;
  font-size: 14px;
  color: var(--foreground);
}

.gap-disclaimer {
  margin-top: 10px;
  font-size: 12px;
  color: var(--muted-foreground);
}
</style>
