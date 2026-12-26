import { ApiError, getStoredAccessToken, notifyUnauthorized } from '@/api/http'
import type { ChatQueryRequest, CitationCard, VerifyPayload } from '@/types/api'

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
      // ignore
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
