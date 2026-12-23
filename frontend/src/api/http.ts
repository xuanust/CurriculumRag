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

const ADMIN_TOKEN_KEY = 'crag_admin_token'

export function getStoredAdminToken(): string {
  return sessionStorage.getItem(ADMIN_TOKEN_KEY) || ''
}

export function setStoredAdminToken(token: string): void {
  const clean = token.trim()
  if (clean) {
    sessionStorage.setItem(ADMIN_TOKEN_KEY, clean)
  } else {
    sessionStorage.removeItem(ADMIN_TOKEN_KEY)
  }
}

let unauthorizedHandler: (() => void) | null = null

export function registerUnauthorizedHandler(fn: () => void): void {
  unauthorizedHandler = fn
}

export interface FetchOptions extends Omit<RequestInit, 'body'> {
  body?: unknown
}

export async function apiFetch<T>(path: string, options: FetchOptions = {}): Promise<T> {
  const headers = new Headers(options.headers || {})
  const token = getStoredAdminToken()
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
    if (resp.status === 401 && unauthorizedHandler) {
      unauthorizedHandler()
    }
    throw new ApiError(resp.status, code, message, detail, traceId)
  }

  if (resp.status === 204) {
    return undefined as T
  }
  return (await resp.json()) as T
}
