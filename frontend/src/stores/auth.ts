/**
 * 用户认证与权限状态 Store（Pinia）
 * - 职责：管理登录令牌、当前用户资料、角色计算属性、可选专业列表，并封装 RSA-OAEP 加密登录、注册、改密、资料更新与登出流程。
 * - 关联接口：`/api/auth/me`、`/api/auth/login`、`/api/auth/register`、`/api/auth/profile`、`/api/auth/change-password`、`/api/auth/logout`。
 * - 上下游依赖：依赖 `api/http.ts`、`utils/crypto.ts`、`stores/admin.ts`；供路由守卫、顶栏、登录/注册页及个人中心弹窗调用。
 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import {
  apiFetch,
  clearStoredAccessToken,
  getStoredAccessToken,
  isRememberMeEnabled,
  setStoredAccessToken,
} from '@/api/http'
import { useAdminStore } from '@/stores/admin'
import type { AuthResponse, MeResponse, UserProfile } from '@/types/api'
import { withEncryptedPayload } from '@/utils/crypto'

// 接口不可用或未返回专业列表时的兜底专业选项
const FALLBACK_MAJORS = [
  '软件工程',
  '网络空间安全',
  '新闻学',
  '广播电视学',
  '广告学',
  '播音与主持艺术',
]

/** 全局认证与角色状态 Store */
export const useAuthStore = defineStore('auth', () => {
  const accessToken = ref<string>(getStoredAccessToken())
  const user = ref<UserProfile | null>(null)
  const availableMajors = ref<string[]>([...FALLBACK_MAJORS])
  const initialized = ref<boolean>(false)
  const loading = ref<boolean>(false)

  /** 角色与登录态派生属性 */
  const isLoggedIn = computed(() => Boolean(accessToken.value && user.value))
  const isAdmin = computed(
    () => user.value?.role === 'admin' || user.value?.role === 'super_admin',
  )
  const isSuperAdmin = computed(() => user.value?.role === 'super_admin')
  const roleLabel = computed(() => {
    if (user.value?.role === 'super_admin') return '主管理员'
    if (user.value?.role === 'admin') return '管理员'
    return '普通用户'
  })
  const defaultHomePath = computed(() => (isAdmin.value ? '/admin/documents' : '/'))

  /** 应用认证响应结果并持久化令牌 */
  function applyAuth(res: AuthResponse, rememberMe: boolean) {
    setStoredAccessToken(res.access_token, rememberMe)
    accessToken.value = res.access_token
    user.value = res.user
    initialized.value = true
  }

  /** 清空本地登录态与令牌，并关闭调试透视开关 */
  function clearLocalAuth() {
    clearStoredAccessToken()
    accessToken.value = ''
    user.value = null
    const adminStore = useAdminStore()
    adminStore.setDebugMode(false)
  }

  /** 通过 `/api/auth/me` 静默刷新用户资料与可选专业列表 */
  async function refreshAvailableMajors() {
    if (!accessToken.value) return
    try {
      const me = await apiFetch<MeResponse>('/api/auth/me', {
        skipUnauthorizedHandler: true,
      })
      if (me.available_majors?.length) {
        availableMajors.value = me.available_majors
      }
      user.value = me.user
    } catch {
      // 忽略非致命的专业列表刷新失败
    }
  }

  /** 启动或路由守卫阶段校验本地令牌并初始化用户会话 */
  async function initAuth(force = false): Promise<boolean> {
    if (initialized.value && !force) {
      return isLoggedIn.value
    }
    const token = getStoredAccessToken()
    accessToken.value = token
    if (!token) {
      user.value = null
      initialized.value = true
      return false
    }
    try {
      const me = await apiFetch<MeResponse>('/api/auth/me', {
        skipUnauthorizedHandler: true,
      })
      user.value = me.user
      if (me.available_majors?.length) {
        availableMajors.value = me.available_majors
      }
      initialized.value = true
      return true
    } catch {
      clearLocalAuth()
      initialized.value = true
      return false
    }
  }

  /** 密码经 RSA-OAEP 加密后提交登录，成功后刷新可选专业列表 */
  async function login(params: {
    username: string
    password: string
    rememberMe: boolean
  }): Promise<AuthResponse> {
    loading.value = true
    try {
      const res = await withEncryptedPayload(
        { password: params.password },
        async (keyId, encrypted) =>
          apiFetch<AuthResponse>('/api/auth/login', {
            method: 'POST',
            body: {
              username: params.username.trim(),
              encrypted_password: encrypted.password,
              key_id: keyId,
              remember_me: params.rememberMe,
            },
          }),
      )
      applyAuth(res, params.rememberMe)
      await refreshAvailableMajors()
      return res
    } finally {
      loading.value = false
    }
  }

  /** 注册普通用户或管理员（密码及管理员注册密钥均经 RSA-OAEP 加密提交） */
  async function register(params: {
    username: string
    password: string
    role: 'user' | 'admin'
    displayName?: string
    defaultMajor?: string
    defaultEnrollmentYm?: string
    adminKey?: string
    rememberMe: boolean
  }): Promise<AuthResponse> {
    loading.value = true
    try {
      const fields: Record<string, string> = { password: params.password }
      if (params.role === 'admin' && params.adminKey) {
        fields.adminKey = params.adminKey
      }
      const res = await withEncryptedPayload(fields, async (keyId, encrypted) =>
        apiFetch<AuthResponse>('/api/auth/register', {
          method: 'POST',
          body: {
            username: params.username.trim(),
            encrypted_password: encrypted.password,
            key_id: keyId,
            role: params.role,
            display_name: params.displayName?.trim() || null,
            default_major: params.role === 'user' ? params.defaultMajor || null : null,
            default_enrollment_ym:
              params.role === 'user' ? params.defaultEnrollmentYm || null : null,
            encrypted_admin_key:
              params.role === 'admin' ? encrypted.adminKey || null : null,
            remember_me: params.rememberMe,
          },
        }),
      )
      applyAuth(res, params.rememberMe)
      await refreshAvailableMajors()
      return res
    } finally {
      loading.value = false
    }
  }

  /** 更新当前用户昵称及默认专业/入学年月 */
  async function updateProfile(payload: {
    display_name?: string | null
    default_major?: string | null
    default_enrollment_ym?: string | null
  }): Promise<UserProfile> {
    const updated = await apiFetch<UserProfile>('/api/auth/profile', {
      method: 'PUT',
      body: payload,
    })
    user.value = updated
    return updated
  }

  /** 使用 RSA-OAEP 加密提交旧/新密码并刷新登录令牌 */
  async function changePassword(
    oldPassword: string,
    newPassword: string,
  ): Promise<AuthResponse> {
    const rememberMe = isRememberMeEnabled()
    const res = await withEncryptedPayload(
      { oldPassword, newPassword },
      async (keyId, encrypted) =>
        apiFetch<AuthResponse>('/api/auth/change-password', {
          method: 'POST',
          body: {
            encrypted_old_password: encrypted.oldPassword,
            encrypted_new_password: encrypted.newPassword,
            key_id: keyId,
            remember_me: rememberMe,
          },
        }),
    )
    applyAuth(res, rememberMe)
    return res
  }

  /** 退出登录：可选通知服务端吊销令牌，并清理本地状态 */
  async function logout(callServer = true): Promise<void> {
    if (callServer && accessToken.value) {
      try {
        await apiFetch('/api/auth/logout', {
          method: 'POST',
          skipUnauthorizedHandler: true,
        })
      } catch {
        // 即使服务端登出失败也继续清理本地登录态
      }
    }
    clearLocalAuth()
  }

  return {
    accessToken,
    user,
    availableMajors,
    initialized,
    loading,
    isLoggedIn,
    isAdmin,
    isSuperAdmin,
    roleLabel,
    defaultHomePath,
    applyAuth,
    clearLocalAuth,
    refreshAvailableMajors,
    initAuth,
    login,
    register,
    updateProfile,
    changePassword,
    logout,
  }
})
