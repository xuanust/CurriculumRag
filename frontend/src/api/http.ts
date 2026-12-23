import type { ApiErrorEnvelope } from '@/types/api'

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

const ACCESS_TOKEN_KEY = 'crag_access_token'
const REMEMBER_KEY = 'crag_remember_me'

export function getStoredAccessToken(): string {
  return localStorage.getItem(ACCESS_TOKEN_KEY) || sessionStorage.getItem(ACCESS_TOKEN_KEY) || ''
}

export function isRememberMeEnabled(): boolean {
  return localStorage.getItem(REMEMBER_KEY) === 'true'
}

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

export function clearStoredAccessToken(): void {
  localStorage.removeItem(ACCESS_TOKEN_KEY)
  sessionStorage.removeItem(ACCESS_TOKEN_KEY)
}

type UnauthorizedHandler = (code: string, message: string) => void
type ForbiddenHandler = (message: string) => void

let unauthorizedHandler: UnauthorizedHandler | null = null
let forbiddenHandler: ForbiddenHandler | null = null

export function registerUnauthorizedHandler(fn: UnauthorizedHandler): void {
  unauthorizedHandler = fn
}

export function registerForbiddenHandler(fn: ForbiddenHandler): void {
  forbiddenHandler = fn
}

export function notifyUnauthorized(code: string, message: string): void {
  if (unauthorizedHandler) {
    unauthorizedHandler(code, message)
  }
}

export interface FetchOptions extends Omit<RequestInit, 'body'> {
  body?: unknown
  skipUnauthorizedHandler?: boolean
}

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
      // non-JSON response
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
