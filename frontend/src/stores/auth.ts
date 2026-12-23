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

const FALLBACK_MAJORS = [
  '软件工程',
  '网络空间安全',
  '新闻学',
  '广播电视学',
  '广告学',
  '播音与主持艺术',
]

export const useAuthStore = defineStore('auth', () => {
  const accessToken = ref<string>(getStoredAccessToken())
  const user = ref<UserProfile | null>(null)
  const availableMajors = ref<string[]>([...FALLBACK_MAJORS])
  const initialized = ref<boolean>(false)
  const loading = ref<boolean>(false)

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

  function applyAuth(res: AuthResponse, rememberMe: boolean) {
    setStoredAccessToken(res.access_token, rememberMe)
    accessToken.value = res.access_token
    user.value = res.user
    initialized.value = true
  }

  function clearLocalAuth() {
    clearStoredAccessToken()
    accessToken.value = ''
    user.value = null
    const adminStore = useAdminStore()
    adminStore.setDebugMode(false)
  }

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
      // ignore non-fatal refresh error
    }
  }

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

  async function logout(callServer = true): Promise<void> {
    if (callServer && accessToken.value) {
      try {
        await apiFetch('/api/auth/logout', {
          method: 'POST',
          skipUnauthorizedHandler: true,
        })
      } catch {
        // ignore server logout failure when clearing local session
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
