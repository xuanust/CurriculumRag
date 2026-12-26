/**
 * 管理端与调试状态 Store（Pinia）
 * - 职责：维护调试校验透视开关（持久化至 localStorage）、本地健康状态与外部模型依赖探活结果，并提供异步任务状态轮询工具。
 * - 关联接口：`/api/health`、`/api/health/deps`、`/api/admin/tasks/{taskId}`。
 * - 上下游依赖：依赖 `api/http.ts` 与 `types/api.ts`；被 `App.vue`、`AppHeader.vue`、`ChatView.vue`、`AdminDocumentsView.vue`、`AdminDocumentDetailView.vue`、`AdminIndexView.vue`、`LoginView.vue`、`RegisterView.vue` 等使用。
 */
import { defineStore } from 'pinia'
import { ref } from 'vue'
import { apiFetch } from '@/api/http'
import type { DepsHealthResponse, HealthResponse, TaskStatusResponse } from '@/types/api'

const DEBUG_KEY = 'crag_debug_mode'

/** 管理端全局状态与任务轮询 Store */
export const useAdminStore = defineStore('admin', () => {
  /** 是否在问答界面默认展开查询改写与断言校验明细 */
  const debugMode = ref<boolean>(localStorage.getItem(DEBUG_KEY) === 'true')

  const health = ref<HealthResponse | null>(null)
  const depsHealth = ref<DepsHealthResponse | null>(null)
  const healthLoading = ref<boolean>(false)
  const depsLoading = ref<boolean>(false)

  /** 切换调试校验透视开关并同步到本地存储 */
  function setDebugMode(enabled: boolean) {
    debugMode.value = enabled
    localStorage.setItem(DEBUG_KEY, String(enabled))
  }

  /** 拉取本地服务健康状态（在线文档数、切片嵌入进度、语料指纹） */
  async function fetchHealth() {
    healthLoading.value = true
    try {
      health.value = await apiFetch<HealthResponse>('/api/health')
    } catch {
      health.value = null
    } finally {
      healthLoading.value = false
    }
  }

  /** 探测外部模型依赖（DeepSeek / Embedding / Rerank）可达性与延迟 */
  async function fetchDepsHealth(force = false) {
    depsLoading.value = true
    try {
      const qs = force ? '?force=true' : ''
      depsHealth.value = await apiFetch<DepsHealthResponse>(`/api/health/deps${qs}`)
    } finally {
      depsLoading.value = false
    }
  }

  /** 轮询后端异步任务（解析 / 索引重建）直至 succeeded 或 failed */
  async function pollTask(
    taskId: string,
    onTick?: (task: TaskStatusResponse) => void,
    intervalMs = 900,
  ): Promise<TaskStatusResponse> {
    while (true) {
      const task = await apiFetch<TaskStatusResponse>(`/api/admin/tasks/${taskId}`)
      onTick?.(task)
      if (task.status === 'succeeded' || task.status === 'failed') {
        return task
      }
      await new Promise((resolve) => setTimeout(resolve, intervalMs))
    }
  }

  return {
    debugMode,
    health,
    depsHealth,
    healthLoading,
    depsLoading,
    setDebugMode,
    fetchHealth,
    fetchDepsHealth,
    pollTask,
  }
})
