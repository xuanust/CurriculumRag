<!--
  管理后台 - 索引分区与重建视图
  路由：`/admin/index`（需 admin / super_admin 角色）
  职责：展示全局语料指纹（corpus_hash）、向量嵌入覆盖率、模型配置及各专业-版本分区状态，支持外部模型依赖实时探活和带串行锁的异步索引重建。
  关联接口：`GET /api/admin/index/status`、`POST /api/admin/index/rebuild`、`GET /api/health/deps`。
  上下游依赖：依赖 `api/http.ts`、`stores/admin.ts` 与 `types/api.ts`。
-->
<template>
  <div class="page-container">
    <h1>索引管理</h1>
    <!-- 顶部核心指标卡片（语料指纹 / 嵌入覆盖率 / 嵌入重排模型 / 生成模型） -->
    <el-row :gutter="16">
      <el-col :xs="24" :md="6">
        <el-card shadow="never" class="stat-card">
          <div class="stat-label">语料指纹 (corpus_hash)</div>
          <div class="stat-value mono">{{ status?.corpus_hash || '-' }}</div>
          <div class="stat-sub">内存缓存分区：{{ status?.cached_partitions ?? 0 }} 个</div>
        </el-card>
      </el-col>
      <el-col :xs="24" :md="6">
        <el-card shadow="never" class="stat-card">
          <div class="stat-label">切片向量覆盖率</div>
          <div class="stat-value">{{ embedCoverageText }}</div>
          <div class="stat-sub">
            已嵌入 {{ status?.chunks_embedded ?? 0 }} / {{ status?.chunks_total ?? 0 }}
          </div>
        </el-card>
      </el-col>
      <el-col :xs="24" :md="6">
        <el-card shadow="never" class="stat-card">
          <div class="stat-label">嵌入与重排模型</div>
          <div class="stat-value sm">{{ status?.embed_model || '-' }} ({{ status?.embed_dim ?? '-' }}d)</div>
          <div class="stat-sub">重排：{{ status?.rerank_model || '-' }}</div>
        </el-card>
      </el-col>
      <el-col :xs="24" :md="6">
        <el-card shadow="never" class="stat-card">
          <div class="stat-label">生成模型</div>
          <div class="stat-value sm">{{ status?.gen_model || '-' }}</div>
          <div class="stat-sub">
            <el-button size="small" link type="primary" :loading="adminStore.depsLoading" @click="probeDeps">
              立即探测外部依赖可达性
            </el-button>
          </div>
        </el-card>
      </el-col>
    </el-row>

    <!-- 外部依赖实时探活结果栏 -->
    <el-card v-if="adminStore.depsHealth" shadow="never" style="margin-top: 16px">
      <div class="deps-row">
        <span>外部依赖实时探活：</span>
        <el-tag :type="adminStore.depsHealth.deepseek?.reachable ? 'success' : 'danger'" size="small">
          DeepSeek ({{ adminStore.depsHealth.deepseek?.model }}):
          {{ adminStore.depsHealth.deepseek?.reachable ? `${adminStore.depsHealth.deepseek.latency_ms}ms` : '异常' }}
        </el-tag>
        <el-tag :type="adminStore.depsHealth.embedding?.reachable ? 'success' : 'danger'" size="small">
          Embedding ({{ adminStore.depsHealth.embedding?.model }}):
          {{ adminStore.depsHealth.embedding?.reachable ? `${adminStore.depsHealth.embedding.latency_ms}ms` : '异常' }}
        </el-tag>
        <el-tag :type="adminStore.depsHealth.rerank?.reachable ? 'success' : 'danger'" size="small">
          Rerank ({{ adminStore.depsHealth.rerank?.model }}):
          {{ adminStore.depsHealth.rerank?.reachable ? `${adminStore.depsHealth.rerank.latency_ms}ms` : '异常' }}
        </el-tag>
      </div>
    </el-card>

    <!-- 各专业-版本索引分区与切片明细表 -->
    <el-card shadow="never" style="margin-top: 16px">
      <template #header>
        <div class="toolbar">
          <span class="title">索引分区与切片明细</span>
          <el-button size="small" @click="loadStatus">刷新状态</el-button>
        </div>
      </template>

      <el-table v-loading="loading" :data="status?.partitions || []" border stripe size="small">
        <el-table-column prop="major" label="专业" width="120" />
        <el-table-column prop="grade" label="版本" width="80" />
        <el-table-column label="包含文档" min-width="200">
          <template #default="{ row }">
            <el-tag
              v-for="dc in row.doc_codes"
              :key="dc"
              size="small"
              style="margin-right: 4px"
            >
              {{ dc }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="chunks_total" label="总切片" width="90" />
        <el-table-column prop="chunks_embedded" label="已嵌入" width="90" />
        <el-table-column prop="chunks_pending" label="待嵌入" width="85" />
        <el-table-column prop="chunks_failed" label="失败" width="75" />
        <el-table-column prop="courses_count" label="课程主数据" width="100" />
        <el-table-column prop="bm25_cached" label="BM25 磁盘缓存" width="130">
          <template #default="{ row }">
            <el-tag size="small" :type="row.bm25_cached ? 'success' : 'info'">
              {{ row.bm25_cached ? '已落盘' : '运行期按需构建' }}
            </el-tag>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <!-- 异步索引重建触发面板（支持按文档筛选与强制重算） -->
    <el-card shadow="never" style="margin-top: 16px">
      <template #header>
        <span class="title">触发异步索引重建（带串行锁与增量跳过）</span>
      </template>
      <div class="rebuild-row">
        <el-select
          v-model="selectedDocCodes"
          multiple
          clearable
          placeholder="可选：限定文档编码（留空则检查全部文档）"
          style="width: 380px"
          size="small"
        >
          <el-option v-for="dc in allDocCodes" :key="dc" :label="dc" :value="dc" />
        </el-select>
        <el-checkbox v-model="forceRebuild" size="small">
          强制重算（即使 corpus_hash 未变也重建 BM25/补齐缺失向量）
        </el-checkbox>
        <el-button type="primary" size="small" :loading="rebuilding" @click="triggerRebuild">
          开始重建索引
        </el-button>
      </div>
      <div v-if="rebuildTask" class="task-progress">
        <el-progress :percentage="Math.round((rebuildTask.progress || 0) * 100)" />
        <span class="task-msg">任务 {{ rebuildTask.task_id }}：{{ rebuildTask.status }}</span>
      </div>
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { ApiError, apiFetch } from '@/api/http'
import { useAdminStore } from '@/stores/admin'
import type { IndexStatusResponse, TaskStatusResponse } from '@/types/api'

/** 触发异步索引重建接口响应结构 */
interface RebuildRes {
  task_id: string | null
  status: string
  corpus_hash: string
}

// 索引状态数据、重建目标文档、强制重算开关及异步任务进度
const adminStore = useAdminStore()
const loading = ref(false)
const rebuilding = ref(false)
const status = ref<IndexStatusResponse | null>(null)
const selectedDocCodes = ref<string[]>([])
const forceRebuild = ref(false)
const rebuildTask = ref<TaskStatusResponse | null>(null)

// 计算切片向量化覆盖率百分比文案
const embedCoverageText = computed(() => {
  if (!status.value || !status.value.chunks_total) return '0%'
  const pct = (status.value.chunks_embedded / status.value.chunks_total) * 100
  return `${pct.toFixed(1)}%`
})

// 汇总所有分区中的文档编码供重建选择器多选
const allDocCodes = computed(() => {
  const codes = new Set<string>()
  for (const p of status.value?.partitions || []) {
    for (const c of p.doc_codes) codes.add(c)
  }
  return Array.from(codes)
})

/** 拉取全局及分分区索引状态与模型配置 */
async function loadStatus() {
  loading.value = true
  try {
    status.value = await apiFetch<IndexStatusResponse>('/api/admin/index/status')
  } catch (err: unknown) {
    if (!(err instanceof ApiError && err.status === 401)) {
      ElMessage.error(err instanceof Error ? err.message : '加载索引状态失败')
    }
  } finally {
    loading.value = false
  }
}

onMounted(loadStatus)

/** 主动探活 DeepSeek / Embedding / Rerank 外部模型服务 */
async function probeDeps() {
  try {
    await adminStore.fetchDepsHealth(true)
  } catch {
    ElMessage.error('外部依赖探测失败')
  }
}

/** 触发异步索引重建并轮询进度；语料指纹未变且未勾选强制重算时自动跳过，并发时提示 409 */
async function triggerRebuild() {
  rebuilding.value = true
  try {
    const res = await apiFetch<RebuildRes>('/api/admin/index/rebuild', {
      method: 'POST',
      body: {
        doc_codes: selectedDocCodes.value,
        force: forceRebuild.value,
      },
    })
    if (res.status === 'skipped') {
      ElMessage.info(`corpus_hash (${res.corpus_hash}) 未变化，已跳过重复重建`)
      rebuilding.value = false
      return
    }
    if (res.task_id) {
      rebuildTask.value = {
        task_id: res.task_id,
        status: 'running',
        progress: 0.1,
        result: null,
        error: null,
      }
      const fin = await adminStore.pollTask(res.task_id, (t) => {
        rebuildTask.value = t
      })
      if (fin.status === 'succeeded') {
        ElMessage.success('索引重建已完成')
      } else {
        ElMessage.error(`索引重建失败：${fin.error || '未知错误'}`)
      }
      rebuildTask.value = null
      await loadStatus()
      await adminStore.fetchHealth()
    }
  } catch (err: unknown) {
    if (err instanceof ApiError && err.status === 409) {
      ElMessage.warning('存在并发解析或重建任务，已被串行锁拦截 (409)')
    } else {
      ElMessage.error(err instanceof Error ? err.message : '触发重建失败')
    }
  } finally {
    rebuilding.value = false
  }
}
</script>

<style scoped>
/* 顶部统计卡片、等宽指纹字体与重建操作栏样式 */
.stat-card {
  height: 100%;
}

.stat-label {
  font-size: 13px;
  color: var(--muted-foreground);
}

.stat-value {
  margin-top: 8px;
  font-size: 22px;
  font-weight: 700;
  color: var(--foreground);
}

.stat-value.mono {
  font-family: var(--font-mono);
  font-size: 18px;
  color: var(--primary);
}

.stat-value.sm {
  font-size: 16px;
}

.stat-sub {
  margin-top: 6px;
  font-size: 12px;
  color: var(--muted-foreground);
}

.deps-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 13px;
}

.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.title {
  font-size: 15px;
  font-weight: 700;
  color: var(--foreground);
}

.rebuild-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}

.task-progress {
  margin-top: 12px;
  max-width: 480px;
}

.task-msg {
  font-size: 12px;
  color: var(--muted-foreground);
}
</style>
