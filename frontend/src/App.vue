<template>
  <div class="app-shell">
    <AppHeader v-if="!route.meta.hideHeader" />
    <main class="app-main">
      <router-view v-slot="{ Component, route: current }">
        <Transition name="page">
          <component :is="Component" :key="current.path" />
        </Transition>
      </router-view>
    </main>
  </div>
</template>

<script setup lang="ts">
import { watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { registerForbiddenHandler, registerUnauthorizedHandler } from '@/api/http'
import AppHeader from '@/components/AppHeader.vue'
import { useAdminStore } from '@/stores/admin'
import { useAuthStore } from '@/stores/auth'
import { useStudentStore } from '@/stores/student'

const route = useRoute()
const router = useRouter()
const adminStore = useAdminStore()
const authStore = useAuthStore()
const studentStore = useStudentStore()

registerUnauthorizedHandler((_code, message) => {
  const wasLoggedIn = authStore.isLoggedIn
  authStore.clearLocalAuth()
  if (wasLoggedIn) {
    ElMessage.warning(message || '登录状态已失效，请重新登录')
  }
  const current = router.currentRoute.value
  if (current.path !== '/login' && current.path !== '/register') {
    router.replace({
      path: '/login',
      query: current.fullPath && current.fullPath !== '/' ? { redirect: current.fullPath } : undefined,
    })
  }
})

registerForbiddenHandler((message) => {
  ElMessage.error(message || '无权限执行此操作')
})

watch(
  [() => authStore.user?.id, () => authStore.isAdmin],
  ([uid, isAdmin]) => {
    if (uid && authStore.user) {
      if (isAdmin) {
        adminStore.fetchHealth()
      } else {
        adminStore.setDebugMode(false)
      }
      studentStore.bindToUser(authStore.user)
    } else {
      studentStore.resetInMemoryState()
    }
  },
  { immediate: true },
)
</script>
