/**
 * 前端 RSA-OAEP-SHA256 传输加密工具（支持 HTTPS 原生 Web Crypto 与 HTTP 公网 IP 纯 JS 兜底）
 * - 职责：获取并缓存后端 SPKI 公钥，对敏感字段（密码、管理员注册密钥）执行 RSA-OAEP-SHA256 加密为 Base64，并在 `AUTH_KEY_EXPIRED` 时自动强刷公钥重试一次。
 * - 安全说明：在 HTTPS / localhost / 127.0.0.1 下优先使用浏览器原生 `window.crypto.subtle`；在裸 `http://<公网IP>` 下自动降级为符合 RFC 8017 的纯 TypeScript 实现（随机数仍取自 `crypto.getRandomValues`）。
 * - 关联接口：`GET /api/auth/public-key`。
 * - 上下游依赖：依赖 `api/http.ts` 与 `types/api.ts`；供 `stores/auth.ts` 与 `views/AdminUsersView.vue` 调用。
 */
import { ApiError, apiFetch } from '@/api/http'
import type { PublicKeyResponse } from '@/types/api'

/** 解析后的 RSA 公钥参数（模数 n、公钥指数 e 与模数字节长度 k） */
export interface RsaPublicParams {
  n: bigint
  e: bigint
  k: number
}

/** 内存缓存的公钥对象及其标识 ID */
interface CachedPublicKey {
  keyId: string
  cryptoKey: CryptoKey | null
  rsaPub: RsaPublicParams | null
}

let cachedKey: CachedPublicKey | null = null

// FIPS 180-4 标准 SHA-256 64 轮常量与初始哈希向量
const SHA256_K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
])

function rotr(x: number, n: number): number {
  return (x >>> n) | (x << (32 - n))
}

/** 纯 JS 实现 SHA-256（供非 HTTPS 环境下 RFC 8017 OAEP 兜底使用） */
function sha256(data: Uint8Array): Uint8Array {
  const len = data.length
  const bitLenHi = Math.floor((len * 8) / 0x100000000)
  const bitLenLo = (len * 8) >>> 0
  const padLen = ((56 - ((len + 1) % 64)) + 64) % 64
  const totalLen = len + 1 + padLen + 8
  const padded = new Uint8Array(totalLen)
  padded.set(data, 0)
  padded[len] = 0x80
  const dv = new DataView(padded.buffer)
  dv.setUint32(totalLen - 8, bitLenHi, false)
  dv.setUint32(totalLen - 4, bitLenLo, false)

  let h0 = 0x6a09e667
  let h1 = 0xbb67ae85
  let h2 = 0x3c6ef372
  let h3 = 0xa54ff53a
  let h4 = 0x510e527f
  let h5 = 0x9b05688c
  let h6 = 0x1f83d9ab
  let h7 = 0x5be0cd19
  const w = new Uint32Array(64)

  for (let offset = 0; offset < totalLen; offset += 64) {
    for (let i = 0; i < 16; i += 1) {
      w[i] = dv.getUint32(offset + i * 4, false)
    }
    for (let i = 16; i < 64; i += 1) {
      const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3)
      const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10)
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0
    }
    let a = h0
    let b = h1
    let c = h2
    let d = h3
    let e = h4
    let f = h5
    let g = h6
    let h = h7
    for (let i = 0; i < 64; i += 1) {
      const S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)
      const ch = (e & f) ^ (~e & g)
      const temp1 = (h + S1 + ch + SHA256_K[i] + w[i]) >>> 0
      const S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)
      const maj = (a & b) ^ (a & c) ^ (b & c)
      const temp2 = (S0 + maj) >>> 0
      h = g
      g = f
      f = e
      e = (d + temp1) >>> 0
      d = c
      c = b
      b = a
      a = (temp1 + temp2) >>> 0
    }
    h0 = (h0 + a) >>> 0
    h1 = (h1 + b) >>> 0
    h2 = (h2 + c) >>> 0
    h3 = (h3 + d) >>> 0
    h4 = (h4 + e) >>> 0
    h5 = (h5 + f) >>> 0
    h6 = (h6 + g) >>> 0
    h7 = (h7 + h) >>> 0
  }

  const out = new Uint8Array(32)
  const outDv = new DataView(out.buffer)
  outDv.setUint32(0, h0, false)
  outDv.setUint32(4, h1, false)
  outDv.setUint32(8, h2, false)
  outDv.setUint32(12, h3, false)
  outDv.setUint32(16, h4, false)
  outDv.setUint32(20, h5, false)
  outDv.setUint32(24, h6, false)
  outDv.setUint32(28, h7, false)
  return out
}

