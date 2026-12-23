import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'

const routes: RouteRecordRaw[] = [
  {
    path: '/',
    name: 'chat',
    component: () => import('@/views/ChatView.vue'),
    meta: { title: '智能问答' },
  },
  {
    path: '/credit',
    name: 'credit',
    component: () => import('@/views/CreditView.vue'),
    meta: { title: '学分归集分析' },
  },
  {
    path: '/admin',
    redirect: '/admin/documents',
  },
  {
    path: '/admin/documents',
    name: 'admin-documents',
    component: () => import('@/views/AdminDocumentsView.vue'),
    meta: { title: '文档管理', admin: true },
  },
  {
    path: '/admin/documents/:id',
    name: 'admin-document-detail',
    component: () => import('@/views/AdminDocumentDetailView.vue'),
    meta: { title: '解析预览与在线表格编辑器', admin: true },
  },
  {
    path: '/admin/baselines',
    name: 'admin-baselines',
    component: () => import('@/views/AdminBaselinesView.vue'),
    meta: { title: '要求学分基线管理', admin: true },
  },
  {
    path: '/admin/index',
    name: 'admin-index',
    component: () => import('@/views/AdminIndexView.vue'),
    meta: { title: '索引状态与重建', admin: true },
  },
  {
    path: '/admin/eval',
    name: 'admin-eval',
    component: () => import('@/views/AdminEvalView.vue'),
    meta: { title: '评测发起与报告', admin: true },
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.afterEach((to) => {
  const title = to.meta?.title ? `${String(to.meta.title)} - 课程培养方案 RAG` : '课程培养方案 RAG'
  document.title = title
})

export default router
