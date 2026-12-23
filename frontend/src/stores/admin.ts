import { defineStore } from 'pinia'
import { ref } from 'vue'
import { apiFetch } from '@/api/http'
import type { DepsHealthResponse, HealthResponse, TaskStatusResponse } from '@/types/api'

const DEBUG_KEY = 'crag_debug_mode'

export const useAdminStore = defineStore('admin', () => {
  const debugMode = ref<boolean>(localStorage.getItem(DEBUG_KEY) === 'true')

  const health = ref<HealthResponse | null>(null)
  const depsHealth = ref<DepsHealthResponse | null>(null)
  const healthLoading = ref<boolean>(false)
  const depsLoading = ref<boolean>(false)

  function setDebugMode(enabled: boolean) {
    debugMode.value = enabled
    localStorage.setItem(DEBUG_KEY, String(enabled))
  }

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

  async function fetchDepsHealth(force = false) {
    depsLoading.value = true
    try {
      const qs = force ? '?force=true' : ''
      depsHealth.value = await apiFetch<DepsHealthResponse>(`/api/health/deps${qs}`)
    } finally {
      depsLoading.value = false
    }
  }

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
