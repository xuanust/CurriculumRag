/**
 * 前端路由配置与全局权限守卫
 * - 职责：声明公开认证页、学生前台与管理后台全部路由，并通过 `beforeEach` 守卫完成登录态初始化、未登录跳转与角色鉴权（user / admin / super_admin）。
 * - 上下游依赖：被 `main.ts` 挂载；依赖 `stores/auth.ts` 与 `types/api.ts` 中的 `UserRole`，按需懒加载 `views/*.vue`。
 */
import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import type { UserRole } from '@/types/api'

/** 扩展 Vue Router 元信息字段，支持标题、公开访问、顶栏显隐与角色控制 */
declare module 'vue-router' {
  interface RouteMeta {
    title?: string
    public?: boolean
    hideHeader?: boolean
    requiresAuth?: boolean
    admin?: boolean
    roles?: UserRole[]
  }
}

/** 全局路由表：按公开认证、学生前台、管理员后台、主管理员专属四层划分 */
const routes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: 'login',
    component: () => import('@/views/LoginView.vue'),
    meta: { title: '登录', public: true, hideHeader: true },
  },
  {
    path: '/register',
    name: 'register',
    component: () => import('@/views/RegisterView.vue'),
    meta: { title: '注册账号', public: true, hideHeader: true },
  },
  {
    path: '/',
    name: 'chat',
    component: () => import('@/views/ChatView.vue'),
    meta: { title: '智能问答', requiresAuth: true },
  },
  {
    path: '/credit',
    name: 'credit',
    component: () => import('@/views/CreditView.vue'),
    meta: { title: '学分归集分析', requiresAuth: true },
  },
  {
    path: '/admin',
    redirect: '/admin/documents',
  },
  {
    path: '/admin/documents',
    name: 'admin-documents',
    component: () => import('@/views/AdminDocumentsView.vue'),
    meta: { title: '文档管理', requiresAuth: true, admin: true, roles: ['admin', 'super_admin'] },
  },
  {
    path: '/admin/documents/:id',
    name: 'admin-document-detail',
    component: () => import('@/views/AdminDocumentDetailView.vue'),
    meta: {
      title: '解析预览与在线表格编辑器',
      requiresAuth: true,
      admin: true,
      roles: ['admin', 'super_admin'],
    },
  },
  {
    path: '/admin/baselines',
    name: 'admin-baselines',
    component: () => import('@/views/AdminBaselinesView.vue'),
    meta: {
      title: '要求学分基线管理',
      requiresAuth: true,
      admin: true,
      roles: ['admin', 'super_admin'],
    },
  },
  {
    path: '/admin/index',
    name: 'admin-index',
    component: () => import('@/views/AdminIndexView.vue'),
    meta: {
      title: '索引状态与重建',
      requiresAuth: true,
      admin: true,
      roles: ['admin', 'super_admin'],
    },
  },
  {
    path: '/admin/eval',
    name: 'admin-eval',
    component: () => import('@/views/AdminEvalView.vue'),
    meta: {
      title: '评测发起与报告',
      requiresAuth: true,
      admin: true,
      roles: ['admin', 'super_admin'],
    },
  },
  {
    path: '/admin/users',
    name: 'admin-users',
    component: () => import('@/views/AdminUsersView.vue'),
    meta: {
      title: '用户与密钥管理',
      requiresAuth: true,
      admin: true,
      roles: ['super_admin'],
    },
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

/**
 * 前置路由守卫：
 * 1. 首次进入时异步恢复登录态（调用 `/api/auth/me`）；
 * 2. 已登录访问公开页时重定向至角色默认首页；
 * 3. 未登录访问受保护页时跳转登录页并保留 `redirect`；
 * 4. 按 `meta.roles` 拦截越权访问。
 */
router.beforeEach(async (to) => {
  const authStore = useAuthStore()
  if (!authStore.initialized) {
    await authStore.initAuth()
  }

  if (to.meta.public) {
    if (authStore.isLoggedIn) {
      return authStore.defaultHomePath
    }
    return true
  }

  if (!authStore.isLoggedIn) {
    return {
      path: '/login',
      query: to.fullPath && to.fullPath !== '/' ? { redirect: to.fullPath } : undefined,
    }
  }

  const allowedRoles = to.meta.roles
  if (Array.isArray(allowedRoles) && authStore.user && !allowedRoles.includes(authStore.user.role)) {
    const isSuperOnly = allowedRoles.length === 1 && allowedRoles[0] === 'super_admin'
    if (isSuperOnly) {
      ElMessage.warning('仅主管理员可访问用户与密钥管理')
      return authStore.isAdmin ? '/admin/documents' : '/'
    }
    ElMessage.warning('无管理员权限，已返回学生端')
    return '/'
  }

  return true
})

/** 后置守卫：根据路由元信息同步浏览器文档标题 */
router.afterEach((to) => {
  const title = to.meta?.title ? `${String(to.meta.title)} - 课程培养方案 RAG` : '课程培养方案 RAG'
  document.title = title
})

export default router
