import { ApiError, apiFetch } from '@/api/http'
import type { PublicKeyResponse } from '@/types/api'

interface CachedPublicKey {
  keyId: string
  cryptoKey: CryptoKey
}

let cachedKey: CachedPublicKey | null = null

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

function arrayBufferToBase64(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf)
  let binary = ''
  for (let i = 0; i < bytes.byteLength; i += 1) {
    binary += String.fromCharCode(bytes[i])
  }
  return btoa(binary)
}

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