/** RFC 8017 掩码生成函数 MGF1-SHA256 */
function mgf1Sha256(seed: Uint8Array, maskLen: number): Uint8Array {
  const out = new Uint8Array(maskLen)
  const counterBuf = new Uint8Array(seed.length + 4)
  counterBuf.set(seed, 0)
  const dv = new DataView(counterBuf.buffer)
  let written = 0
  for (let counter = 0; written < maskLen; counter += 1) {
    dv.setUint32(seed.length, counter, false)
    const digest = sha256(counterBuf)
    const take = Math.min(digest.length, maskLen - written)
    out.set(digest.subarray(0, take), written)
    written += take
  }
  return out
}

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

/** 读取 ASN.1 DER TLV 结构 */
function readDerTlv(
  buf: Uint8Array,
  offset: number,
  expectedTag: number,
): { content: Uint8Array; nextOffset: number } {
  if (offset >= buf.length || buf[offset] !== expectedTag) {
    throw new Error(`SPKI 公钥格式异常（偏移 ${offset}）`)
  }
  let pos = offset + 1
  let len = buf[pos]
  pos += 1
  if (len & 0x80) {
    const numBytes = len & 0x7f
    if (numBytes === 0 || numBytes > 4) {
      throw new Error('不支持的 ASN.1 DER 长度编码')
    }
    len = 0
    for (let i = 0; i < numBytes; i += 1) {
      len = (len << 8) | buf[pos + i]
    }
    pos += numBytes
  }
  const end = pos + len
  if (end > buf.length) {
    throw new Error('SPKI 公钥 DER 数据截断')
  }
  return { content: buf.subarray(pos, end), nextOffset: end }
}

/** 剥离 ASN.1 INTEGER 前导 0x00 符号字节并转为 BigInt */
function bytesToBigInt(bytes: Uint8Array): bigint {
  let result = 0n
  for (let i = 0; i < bytes.length; i += 1) {
    result = (result << 8n) | BigInt(bytes[i])
  }
  return result
}

function stripLeadingZeros(bytes: Uint8Array): Uint8Array {
  let i = 0
  while (i < bytes.length - 1 && bytes[i] === 0) {
    i += 1
  }
  return bytes.subarray(i)
}

function bigIntToBytes(value: bigint, length: number): Uint8Array {
  const out = new Uint8Array(length)
  let v = value
  for (let i = length - 1; i >= 0; i -= 1) {
    out[i] = Number(v & 0xffn)
    v >>= 8n
  }
  return out
}

function modPow(base: bigint, exponent: bigint, modulus: bigint): bigint {
  let result = 1n
  let b = base % modulus
  let e = exponent
  while (e > 0n) {
    if ((e & 1n) === 1n) {
      result = (result * b) % modulus
    }
    e >>= 1n
    b = (b * b) % modulus
  }
  return result
}

/** 从 SPKI DER 字节流解析 RSA 公钥参数 (n, e, k) */
export function parseSpkiRsaPublicKey(der: Uint8Array): RsaPublicParams {
  const spki = readDerTlv(der, 0, 0x30)
  // 跳过 AlgorithmIdentifier SEQUENCE
  const algId = readDerTlv(spki.content, 0, 0x30)
  const bitStr = readDerTlv(spki.content, algId.nextOffset, 0x03)
  if (bitStr.content.length < 2 || bitStr.content[0] !== 0x00) {
    throw new Error('SPKI 公钥 BIT STRING 格式无效')
  }
  const rsaSeq = readDerTlv(bitStr.content.subarray(1), 0, 0x30)
  const modTlv = readDerTlv(rsaSeq.content, 0, 0x02)
  const expTlv = readDerTlv(rsaSeq.content, modTlv.nextOffset, 0x02)
  const modBytes = stripLeadingZeros(modTlv.content)
  const expBytes = stripLeadingZeros(expTlv.content)
  return {
    n: bytesToBigInt(modBytes),
    e: bytesToBigInt(expBytes),
    k: modBytes.length,
  }
}

