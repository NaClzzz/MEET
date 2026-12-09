import { useQuery } from '@tanstack/react-query'
import { http } from '@/lib/http'
import { postSseStream } from '@/lib/sse'
import type {
  ChatMeetingScopeItem,
  ChatSourceItem,
  ChatStreamRequest,
} from '@/types/chat'

/** SSE 流式对话事件回调集合 */
export interface StreamChatHandlers {
  signal?: AbortSignal
  onSources?: (items: ChatSourceItem[]) => void
  onDelta?: (content: string) => void
  onDone?: () => void
  onError?: (message: string) => void
}

/** 查询当前用户已归档且具备知识切片的会议范围列表 */
export function fetchChatMeetings(): Promise<ChatMeetingScopeItem[]> {
  return http.get('chat/meetings').json<ChatMeetingScopeItem[]>()
}

/** 已归档会议范围列表 Query Hook */
export function useChatMeetingsQuery() {
  return useQuery({
    queryKey: ['chat-meetings'],
    queryFn: fetchChatMeetings,
  })
}

/** 发起 AI 助手 SSE 流式问答并分发 sources / delta / done / error 事件 */
export async function streamChat(
  payload: ChatStreamRequest,
  handlers: StreamChatHandlers,
): Promise<void> {
  await postSseStream('chat/stream', payload, {
    signal: handlers.signal,
    onEvent: ({ event, data }) => {
      let parsed: Record<string, unknown> = {}
      try {
        parsed = JSON.parse(data) as Record<string, unknown>
      } catch {
        return
      }

      if (event === 'sources') {
        const items = Array.isArray(parsed.items) ? (parsed.items as ChatSourceItem[]) : []
        handlers.onSources?.(items)
      } else if (event === 'delta') {
        if (typeof parsed.content === 'string' && parsed.content) {
          handlers.onDelta?.(parsed.content)
        }
      } else if (event === 'done') {
        handlers.onDone?.()
      } else if (event === 'error') {
        const message =
          typeof parsed.message === 'string' && parsed.message.trim()
            ? parsed.message.trim()
            : '生成回答失败，请稍后重试'
        handlers.onError?.(message)
      }
    },
  })
}
