import { create } from 'zustand'
import { type PersistStorage, persist, type StorageValue } from 'zustand/middleware'
import type { ChatMessage, ChatSourceItem, ChatSourceType } from '@/types/chat'

/** AI 助手单会话持久化在 localStorage 中的键名 */
const ASSISTANT_STORAGE_KEY = 'meet-assistant'

/** localStorage 持久化保留的最大消息条数（25 轮对话，覆盖前端展示与后端上下文窗口） */
const MAX_PERSISTED_MESSAGES = 50

/** 触发存储配额溢出时的兜底保留消息条数 */
const FALLBACK_PERSISTED_MESSAGES = 12

/** 允许持久化的参考来源切片类型集合 */
const VALID_SOURCE_TYPES = new Set<ChatSourceType>(['minutes', 'transcript', 'markdown'])

/** 持久化至 localStorage 的 AI 助手单会话状态子集 */
interface PersistedAssistantState {
  ownerUserId: number | null
  messages: ChatMessage[]
  selectedMeetingIds: number[]
}

/** AI 助手单会话状态存储接口（支持 localStorage 持久化、退出/切号清空与在途流中止） */
interface AssistantState {
  ownerUserId: number | null
  messages: ChatMessage[]
  selectedMeetingIds: number[]
  inputValue: string
  activeAbortController: AbortController | null
  /** 注册或清理当前活跃 SSE 流的中止控制器 */
  setActiveAbortController: (controller: AbortController | null) => void
  /** 中止当前活跃 SSE 流 */
  abortActiveStream: () => void
  /** 同步当前登录用户，用户变更时自动中止流并清空会话与范围选择 */
  syncUser: (userId: number | null) => void
  /** 更新消息列表 */
  setMessages: (updater: ChatMessage[] | ((prev: ChatMessage[]) => ChatMessage[])) => void
  /** 更新已勾选的归档会议范围 */
  setSelectedMeetingIds: (updater: number[] | ((prev: number[]) => number[])) => void
  /** 更新输入框草稿内容 */
  setInputValue: (value: string) => void
  /** 将残留的 streaming 状态归一化为 done，并剔除空内容占位消息 */
  finalizeStreamingMessages: () => void
  /** 清空当前对话消息（保留已选会议范围） */
  clearMessages: () => void
  /** 重置全部会话状态、清空本地历史并中止在途 SSE（用于登录/切换演示账号/401 失效退出） */
  resetAll: () => void
}

/** 校验并收窄持久化参考来源条目结构 */
function isValidSourceItem(raw: unknown): raw is ChatSourceItem {
  if (typeof raw !== 'object' || raw === null) return false
  const item = raw as Record<string, unknown>
  return (
    typeof item.chunk_id === 'number' &&
    typeof item.meeting_id === 'number' &&
    typeof item.meeting_title === 'string' &&
    typeof item.source_type === 'string' &&
    VALID_SOURCE_TYPES.has(item.source_type as ChatSourceType) &&
    (item.heading === null || typeof item.heading === 'string') &&
    (item.speaker === null || typeof item.speaker === 'string') &&
    (item.start_ms === null || typeof item.start_ms === 'number') &&
    (item.end_ms === null || typeof item.end_ms === 'number') &&
    typeof item.snippet === 'string' &&
    typeof item.score === 'number'
  )
}

/** 将消息列表中残留的 streaming 状态归一化为 done，并清理空占位消息 */
function normalizeStreamingMessages(messages: ChatMessage[]): ChatMessage[] {
  return messages.flatMap((msg) => {
    if (msg.status !== 'streaming') return [msg]
    if (!msg.content.trim() && !msg.error && (!msg.sources || msg.sources.length === 0)) {
      return []
    }
    return [{ ...msg, status: 'done' as const }]
  })
}

