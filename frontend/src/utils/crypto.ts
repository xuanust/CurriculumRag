/**
 * 前端 RSA-OAEP-SHA256 传输加密工具
 * - 职责：获取并缓存后端 SPKI 公钥，基于 Web Crypto API 对敏感字段（密码、管理员注册密钥）加密为 Base64，并在 `AUTH_KEY_EXPIRED` 时自动刷新公钥重试一次。
 * - 关联接口：`GET /api/auth/public-key`。
 * - 上下游依赖：依赖 `api/http.ts` 与 `types/api.ts`；供 `stores/auth.ts` 与 `views/AdminUsersView.vue` 调用。
 */
import { ApiError, apiFetch } from '@/api/http'
import type { PublicKeyResponse } from '@/types/api'

/** 内存缓存的公钥对象及其标识 ID */
interface CachedPublicKey {
  keyId: string
  cryptoKey: CryptoKey
}

let cachedKey: CachedPublicKey | null = null

/** 将 PEM 格式 SPKI 公钥字符串解码为二进制 ArrayBuffer */
function pemToArrayBuffer(pem: string): ArrayBuffer {
  const b64 = pem
    .replace(/-----BEGIN PUBLIC KEY-----/g, '')
    .replace(/-----END PUBLIC KEY-----/g, '')
    .replace(/\s+/g, '')
  const binary = atob(b64)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i)
  }
  return bytes.buffer
}

/** 将加密后的字节缓冲编码为 Base64 字符串 */
function arrayBufferToBase64(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf)
  let binary = ''
  for (let i = 0; i < bytes.byteLength; i += 1) {
    binary += String.fromCharCode(bytes[i])
  }
  return btoa(binary)
}

/** 获取并导入后端 RSA-OAEP-SHA256 公钥（默认复用内存缓存） */
export async function fetchPublicKey(forceRefresh = false): Promise<CachedPublicKey> {
  if (!window.crypto?.subtle) {
    throw new Error(
      '当前浏览器访问环境不支持 Web Crypto 加密，请使用 localhost / 127.0.0.1 或 HTTPS 访问',
    )
  }
  if (cachedKey && !forceRefresh) {
    return cachedKey
  }
  const resp = await apiFetch<PublicKeyResponse>('/api/auth/public-key', {
    skipUnauthorizedHandler: true,
  })
  const cryptoKey = await window.crypto.subtle.importKey(
    'spki',
    pemToArrayBuffer(resp.public_key_pem),
    { name: 'RSA-OAEP', hash: 'SHA-256' },
    false,
    ['encrypt'],
  )
  cachedKey = { keyId: resp.key_id, cryptoKey }
  return cachedKey
}

/** 使用后端公钥批量加密指定明文字段字典 */
export async function encryptFields(
  fields: Record<string, string>,
  forceRefresh = false,
): Promise<{ keyId: string; encrypted: Record<string, string> }> {
  const { keyId, cryptoKey } = await fetchPublicKey(forceRefresh)
  const encoder = new TextEncoder()
  const encrypted: Record<string, string> = {}
  for (const [k, v] of Object.entries(fields)) {
    const cipher = await window.crypto.subtle.encrypt(
      { name: 'RSA-OAEP' },
      cryptoKey,
      encoder.encode(v),
    )
    encrypted[k] = arrayBufferToBase64(cipher)
  }
  return { keyId, encrypted }
}

/** 执行带加密载荷的请求；若后端返回公钥过期（AUTH_KEY_EXPIRED）则强刷公钥并自动重试一次 */
export async function withEncryptedPayload<T>(
  fields: Record<string, string>,
  submitFn: (keyId: string, encrypted: Record<string, string>) => Promise<T>,
): Promise<T> {
  const first = await encryptFields(fields, false)
  try {
    return await submitFn(first.keyId, first.encrypted)
  } catch (err) {
    if (err instanceof ApiError && err.code === 'AUTH_KEY_EXPIRED') {
      const refreshed = await encryptFields(fields, true)
      return await submitFn(refreshed.keyId, refreshed.encrypted)
    }
    throw err
  }
}
