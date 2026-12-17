import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useMemo, useRef, useState } from 'react'
import { streamChat, useChatMeetingsQuery } from '@/features/assistant/api'
import { ChatComposer } from '@/features/assistant/ChatComposer'
import { ChatMessageList } from '@/features/assistant/ChatMessageList'
import { ScopeSidebar } from '@/features/assistant/ScopeSidebar'
import { ApiError, isAbortApiError, toApiError } from '@/lib/apiError'
import { getCurrentSessionEpoch, isCurrentSessionEpoch } from '@/lib/session'
import { useAssistantStore } from '@/stores/assistantStore'
import { useAuthStore } from '@/stores/authStore'
import type { ChatHistoryMessage, ChatMessage } from '@/types/chat'

/** 前端随请求附带的最大历史消息条数（最近 6 轮） */
const MAX_HISTORY_MESSAGES = 12

/** 生成当前会话内唯一消息 ID */
function createMessageId(prefix: string): string {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
}

/** 全局 AI 助手一级视图（左侧已归档会议范围 + 右侧本地持久化单会话 SSE 流式问答） */
export function AssistantPage() {
  const queryClient = useQueryClient()
  const token = useAuthStore((state) => state.token)
  const userId = useAuthStore((state) => state.user?.id ?? null)
  const { data: archivedMeetings = [], isLoading, isError, error, refetch } = useChatMeetingsQuery()

  const messages = useAssistantStore((state) => state.messages)
  const selectedMeetingIds = useAssistantStore((state) => state.selectedMeetingIds)
  const inputValue = useAssistantStore((state) => state.inputValue)
  const syncUser = useAssistantStore((state) => state.syncUser)
  const setMessages = useAssistantStore((state) => state.setMessages)
  const setSelectedMeetingIds = useAssistantStore((state) => state.setSelectedMeetingIds)
  const setInputValue = useAssistantStore((state) => state.setInputValue)
  const setActiveAbortController = useAssistantStore((state) => state.setActiveAbortController)
  const abortActiveStream = useAssistantStore((state) => state.abortActiveStream)
  const finalizeStreamingMessages = useAssistantStore((state) => state.finalizeStreamingMessages)
  const clearMessages = useAssistantStore((state) => state.clearMessages)

  const [isStreaming, setIsStreaming] = useState(false)

  const abortControllerRef = useRef<AbortController | null>(null)
  const previousUserIdRef = useRef<number | null>(userId)

  // 组件卸载时中断在途流并收敛残留 streaming 状态，保留已完成消息
  useEffect(() => {
    return () => {
      abortControllerRef.current?.abort()
      abortControllerRef.current = null
      setActiveAbortController(null)
      finalizeStreamingMessages()
    }
  }, [finalizeStreamingMessages, setActiveAbortController])

  // 同步当前登录用户：切换演示账号或登出时中断在途流、清空会话并重置会议范围选择
  useEffect(() => {
    if (token && userId === null) return
    if (previousUserIdRef.current !== userId) {
      previousUserIdRef.current = userId
      abortControllerRef.current?.abort()
      abortControllerRef.current = null
      setIsStreaming(false)
    }
    syncUser(userId)
  }, [token, userId, syncUser])

  // 自动过滤已解除归档或已删除的会议 ID
  const archivedIdSet = useMemo(
    () => new Set(archivedMeetings.map((item) => item.id)),
    [archivedMeetings],
  )
  const validSelectedMeetingIds = useMemo(
    () => selectedMeetingIds.filter((id) => archivedIdSet.has(id)),
    [selectedMeetingIds, archivedIdSet],
  )

  const scopeSummary = useMemo(() => {
    if (isError) return '加载已归档会议失败'
    if (archivedMeetings.length === 0) return '暂无已归档会议'
    if (validSelectedMeetingIds.length === 0) {
      return `全部已归档会议（${archivedMeetings.length} 场）`
    }
    if (validSelectedMeetingIds.length === 1) {
      const target = archivedMeetings.find((item) => item.id === validSelectedMeetingIds[0])
      return target ? target.title : '已选 1 场会议'
    }
    return `已选 ${validSelectedMeetingIds.length} 场会议`
  }, [archivedMeetings, isError, validSelectedMeetingIds])

  /** 中断当前在途流式回答 */
  const handleStopStreaming = () => {
    abortControllerRef.current?.abort()
    abortActiveStream()
  }

  /** 开启新对话：中断在途流并清空当前会话消息 */
  const handleNewChat = () => {
    abortControllerRef.current?.abort()
    abortControllerRef.current = null
    clearMessages()
    setIsStreaming(false)
  }

  /** 切换勾选单场已归档会议 */
  const handleToggleMeeting = (meetingId: number) => {
    setSelectedMeetingIds((prev) => {
      const cleaned = prev.filter((id) => archivedIdSet.has(id))
      if (cleaned.includes(meetingId)) {
        return cleaned.filter((id) => id !== meetingId)
      }
      return [...cleaned, meetingId]
    })
  }

  /** 发起流式 RAG 问答并增量更新最新 AI 回复（遵循 done/error 互斥与会话代次隔离） */
  const handleSubmit = async () => {
    const query = inputValue.trim()
    if (!query || isStreaming || isError || archivedMeetings.length === 0) return

    const requestEpoch = getCurrentSessionEpoch()
    const history: ChatHistoryMessage[] = messages
      .filter((msg) => msg.status !== 'streaming' && msg.content.trim().length > 0)
      .slice(-MAX_HISTORY_MESSAGES)
      .map((msg) => ({ role: msg.role, content: msg.content }))

    const userMsg: ChatMessage = {
      id: createMessageId('user'),
      role: 'user',
      content: query,
      status: 'done',
    }
    const assistantId = createMessageId('assistant')
    const assistantPlaceholder: ChatMessage = {
      id: assistantId,
      role: 'assistant',
      content: '',
      sources: [],
      status: 'streaming',
    }

    setMessages((prev) => [...prev, userMsg, assistantPlaceholder])
    setInputValue('')
    setIsStreaming(true)

    const controller = new AbortController()
    abortControllerRef.current = controller
    setActiveAbortController(controller)

    const isStillCurrent = () =>
      abortControllerRef.current === controller && isCurrentSessionEpoch(requestEpoch)

    const updateAssistant = (updater: (msg: ChatMessage) => ChatMessage) => {
      if (!isStillCurrent()) return
      setMessages((prev) => prev.map((msg) => (msg.id === assistantId ? updater(msg) : msg)))
    }

    let terminalReceived = false

    try {
      await streamChat(
        {
          query,
          meeting_ids: validSelectedMeetingIds.length > 0 ? validSelectedMeetingIds : null,
          history,
        },
        {
          signal: controller.signal,
          onSources: (items) => {
            updateAssistant((msg) => ({ ...msg, sources: items }))
            // 显式指定会议范围但返回空切片（如对方标签页已解除归档）时自动同步刷新归档会议列表
            if (validSelectedMeetingIds.length > 0 && items.length === 0 && isStillCurrent()) {
              void queryClient.invalidateQueries({ queryKey: ['chat-meetings'] })
            }
          },
          onDelta: (delta) => {
            updateAssistant((msg) => ({ ...msg, content: msg.content + delta }))
          },
          onDone: () => {
            if (terminalReceived) return
            terminalReceived = true
            updateAssistant((msg) => ({ ...msg, status: 'done' }))
          },
          onError: (message) => {
            if (terminalReceived) return
            terminalReceived = true
            updateAssistant((msg) => ({ ...msg, status: 'error', error: message }))
          },
        },
      )
    } catch (err) {
      if (!isStillCurrent()) return
      if (isAbortApiError(err)) {
        updateAssistant((msg) => (msg.status === 'streaming' ? { ...msg, status: 'done' } : msg))
      } else {
        if (err instanceof ApiError && err.status === 404) {
          void queryClient.invalidateQueries({ queryKey: ['chat-meetings'] })
        }
        if (!terminalReceived) {
          const apiErr = toApiError(err, '请求失败，请稍后重试')
          updateAssistant((msg) => ({ ...msg, status: 'error', error: apiErr.message }))
        }
      }
    } finally {
      if (abortControllerRef.current === controller) {
        abortControllerRef.current = null
        setActiveAbortController(null)
        setIsStreaming(false)
      }
    }
  }

  return (
    <div className="flex min-h-0 flex-1">
      <ScopeSidebar
        meetings={archivedMeetings}
        isLoading={isLoading}
        isError={isError}
        error={error}
        selectedMeetingIds={validSelectedMeetingIds}
        canResetChat={messages.length > 0 || isStreaming}
        onNewChat={handleNewChat}
        onSelectAll={() => setSelectedMeetingIds([])}
        onToggleMeeting={handleToggleMeeting}
        onRetry={() => void refetch()}
      />

      <section className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-11 shrink-0 items-center border-b px-6">
          <span className="truncate text-sm font-medium text-foreground">{scopeSummary}</span>
        </header>

        <ChatMessageList
          messages={messages}
          hasArchivedMeetings={!isError && archivedMeetings.length > 0}
        />

        <ChatComposer
          value={inputValue}
          disabled={isLoading || isError || archivedMeetings.length === 0}
          isStreaming={isStreaming}
          placeholder={
            isError
              ? '已归档会议范围加载失败，请先在左侧重试'
              : archivedMeetings.length === 0
                ? '暂无已归档会议，请先在会议工作台归档纪要'
                : '针对所选会议提问（Enter 发送，Shift+Enter 换行）'
          }
          onChange={setInputValue}
          onSubmit={() => void handleSubmit()}
          onStop={handleStopStreaming}
        />
      </section>
    </div>
  )
}