/** 清洗从 localStorage 反序列化的消息列表，防止损坏数据或残留流式态影响渲染 */
function sanitizePersistedMessages(raw: unknown): ChatMessage[] {
  if (!Array.isArray(raw)) return []
  const cleaned: ChatMessage[] = []
  for (const entry of raw) {
    if (typeof entry !== 'object' || entry === null) continue
    const item = entry as Record<string, unknown>
    if (typeof item.id !== 'string' || item.id.length === 0) continue
    if (item.role !== 'user' && item.role !== 'assistant') continue
    if (typeof item.content !== 'string') continue

    const message: ChatMessage = {
      id: item.id,
      role: item.role,
      content: item.content,
    }
    if (item.status === 'streaming' || item.status === 'done' || item.status === 'error') {
      message.status = item.status
    }
    if (Array.isArray(item.sources)) {
      const validSources = item.sources.filter(isValidSourceItem)
      if (validSources.length > 0) {
        message.sources = validSources
      }
    }
    if (typeof item.error === 'string' && item.error.length > 0) {
      message.error = item.error
    }
    cleaned.push(message)
  }
  return normalizeStreamingMessages(cleaned).slice(-MAX_PERSISTED_MESSAGES)
}

/** 清洗从 localStorage 反序列化的已选会议 ID 列表 */
function sanitizeSelectedMeetingIds(raw: unknown): number[] {
  if (!Array.isArray(raw)) return []
  const uniqueIds = new Set<number>()
  for (const id of raw) {
    if (typeof id === 'number' && Number.isInteger(id) && id > 0) {
      uniqueIds.add(id)
    }
  }
  return Array.from(uniqueIds)
}

/** 安全移除 localStorage 中的 AI 助手会话键 */
function safeRemoveLocalStorage(key: string): void {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.removeItem(key)
  } catch {
    // 浏览器禁用存储或隐私模式下静默降级
  }
}

/** 创建带流式节流跳过、数据校验与配额溢出兜底的 AI 助手 localStorage 存储适配器 */
function createAssistantStorage(): PersistStorage<PersistedAssistantState> {
  let lastPersistedRef: PersistedAssistantState | null = null

  return {
    getItem: (name) => {
      if (typeof window === 'undefined') return null
      try {
        const raw = window.localStorage.getItem(name)
        if (!raw) return null
        const parsed = JSON.parse(raw) as { state?: Record<string, unknown>; version?: unknown }
        if (
          !parsed ||
          typeof parsed !== 'object' ||
          !parsed.state ||
          typeof parsed.state !== 'object'
        ) {
          safeRemoveLocalStorage(name)
          return null
        }

        const ownerUserId =
          typeof parsed.state.ownerUserId === 'number' && Number.isInteger(parsed.state.ownerUserId)
            ? parsed.state.ownerUserId
            : null
        if (ownerUserId === null) {
          safeRemoveLocalStorage(name)
          return null
        }

        const state: PersistedAssistantState = {
          ownerUserId,
          messages: sanitizePersistedMessages(parsed.state.messages),
          selectedMeetingIds: sanitizeSelectedMeetingIds(parsed.state.selectedMeetingIds),
        }
        lastPersistedRef = state
        return {
          state,
          version: typeof parsed.version === 'number' ? parsed.version : 1,
        }
      } catch {
        safeRemoveLocalStorage(name)
        return null
      }
    },

    setItem: (name, value: StorageValue<PersistedAssistantState>) => {
      if (typeof window === 'undefined') return
      const { ownerUserId, messages, selectedMeetingIds } = value.state

      // 仅输入草稿或中止控制器变更时直接跳过序列化
      if (
        lastPersistedRef &&
        lastPersistedRef.ownerUserId === ownerUserId &&
        lastPersistedRef.messages === messages &&
        lastPersistedRef.selectedMeetingIds === selectedMeetingIds
      ) {
        return
      }

      // SSE 流式输出期间跳过逐 token 写盘，待流完成、错误或中止收敛后一次性落盘
      if (messages.some((msg) => msg.status === 'streaming')) {
        return
      }

      if (ownerUserId === null && messages.length === 0 && selectedMeetingIds.length === 0) {
        safeRemoveLocalStorage(name)
        lastPersistedRef = value.state
        return
      }

      const payload: StorageValue<PersistedAssistantState> = {
        version: value.version,
        state: {
          ownerUserId,
          messages: messages.slice(-MAX_PERSISTED_MESSAGES),
          selectedMeetingIds,
        },
      }

      try {
        window.localStorage.setItem(name, JSON.stringify(payload))
        lastPersistedRef = value.state
      } catch {
        // 触发 QuotaExceededError 时截断至最近几轮并剥离来源摘要重试，仍失败则静默降级
        const compactPayload: StorageValue<PersistedAssistantState> = {
          version: value.version,
          state: {
            ownerUserId,
            messages: messages
              .slice(-FALLBACK_PERSISTED_MESSAGES)
              .map(({ sources: _sources, ...rest }) => rest),
            selectedMeetingIds,
          },
        }
        try {
          window.localStorage.setItem(name, JSON.stringify(compactPayload))
          lastPersistedRef = value.state
        } catch {
          // 浏览器禁用或配额彻底耗尽时保持内存态正常运行
        }
      }
    },

    removeItem: (name) => {
      lastPersistedRef = null
      safeRemoveLocalStorage(name)
    },
  }
}

