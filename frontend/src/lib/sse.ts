import { useAuthStore } from '@/stores/authStore'

/** 单帧解析后的 SSE 事件对象 */
export interface SseEvent {
  event: string
  data: string
}

/** SSE 请求建立阶段的非 2xx HTTP 错误 */
export class SseHttpError extends Error {
  status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'SseHttpError'
    this.status = status
  }
}

/** SSE 流式请求配置项 */
export interface PostSseStreamOptions {
  signal?: AbortSignal
  onEvent: (event: SseEvent) => void
}

/** 解析单个 SSE 事件帧文本并派发事件回调 */
function dispatchSseFrame(rawFrame: string, onEvent: (event: SseEvent) => void): void {
  const trimmed = rawFrame.trim()
  if (!trimmed) return

  let eventName = 'message'
  const dataLines: string[] = []

  for (const line of rawFrame.split('\n')) {
    if (!line || line.startsWith(':')) continue
    if (line.startsWith('event:')) {
      eventName = line.slice(6).trim() || 'message'
    } else if (line.startsWith('data:')) {
      const value = line.slice(5)
      dataLines.push(value.startsWith(' ') ? value.slice(1) : value)
    }
  }

  if (dataLines.length > 0) {
    onEvent({ event: eventName, data: dataLines.join('\n') })
  }
}

/** 基于原生 Fetch 与 ReadableStream 发起带 JWT 鉴权的 POST SSE 流式请求 */
export async function postSseStream(
  path: string,
  body: unknown,
  options: PostSseStreamOptions,
): Promise<void> {
  const url = `/api/v1/${path.replace(/^\/+/, '')}`
  const headers = new Headers({
    'Content-Type': 'application/json',
    Accept: 'text/event-stream',
  })

  const token = useAuthStore.getState().token
  if (token) {
    headers.set('Authorization', `Bearer ${token}`)
  }

  const response = await fetch(url, {
    method: 'POST',
    headers,
    body: JSON.stringify(body),
    signal: options.signal,
  })

  if (response.status === 401) {
    useAuthStore.getState().clearAuth()
    throw new SseHttpError(401, '登录状态已失效，请重新登录')
  }

  if (!response.ok) {
    let message = `请求失败（${response.status}）`
    try {
      const data = (await response.json()) as { detail?: unknown }
      if (typeof data.detail === 'string' && data.detail.trim()) {
        message = data.detail.trim()
      }
    } catch {
      // 保持默认状态码错误提示
    }
    throw new SseHttpError(response.status, message)
  }

  if (!response.body) {
    throw new Error('响应不包含可读流')
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''

  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) break

      buffer += decoder.decode(value, { stream: true })
      buffer = buffer.replace(/\r\n/g, '\n')

      let separatorIndex = buffer.indexOf('\n\n')
      while (separatorIndex !== -1) {
        const frame = buffer.slice(0, separatorIndex)
        buffer = buffer.slice(separatorIndex + 2)
        dispatchSseFrame(frame, options.onEvent)
        separatorIndex = buffer.indexOf('\n\n')
      }
    }

    buffer += decoder.decode()
    buffer = buffer.replace(/\r\n/g, '\n')
    if (buffer.trim()) {
      dispatchSseFrame(buffer, options.onEvent)
    }
  } finally {
    reader.releaseLock()
  }
}
