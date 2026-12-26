/**
 * 流式问答 SSE 客户端
 * - 职责：通过 `fetch` ReadableStream 消费 `POST /api/chat/query` 返回的 Server-Sent Events 流，按事件名解析并回调给问答视图。
 * - 上下游依赖：依赖 `api/http.ts`（令牌、错误类、401 通知）与 `types/api.ts`；由 `views/ChatView.vue` 调用。
 */
import { ApiError, getStoredAccessToken, notifyUnauthorized } from '@/api/http'
import type { ChatQueryRequest, CitationCard, VerifyPayload } from '@/types/api'

/** SSE 事件回调集合，对应后端 meta / delta / verify / citations / refusal / done 六类事件 */
export interface SSEHandlers {
  onMeta?: (data: Record<string, unknown>) => void
  onDelta?: (data: { text: string }) => void
  onVerify?: (data: VerifyPayload) => void
  onCitations?: (data: { citations: CitationCard[]; content?: string }) => void
  onRefusal?: (data: {
    code: string
    message: string
    suggestion?: string
    searched_scope?: string
  }) => void
  onDone?: (data: Record<string, unknown>) => void
}

/** 解析单个 SSE 事件块（以空行分隔）并按 `event` 类型派发到对应回调 */
function dispatchBlock(rawBlock: string, handlers: SSEHandlers): void {
  const lines = rawBlock.split(/\r?\n/)
  let evName = ''
  const dataParts: string[] = []
  for (const line of lines) {
    if (line.startsWith('event:')) {
      evName = line.slice(6).trim()
    } else if (line.startsWith('data:')) {
      dataParts.push(line.slice(5).trimStart())
    }
  }
  if (!evName || dataParts.length === 0) return

  let parsed: Record<string, unknown> = {}
  try {
    parsed = JSON.parse(dataParts.join('\n')) as Record<string, unknown>
  } catch {
    return
  }

  switch (evName) {
    case 'meta':
      handlers.onMeta?.(parsed)
      break
    case 'delta':
      handlers.onDelta?.(parsed as { text: string })
      break
    case 'verify':
      handlers.onVerify?.(parsed as unknown as VerifyPayload)
      break
    case 'citations':
      handlers.onCitations?.(parsed as { citations: CitationCard[]; content?: string })
      break
    case 'refusal':
      handlers.onRefusal?.(
        parsed as {
          code: string
          message: string
          suggestion?: string
          searched_scope?: string
        },
      )
      break
    case 'done':
      handlers.onDone?.(parsed)
      break
  }
}

/**
 * 发起流式培养方案问答请求并逐块解析 SSE 响应
 * @param req 问答请求体（含会话、专业、入学年月及可选学生哈希）
 * @param handlers 各阶段事件回调
 * @param signal 用于手动停止生成的 AbortSignal
 */
export async function streamChatQuery(
  req: ChatQueryRequest,
  handlers: SSEHandlers,
  signal?: AbortSignal,
): Promise<void> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  const token = getStoredAccessToken()
  if (token) {
    headers.Authorization = `Bearer ${token}`
  }

  const resp = await fetch('/api/chat/query', {
    method: 'POST',
    headers,
    body: JSON.stringify(req),
    signal,
  })

  if (!resp.ok) {
    let code = `HTTP_${resp.status}`
    let message = '问答请求失败'
    try {
      const errBody = await resp.json()
      if (errBody?.error) {
        code = errBody.error.code || code
        message = errBody.error.message || message
      }
    } catch {
      // 忽略非 JSON 错误体解析异常，沿用默认错误文案
    }
    if (resp.status === 401) {
      notifyUnauthorized(code, message)
    }
    throw new ApiError(resp.status, code, message)
  }

  if (!resp.body) {
    throw new ApiError(500, 'EMPTY_STREAM', '响应流为空')
  }

  const reader = resp.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''

  // 持续读取 UTF-8 流式分片，按空行切分完整 SSE 事件块
  while (true) {
    const { done, value } = await reader.read()
    if (value) {
      buffer += decoder.decode(value, { stream: !done })
      const blocks = buffer.split(/\r?\n\r?\n/)
      buffer = blocks.pop() || ''
      for (const blk of blocks) {
        if (blk.trim()) {
          dispatchBlock(blk, handlers)
        }
      }
    }
    if (done) {
      buffer += decoder.decode()
      if (buffer.trim()) {
        for (const blk of buffer.split(/\r?\n\r?\n/)) {
          if (blk.trim()) dispatchBlock(blk, handlers)
        }
      }
      break
    }
  }
}