/** 全局 AI 助手单会话 Store（支持 localStorage 持久化，退出/切号彻底清空本地历史） */
export const useAssistantStore = create<AssistantState>()(
  persist(
    (set, get) => ({
      ownerUserId: null,
      messages: [],
      selectedMeetingIds: [],
      inputValue: '',
      activeAbortController: null,
      setActiveAbortController: (controller) => set({ activeAbortController: controller }),
      abortActiveStream: () => {
        const controller = get().activeAbortController
        if (controller) {
          controller.abort()
          set({ activeAbortController: null })
        }
      },
      syncUser: (userId) =>
        set((state) => {
          if (state.ownerUserId === userId) return state
          state.activeAbortController?.abort()
          return {
            ownerUserId: userId,
            messages: [],
            selectedMeetingIds: [],
            inputValue: '',
            activeAbortController: null,
          }
        }),
      setMessages: (updater) =>
        set((state) => ({
          messages: typeof updater === 'function' ? updater(state.messages) : updater,
        })),
      setSelectedMeetingIds: (updater) =>
        set((state) => ({
          selectedMeetingIds:
            typeof updater === 'function' ? updater(state.selectedMeetingIds) : updater,
        })),
      setInputValue: (value) => set({ inputValue: value }),
      finalizeStreamingMessages: () =>
        set((state) => {
          if (!state.messages.some((msg) => msg.status === 'streaming')) return state
          return {
            messages: normalizeStreamingMessages(state.messages),
          }
        }),
      clearMessages: () => {
        get().activeAbortController?.abort()
        set({ messages: [], activeAbortController: null })
      },
      resetAll: () => {
        get().activeAbortController?.abort()
        safeRemoveLocalStorage(ASSISTANT_STORAGE_KEY)
        set({
          ownerUserId: null,
          messages: [],
          selectedMeetingIds: [],
          inputValue: '',
          activeAbortController: null,
        })
      },
    }),
    {
      name: ASSISTANT_STORAGE_KEY,
      version: 1,
      storage: createAssistantStorage(),
      partialize: (state): PersistedAssistantState => ({
        ownerUserId: state.ownerUserId,
        messages: state.messages,
        selectedMeetingIds: state.selectedMeetingIds,
      }),
      merge: (persistedState, currentState) => {
        const persisted = persistedState as Partial<PersistedAssistantState> | undefined
        if (!persisted) return currentState
        return {
          ...currentState,
          ownerUserId: persisted.ownerUserId ?? null,
          messages: persisted.messages ?? [],
          selectedMeetingIds: persisted.selectedMeetingIds ?? [],
        }
      },
    },
  ),
)
