/**
 * 统一 HTTP 请求封装与登录令牌存储工具
 * - 职责：管理 Access Token 的持久化（支持「记住登录」切换 localStorage/sessionStorage），自动注入 Bearer 鉴权头，统一解析错误信封并分发 401/403 全局回调。
 * - 上下游依赖：依赖 `types/api.ts` 中的 `ApiErrorEnvelope`；由 `App.vue` 注册 401/403 处理函数，供 `api/sse.ts`、各 Store 及视图调用。
 */
import type { ApiErrorEnvelope } from '@/types/api'

/** 标准化 API 异常类，携带 HTTP 状态码、业务错误码、详情及链路追踪 ID */
export class ApiError extends Error {
  status: number
  code: string
  detail?: Record<string, unknown>
  traceId?: string

  constructor(
    status: number,
    code: string,
    message: string,
    detail?: Record<string, unknown>,
    traceId?: string,
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.detail = detail
    this.traceId = traceId
  }
}

// Token 与「记住我」偏好在浏览器存储中的键名
const ACCESS_TOKEN_KEY = 'crag_access_token'
const REMEMBER_KEY = 'crag_remember_me'

/** 读取当前有效的 Access Token（优先 localStorage，其次 sessionStorage） */
export function getStoredAccessToken(): string {
  return localStorage.getItem(ACCESS_TOKEN_KEY) || sessionStorage.getItem(ACCESS_TOKEN_KEY) || ''
}

/** 查询当前是否勾选了「记住登录」 */
export function isRememberMeEnabled(): boolean {
  return localStorage.getItem(REMEMBER_KEY) === 'true'
}

/** 保存 Access Token：勾选记住登录时写入 localStorage，否则仅在当前会话有效 */
export function setStoredAccessToken(token: string, rememberMe = false): void {
  localStorage.removeItem(ACCESS_TOKEN_KEY)
  sessionStorage.removeItem(ACCESS_TOKEN_KEY)
  const clean = token.trim()
  if (clean) {
    if (rememberMe) {
      localStorage.setItem(ACCESS_TOKEN_KEY, clean)
    } else {
      sessionStorage.setItem(ACCESS_TOKEN_KEY, clean)
    }
    localStorage.setItem(REMEMBER_KEY, String(rememberMe))
  } else {
    localStorage.removeItem(REMEMBER_KEY)
  }
}

/** 同时清除两个存储中的 Access Token */
export function clearStoredAccessToken(): void {
  localStorage.removeItem(ACCESS_TOKEN_KEY)
  sessionStorage.removeItem(ACCESS_TOKEN_KEY)
}

type UnauthorizedHandler = (code: string, message: string) => void
type ForbiddenHandler = (message: string) => void

let unauthorizedHandler: UnauthorizedHandler | null = null
let forbiddenHandler: ForbiddenHandler | null = null

/** 注册全局 401 未授权处理器（通常由 `App.vue` 注入） */
export function registerUnauthorizedHandler(fn: UnauthorizedHandler): void {
  unauthorizedHandler = fn
}

/** 注册全局 403 越权处理器（通常由 `App.vue` 注入） */
export function registerForbiddenHandler(fn: ForbiddenHandler): void {
  forbiddenHandler = fn
}

/** 主动触发已注册的 401 处理器（供 SSE 等非 apiFetch 请求复用） */
export function notifyUnauthorized(code: string, message: string): void {
  if (unauthorizedHandler) {
    unauthorizedHandler(code, message)
  }
}

/** `apiFetch` 请求配置项，支持直接传入对象 body（自动 JSON 序列化）或 FormData */
export interface FetchOptions extends Omit<RequestInit, 'body'> {
  body?: unknown
  skipUnauthorizedHandler?: boolean
}

/**
 * 发起带 Bearer 令牌与统一错误处理的 REST 请求
 * - 401 时除登录/注册提交与 `INVALID_OLD_PASSWORD` 外触发全局登出跳转
 * - 403 时触发全局无权限提示
 * - 204 无内容响应直接返回 `undefined`
 */
export async function apiFetch<T>(path: string, options: FetchOptions = {}): Promise<T> {
  const headers = new Headers(options.headers || {})
  const token = getStoredAccessToken()
  if (token && !headers.has('Authorization')) {
    headers.set('Authorization', `Bearer ${token}`)
  }

  let bodyToSend: BodyInit | undefined
  if (options.body instanceof FormData) {
    bodyToSend = options.body
  } else if (options.body !== undefined) {
    if (!headers.has('Content-Type')) {
      headers.set('Content-Type', 'application/json')
    }
    bodyToSend = JSON.stringify(options.body)
  }

  const resp = await fetch(path, {
    ...options,
    headers,
    body: bodyToSend,
  })

  if (!resp.ok) {
    let code = `HTTP_${resp.status}`
    let message = resp.statusText || '请求失败'
    let detail: Record<string, unknown> | undefined
    let traceId: string | undefined
    try {
      const payload = (await resp.json()) as Partial<ApiErrorEnvelope> & { detail?: string }
      if (payload?.error) {
        code = payload.error.code || code
        message = payload.error.message || message
        detail = payload.error.detail
        traceId = payload.error.trace_id
      } else if (typeof payload?.detail === 'string') {
        message = payload.detail
      }
    } catch {
      // 非 JSON 错误响应，沿用 HTTP 状态码与状态文本兜底
    }

    const isAuthSubmit = path.startsWith('/api/auth/login') || path.startsWith('/api/auth/register')
    if (
      resp.status === 401 &&
      !options.skipUnauthorizedHandler &&
      !isAuthSubmit &&
      code !== 'INVALID_OLD_PASSWORD'
    ) {
      notifyUnauthorized(code, message)
    } else if (resp.status === 403 && forbiddenHandler && !isAuthSubmit) {
      forbiddenHandler(message)
    }

    throw new ApiError(resp.status, code, message, detail, traceId)
  }

  if (resp.status === 204) {
    return undefined as T
  }
  return (await resp.json()) as T
}
