<!--
  管理后台 - RAG 评测对比与失败归因视图
  路由：`/admin/eval`（需 admin / super_admin 角色）
  职责：提供 6 组检索×切片主对照实验快捷配置与参数表单，发起评测任务，对比历史指标（忠实度、精确率、召回率、拒答准确率、延迟等），并展示单次评测的分题型表现与四阶段失败归因。
  关联接口：`GET /api/eval/runs`、`POST /api/eval/run`、`GET /api/eval/report/{run_id}`。
  上下游依赖：依赖 `api/http.ts` 与 `types/api.ts`。
-->
<template>
  <div class="page-container">
    <!-- 评测任务配置与发起卡片 -->
    <el-card shadow="never">
      <template #header>
        <div class="toolbar">
          <div class="toolbar-left">
            <span class="title">RAG 对照与消融评测控制台</span>
            <el-tag size="small" :type="evalCasesCount > 0 ? 'success' : 'warning'">
              当前评测题库：{{ evalCasesCount }} 题
            </el-tag>
          </div>
          <el-button size="small" @click="loadRuns">刷新历史列表</el-button>
        </div>
      </template>

      <el-alert
        v-if="evalCasesCount === 0"
        type="info"
        show-icon
        :closable="false"
        style="margin-bottom: 12px"
        title="当前 eval_cases 表暂无测试题（将在 M3 阶段冻结导入 120 题测试集 testset_v1.jsonl）；此页面已就绪，可直接配置 6 组检索×切片主实验与查看 4 阶段失败归因。"
      />

      <div class="presets-bar">
        <span class="preset-label">6 组主对照快捷配置：</span>
        <el-button
          v-for="p in presets"
          :key="p.code"
          size="small"
          plain
          @click="applyPreset(p)"
        >
          {{ p.label }}
        </el-button>
      </div>

      <el-form :inline="true" size="small" class="eval-form">
        <el-form-item label="实验编号">
          <el-input v-model="runForm.run_code" style="width: 170px" />
        </el-form-item>
        <el-form-item label="检索策略">
          <el-select v-model="runForm.retrieval" style="width: 145px">
            <el-option label="hybrid_rerank" value="hybrid_rerank" />
            <el-option label="hybrid_rrf" value="hybrid_rrf" />
            <el-option label="bm25_only" value="bm25_only" />
            <el-option label="dense_only" value="dense_only" />
          </el-select>
        </el-form-item>
        <el-form-item label="切片策略">
          <el-select v-model="runForm.chunking" style="width: 145px">
            <el-option label="row_structured" value="row_structured" />
            <el-option label="fixed_length" value="fixed_length" />
          </el-select>
        </el-form-item>
        <el-form-item label="rerank_top_n">
          <el-input-number v-model="runForm.rerank_top_n" :min="1" :max="20" />
        </el-form-item>
        <el-form-item label="题量上限">
          <el-input-number v-model="runForm.limit" :min="1" :max="300" />
        </el-form-item>
        <el-form-item>
          <el-button
            type="primary"
            :loading="running"
            :disabled="evalCasesCount === 0"
            @click="startEval"
          >
            发起评测任务
          </el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <!-- 历史评测记录与核心指标横向对比表 -->
    <el-card shadow="never" style="margin-top: 14px">
      <template #header>
        <span class="title">历史评测记录与指标对比 ({{ runs.length }})</span>
      </template>

      <el-table v-loading="loading" :data="runs" border stripe size="small">
        <el-table-column prop="run_id" label="ID" width="60" />
        <el-table-column prop="run_code" label="实验编号" width="170" />
        <el-table-column label="检索策略" width="130">
          <template #default="{ row }">{{ row.config?.retrieval || '-' }}</template>
        </el-table-column>
        <el-table-column label="切片策略" width="130">
          <template #default="{ row }">{{ row.config?.chunking || '-' }}</template>
        </el-table-column>
        <el-table-column prop="case_count" label="题数" width="70" />
        <el-table-column label="忠实度" width="90">
          <template #default="{ row }">
            {{ formatPct(row.overall?.faithfulness) }}
          </template>
        </el-table-column>
        <el-table-column label="精确率" width="85">
          <template #default="{ row }">
            {{ formatPct(row.overall?.context_precision) }}
          </template>
        </el-table-column>
        <el-table-column label="召回率" width="85">
          <template #default="{ row }">
            {{ formatPct(row.overall?.context_recall) }}
          </template>
        </el-table-column>
        <el-table-column label="拒答准确率" width="100">
          <template #default="{ row }">
            {{ formatPct(row.overall?.refusal_accuracy) }}
          </template>
        </el-table-column>
        <el-table-column label="误拒率" width="85">
          <template #default="{ row }">
            {{ formatPct(row.overall?.false_refusal_rate) }}
          </template>
        </el-table-column>
        <el-table-column label="引用命中" width="90">
          <template #default="{ row }">
            {{ formatPct(row.overall?.citation_hit_rate) }}
          </template>
        </el-table-column>
        <el-table-column label="P50 延迟" width="95">
          <template #default="{ row }">
            {{ row.overall?.latency_p50_ms != null ? `${row.overall.latency_p50_ms} ms` : '-' }}
          </template>
        </el-table-column>
        <el-table-column label="P95 延迟" width="95">
          <template #default="{ row }">
            {{ row.overall?.latency_p95_ms != null ? `${row.overall.latency_p95_ms} ms` : '-' }}
          </template>
        </el-table-column>
        <el-table-column prop="corpus_hash" label="语料指纹" width="145" />
        <el-table-column prop="finished_at" label="完成时间" min-width="165" />
        <el-table-column label="报告详情" width="100" fixed="right">
          <template #default="{ row }">
            <el-button size="small" link type="primary" @click="viewReport(row.run_id)">
              查看报告
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <!-- 单次评测报告详情与四阶段失败归因面板 -->
    <el-card v-if="activeReport" shadow="never" style="margin-top: 14px">
      <template #header>
        <div class="toolbar">
          <span class="title">
            评测报告详情：{{ activeReport.run_code }} (corpus_hash={{ activeReport.corpus_hash }})
          </span>
          <el-button size="small" @click="activeReport = null">收起详情</el-button>
        </div>
      </template>

      <div class="report-metrics">
        <div v-for="(val, key) in activeReport.overall" :key="key" class="rm-item">
          <span class="rm-k">{{ key }}</span>
          <strong class="rm-v">{{ val ?? '-' }}</strong>
        </div>
      </div>

      <div class="sub-title">分题型表现 (by_type)</div>
      <el-table :data="byTypeRows" size="small" border style="margin-bottom: 14px">
        <el-table-column prop="qtype" label="题型" width="140" />
        <el-table-column prop="total" label="总题数" width="90" />
        <el-table-column prop="answered" label="作答数" width="90" />
        <el-table-column prop="refused" label="拒答数" width="90" />
      </el-table>

      <div class="sub-title">四阶段失败归因明细 ({{ activeReport.failures.length }})</div>
      <el-table :data="activeReport.failures" size="small" border>
        <el-table-column prop="case_uid" label="题号" width="110" />
        <el-table-column prop="stage" label="归因阶段" width="130">
          <template #default="{ row }">
            <el-tag size="small" type="danger">{{ row.stage }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="reason" label="失败原因" min-width="260" />
      </el-table>
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { ApiError, apiFetch } from '@/api/http'
import type { EvalReportResponse, EvalRunSummary } from '@/types/api'

// 列表与执行状态、题库题量、历史实验与当前展开报告详情
const loading = ref(false)
const running = ref(false)
const evalCasesCount = ref(0)
const runs = ref<EvalRunSummary[]>([])
const activeReport = ref<EvalReportResponse | null>(null)

const runForm = reactive({
  run_code: `exp-${new Date().toISOString().slice(0, 10)}-1`,
  retrieval: 'hybrid_rerank',
  chunking: 'row_structured',
  rerank_top_n: 6,
  limit: 120,
})

// 6 组检索策略 × 切片策略主对照消融实验快捷预设
const presets = [
  { label: 'A1 纯稠密×行结构化', code: 'A1-dense-row', retrieval: 'dense_only', chunking: 'row_structured' },
  { label: 'A2 纯稠密×定长512', code: 'A2-dense-fixed512', retrieval: 'dense_only', chunking: 'fixed_length' },
  { label: 'B1 混合×行结构化', code: 'B1-hybrid-row', retrieval: 'hybrid_rrf', chunking: 'row_structured' },
  { label: 'B2 混合×定长512', code: 'B2-hybrid-fixed512', retrieval: 'hybrid_rrf', chunking: 'fixed_length' },
  { label: 'C1 混合+重排×行结构化(生产)', code: 'C1-hybrid-rerank-row', retrieval: 'hybrid_rerank', chunking: 'row_structured' },
  { label: 'C2 混合+重排×定长512', code: 'C2-hybrid-rerank-fixed512', retrieval: 'hybrid_rerank', chunking: 'fixed_length' },
]

/** 应用预设实验配置并生成带时间戳后缀的唯一实验编号 */
function applyPreset(p: (typeof presets)[number]) {
  runForm.run_code = `${p.code}-${Date.now().toString().slice(-4)}`
  runForm.retrieval = p.retrieval
  runForm.chunking = p.chunking
}

/** 将 0–1 比例指标格式化为一位小数百分比 */
function formatPct(val: unknown): string {
  if (typeof val !== 'number') return '-'
  return `${(val * 100).toFixed(1)}%`
}

// 将报告中按题型聚合的统计字典转换为表格行数组
const byTypeRows = computed(() => {
  if (!activeReport.value) return []
  return Object.entries(activeReport.value.by_type || {}).map(([qtype, stats]) => ({
    qtype,
    ...(stats || {}),
  }))
})

/** 拉取评测题库规模与历史评测运行列表 */
async function loadRuns() {
  loading.value = true
  try {
    const res = await apiFetch<{ eval_cases_count: number; items: EvalRunSummary[] }>('/api/eval/runs')
    evalCasesCount.value = res.eval_cases_count
    runs.value = res.items || []
  } catch (err: unknown) {
    if (!(err instanceof ApiError && err.status === 401)) {
      ElMessage.error(err instanceof Error ? err.message : '加载评测历史失败')
    }
  } finally {
    loading.value = false
  }
}

onMounted(loadRuns)

/** 按当前参数发起一次评测任务，完成后刷新列表并自动展开报告 */
async function startEval() {
  if (!runForm.run_code.trim()) {
    ElMessage.warning('请填写实验编号')
    return
  }
  running.value = true
  try {
    const res = await apiFetch<{ run_id: number; run_code: string; case_count: number }>('/api/eval/run', {
      method: 'POST',
      body: {
        run_code: runForm.run_code.trim(),
        config: {
          retrieval: runForm.retrieval,
          chunking: runForm.chunking,
          rerank_top_n: runForm.rerank_top_n,
        },
        case_filter: {
          limit: runForm.limit,
        },
      },
    })
    ElMessage.success(`评测 ${res.run_code} 完成（共 ${res.case_count} 题）`)
    await loadRuns()
    await viewReport(res.run_id)
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '评测执行失败')
  } finally {
    running.value = false
  }
}

/** 拉取并展开指定运行记录的完整评测报告与失败归因 */
async function viewReport(runId: number) {
  try {
    activeReport.value = await apiFetch<EvalReportResponse>(`/api/eval/report/${runId}`)
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '加载评测报告失败')
  }
}
</script>

<style scoped>
/* 评测配置栏、预设按钮组与报告指标卡片样式 */
.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.toolbar-left {
  display: flex;
  align-items: center;
  gap: 10px;
}

.title {
  font-size: 15px;
  font-weight: 700;
  color: #0f172a;
}

.presets-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}

.preset-label {
  font-size: 12.5px;
  color: #475569;
  font-weight: 600;
}

.eval-form {
  margin-top: 6px;
}

.report-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 14px;
}

.rm-item {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 8px 12px;
  min-width: 125px;
}

.rm-k {
  display: block;
  font-size: 11.5px;
  color: #64748b;
}

.rm-v {
  font-size: 16px;
  color: #0f172a;
}

.sub-title {
  font-size: 13px;
  font-weight: 600;
  color: #334155;
  margin: 10px 0 6px;
}
</style>
