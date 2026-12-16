import { useMutation, useQuery } from '@tanstack/react-query'
import { http } from '@/lib/http'
import { establishAuthSession, getCurrentSessionEpoch, isCurrentSessionEpoch } from '@/lib/session'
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

/** 登录变更 Hook（捕获发起代次，避免迟到回调覆盖用户后续退出或切换） */
export function useLoginMutation() {
  return useMutation({
    mutationFn: loginWithPassword,
    onMutate: () => ({ epoch: getCurrentSessionEpoch() }),
    onSuccess: (data, _variables, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      establishAuthSession(data.access_token, data.user)
    },
  })
}

/** 演示账号切换 Hook（捕获发起代次，避免迟到回调覆盖用户后续退出或再次切换） */
export function useDemoSwitchMutation() {
  return useMutation({
    mutationFn: switchDemoAccount,
    onMutate: () => ({ epoch: getCurrentSessionEpoch() }),
    onSuccess: (data, _variables, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      establishAuthSession(data.access_token, data.user)
    },
  })
}
