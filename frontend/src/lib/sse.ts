import { toast } from 'sonner'
import { ApiError, parseApiErrorFromResponse, toApiError } from '@/lib/apiError'
import { getCurrentSessionEpoch, invalidateSession } from '@/lib/session'
import { useAuthStore } from '@/stores/authStore'

/** 单帧解析后的 SSE 事件对象 */
export interface SseEvent {
  event: string
  data: string
}

/** SSE 流式请求配置项 */
export interface PostSseStreamOptions {
  signal?: AbortSignal
  onEvent: (event: SseEvent) => void
}

/** 解析单个 SSE 事件帧文本并派发事件回调，返回解析到的事件名 */
function dispatchSseFrame(rawFrame: string, onEvent: (event: SseEvent) => void): string | null {
  const trimmed = rawFrame.trim()
  if (!trimmed) return null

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
    return eventName
  }
  return null
}

/** 基于原生 Fetch 与 ReadableStream 发起带 JWT 鉴权的 POST SSE 流式请求并统一输出 ApiError */
export async function postSseStream(
  path: string,
  body: unknown,
  options: PostSseStreamOptions,
): Promise<void> {
  const requestEpoch = getCurrentSessionEpoch()
  const url = `/api/v1/${path.replace(/^\/+/, '')}`
  const headers = new Headers({
    'Content-Type': 'application/json',
    Accept: 'text/event-stream',
  })

  const token = useAuthStore.getState().token
  if (token) {
    headers.set('Authorization', `Bearer ${token}`)
  }

  let response: Response
  try {
    response = await fetch(url, {
      method: 'POST',
      headers,
      body: JSON.stringify(body),
      signal: options.signal,
    })
  } catch (error) {
    throw toApiError(error, '网络连接异常，无法建立流式连接')
  }

  if (response.status === 401) {
    const didInvalidate = invalidateSession(requestEpoch)
    if (didInvalidate) {
      toast.error('登录状态已失效，请重新登录')
    }
    throw await parseApiErrorFromResponse(response, '登录状态已失效，请重新登录')
  }

  if (!response.ok) {
    throw await parseApiErrorFromResponse(response)
  }

  if (!response.body) {
    throw new ApiError({
      status: null,
      code: 'STREAM_UNAVAILABLE',
      message: '响应不包含可读流',
      kind: 'stream',
    })
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''
  let receivedTerminal = false

  const emitFrame = (frame: string) => {
    const eventName = dispatchSseFrame(frame, options.onEvent)
    if (eventName === 'done' || eventName === 'error') {
      receivedTerminal = true
    }
  }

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
        emitFrame(frame)
        separatorIndex = buffer.indexOf('\n\n')
      }
    }

    buffer += decoder.decode()
    buffer = buffer.replace(/\r\n/g, '\n')
    if (buffer.trim()) {
      emitFrame(buffer)
    }

    if (!receivedTerminal) {
      throw new ApiError({
        status: null,
        code: 'STREAM_EOF',
        message: '回答流意外中断，请重试',
        kind: 'stream',
      })
    }
  } catch (error) {
    throw toApiError(error, '流式回答连接中断，请重试')
  } finally {
    reader.releaseLock()
  }
}
