<!--
  应用根组件
  职责：承载全局布局骨架（顶部导航栏 + 路由视图容器），并集中注册全局 401/403 拦截处理器及账号切换时的 Store 联动逻辑。
  上下游依赖：依赖 `components/AppHeader.vue`、`api/http.ts` 以及 `stores/auth.ts`、`stores/admin.ts`、`stores/student.ts`。
-->
<template>
  <!-- 全局壳容器：顶部导航（公开认证页隐藏）+ 主内容滚动区 -->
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

// 注册全局 401 未授权回调：清理本地登录态并跳转至登录页（携带原路径用于登录后回跳）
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

// 注册全局 403 无权限回调：统一弹出错误提示
registerForbiddenHandler((message) => {
  ElMessage.error(message || '无权限执行此操作')
})

// 监听登录用户与管理员身份变化：管理员拉取健康状态，普通用户关闭调试模式；按用户绑定或重置学生端内存态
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
