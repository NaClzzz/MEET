import { create } from 'zustand'
import type { ChatMessage } from '@/types/chat'

/** AI 助手内存态单会话状态存储接口（支持站内跳转保留，刷新后清空） */
interface AssistantState {
  ownerUserId: number | null
  messages: ChatMessage[]
  selectedMeetingIds: number[]
  inputValue: string
  /** 同步当前登录用户，用户变更时自动清空会话与范围选择 */
  syncUser: (userId: number | null) => void
  /** 更新消息列表 */
  setMessages: (updater: ChatMessage[] | ((prev: ChatMessage[]) => ChatMessage[])) => void
  /** 更新已勾选的归档会议范围 */
  setSelectedMeetingIds: (updater: number[] | ((prev: number[]) => number[])) => void
  /** 更新输入框草稿内容 */
  setInputValue: (value: string) => void
  /** 将残留的 streaming 状态归一化为 done（用于页面切走或流中断兜底） */
  finalizeStreamingMessages: () => void
  /** 清空当前对话消息（保留已选会议范围） */
  clearMessages: () => void
  /** 重置全部内存会话状态（用于登录/切换演示账号） */
  resetAll: () => void
}

/** 全局 AI 助手内存态 Store（不落盘，确保站内跳转不丢失对话） */
export const useAssistantStore = create<AssistantState>()((set) => ({
  ownerUserId: null,
  messages: [],
  selectedMeetingIds: [],
  inputValue: '',
  syncUser: (userId) =>
    set((state) => {
      if (state.ownerUserId === userId) return state
      return {
        ownerUserId: userId,
        messages: [],
        selectedMeetingIds: [],
        inputValue: '',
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
        messages: state.messages.map((msg) =>
          msg.status === 'streaming' ? { ...msg, status: 'done' } : msg,
        ),
      }
    }),
  clearMessages: () => set({ messages: [] }),
  resetAll: () =>
    set({
      ownerUserId: null,
      messages: [],
      selectedMeetingIds: [],
      inputValue: '',
    }),
}))
