import { queryClient } from '@/lib/queryClient'
import { useAssistantStore } from '@/stores/assistantStore'
import { useAuthStore } from '@/stores/authStore'
import type { User } from '@/types/auth'

/** 读取当前认证会话代次，用于异步请求与变更回调识别归属 */
export function getCurrentSessionEpoch(): number {
  return useAuthStore.getState().sessionEpoch
}

/** 判断指定会话代次是否仍为当前活跃会话 */
export function isCurrentSessionEpoch(epoch: number): boolean {
  return useAuthStore.getState().sessionEpoch === epoch
}

/** 统一认证失效或主动退出清理入口（幂等按代次防重复清理并同步清空查询缓存与在途 SSE） */
export function invalidateSession(expectedEpoch?: number): boolean {
  const state = useAuthStore.getState()
  if (expectedEpoch !== undefined && state.sessionEpoch !== expectedEpoch) {
    return false
  }
  if (!state.token && expectedEpoch !== undefined) {
    return false
  }
  state.clearAuth()
  useAssistantStore.getState().resetAll()
  queryClient.clear()
  return true
}

/** 统一登录或切换演示账号入口（递增代次并清空旧账号缓存与 AI 助手会话） */
export function establishAuthSession(token: string, user: User): void {
  useAssistantStore.getState().resetAll()
  queryClient.clear()
  useAuthStore.getState().setAuth(token, user)
}
