import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { User } from '@/types/auth'

/** 认证状态存储接口（含单调递增会话代次以防跨账号迟到请求串台） */
interface AuthState {
  token: string | null
  user: User | null
  sessionEpoch: number
  /** 写入 JWT 令牌与当前用户并递增会话代次 */
  setAuth: (token: string, user: User) => void
  /** 更新当前用户信息 */
  setUser: (user: User) => void
  /** 清空认证状态并递增会话代次 */
  clearAuth: () => void
}

/** 全局认证状态（token/user 持久化至 localStorage，sessionEpoch 仅内存递增） */
export const useAuthStore = create<AuthState>()(
  persist(
    (set) => ({
      token: null,
      user: null,
      sessionEpoch: 1,
      setAuth: (token, user) =>
        set((state) => ({
          token,
          user,
          sessionEpoch: state.sessionEpoch + 1,
        })),
      setUser: (user) => set({ user }),
      clearAuth: () =>
        set((state) => ({
          token: null,
          user: null,
          sessionEpoch: state.sessionEpoch + 1,
        })),
    }),
    {
      name: 'meet-auth',
      partialize: (state) => ({
        token: state.token,
        user: state.user,
      }),
    },
  ),
)
