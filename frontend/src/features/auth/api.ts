import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { http } from '@/lib/http'
import { useAssistantStore } from '@/stores/assistantStore'
import { useAuthStore } from '@/stores/authStore'
import type { DemoUser, LoginFormValues, TokenResponse, User } from '@/types/auth'

/** 获取可用的演示账号清单 */
export function fetchDemoUsers(): Promise<DemoUser[]> {
  return http.get('auth/demo-users').json<DemoUser[]>()
}

/** 使用账号密码登录并换取 JWT */
export function loginWithPassword(values: LoginFormValues): Promise<TokenResponse> {
  return http.post('auth/login', { json: values }).json<TokenResponse>()
}

/** 快速切换到指定演示账号 */
export function switchDemoAccount(username: string): Promise<TokenResponse> {
  return http.post('auth/demo-switch', { json: { username } }).json<TokenResponse>()
}

/** 获取当前已认证用户信息 */
export function fetchCurrentUser(): Promise<User> {
  return http.get('auth/me').json<User>()
}

/** 查询演示账号列表 Hook */
export function useDemoUsersQuery() {
  return useQuery({
    queryKey: ['auth', 'demo-users'],
    queryFn: fetchDemoUsers,
  })
}

/** 查询当前登录用户 Hook */
export function useCurrentUserQuery(enabled: boolean) {
  return useQuery({
    queryKey: ['auth', 'me'],
    queryFn: fetchCurrentUser,
    enabled,
    retry: false,
  })
}

/** 登录变更 Hook */
export function useLoginMutation() {
  const queryClient = useQueryClient()
  const setAuth = useAuthStore((s) => s.setAuth)
  return useMutation({
    mutationFn: loginWithPassword,
    onSuccess: (data) => {
      queryClient.clear()
      useAssistantStore.getState().resetAll()
      setAuth(data.access_token, data.user)
    },
  })
}

/** 演示账号切换 Hook */
export function useDemoSwitchMutation() {
  const queryClient = useQueryClient()
  const setAuth = useAuthStore((s) => s.setAuth)
  return useMutation({
    mutationFn: switchDemoAccount,
    onSuccess: (data) => {
      queryClient.clear()
      useAssistantStore.getState().resetAll()
      setAuth(data.access_token, data.user)
    },
  })
}
