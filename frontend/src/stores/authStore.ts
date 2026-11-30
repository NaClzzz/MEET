import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { User } from '@/types/auth'

/** 认证状态存储接口 */
interface AuthState {
  token: string | null
  user: User | null
  /** 写入 JWT 令牌与当前用户 */
  setAuth: (token: string, user: User) => void
  /** 更新当前用户信息 */
  setUser: (user: User) => void
  /** 清空认证状态 */
  clearAuth: () => void
}

/** 全局认证状态（持久化至 localStorage） */
export const useAuthStore = create<AuthState>()(
  persist(
    (set) => ({
      token: null,
      user: null,
      setAuth: (token, user) => set({ token, user }),
      setUser: (user) => set({ user }),
      clearAuth: () => set({ token: null, user: null }),
    }),
    {
      name: 'meet-auth',
    },
  ),
)