/** 使用 RFC 8017 RSAES-OAEP (SHA-256 + MGF1-SHA256) 加密字节数组 */
export function rsaOaepEncryptBytes(msgBytes: Uint8Array, pub: RsaPublicParams): Uint8Array {
  const hLen = 32
  const maxLen = pub.k - 2 * hLen - 2
  if (msgBytes.length > maxLen) {
    throw new Error(`加密内容过长（${msgBytes.length} > ${maxLen} 字节）`)
  }
  const lHash = sha256(new Uint8Array(0))
  const dbLen = pub.k - hLen - 1
  const db = new Uint8Array(dbLen)
  db.set(lHash, 0)
  const psLen = maxLen - msgBytes.length
  db[hLen + psLen] = 0x01
  db.set(msgBytes, hLen + psLen + 1)

  const seed = new Uint8Array(hLen)
  if (!globalThis.crypto?.getRandomValues) {
    throw new Error('当前运行环境缺少安全随机数接口 crypto.getRandomValues')
  }
  globalThis.crypto.getRandomValues(seed)

  const dbMask = mgf1Sha256(seed, dbLen)
  const maskedDb = new Uint8Array(dbLen)
  for (let i = 0; i < dbLen; i += 1) {
    maskedDb[i] = db[i] ^ dbMask[i]
  }
  const seedMask = mgf1Sha256(maskedDb, hLen)
  const maskedSeed = new Uint8Array(hLen)
  for (let i = 0; i < hLen; i += 1) {
    maskedSeed[i] = seed[i] ^ seedMask[i]
  }

  const em = new Uint8Array(pub.k)
  em[0] = 0x00
  em.set(maskedSeed, 1)
  em.set(maskedDb, 1 + hLen)

  const m = bytesToBigInt(em)
  const c = modPow(m, pub.e, pub.n)
  return bigIntToBytes(c, pub.k)
}

/** 将加密后的字节缓冲编码为 Base64 字符串 */
function arrayBufferToBase64(buf: ArrayBuffer | Uint8Array): string {
  const bytes = buf instanceof Uint8Array ? buf : new Uint8Array(buf)
  let binary = ''
  for (let i = 0; i < bytes.byteLength; i += 1) {
    binary += String.fromCharCode(bytes[i])
  }
  return btoa(binary)
}

/** 获取并导入后端 RSA-OAEP-SHA256 公钥（优先原生 SubtleCrypto，HTTP 环境自动启用纯 JS 兜底） */
export async function fetchPublicKey(forceRefresh = false): Promise<CachedPublicKey> {
  if (cachedKey && !forceRefresh) {
    return cachedKey
  }
  const resp = await apiFetch<PublicKeyResponse>('/api/auth/public-key', {
    skipUnauthorizedHandler: true,
  })
  const spkiBuf = pemToArrayBuffer(resp.public_key_pem)
  if (window.crypto?.subtle) {
    const cryptoKey = await window.crypto.subtle.importKey(
      'spki',
      spkiBuf,
      { name: 'RSA-OAEP', hash: 'SHA-256' },
      false,
      ['encrypt'],
    )
    cachedKey = { keyId: resp.key_id, cryptoKey, rsaPub: null }
  } else {
    const rsaPub = parseSpkiRsaPublicKey(new Uint8Array(spkiBuf))
    cachedKey = { keyId: resp.key_id, cryptoKey: null, rsaPub }
  }
  return cachedKey
}

/** 使用后端公钥批量加密指定明文字段字典 */
export async function encryptFields(
  fields: Record<string, string>,
  forceRefresh = false,
): Promise<{ keyId: string; encrypted: Record<string, string> }> {
  const { keyId, cryptoKey, rsaPub } = await fetchPublicKey(forceRefresh)
  const encoder = new TextEncoder()
  const encrypted: Record<string, string> = {}
  for (const [k, v] of Object.entries(fields)) {
    const msgBytes = encoder.encode(v)
    if (cryptoKey && window.crypto?.subtle) {
      const cipher = await window.crypto.subtle.encrypt(
        { name: 'RSA-OAEP' },
        cryptoKey,
        msgBytes,
      )
      encrypted[k] = arrayBufferToBase64(cipher)
    } else if (rsaPub) {
      const cipherBytes = rsaOaepEncryptBytes(msgBytes, rsaPub)
      encrypted[k] = arrayBufferToBase64(cipherBytes)
    } else {
      throw new Error('RSA 公钥未初始化')
    }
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
