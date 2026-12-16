import { QueryClient } from '@tanstack/react-query'
import { isAbortApiError, isTerminalClientError } from '@/lib/apiError'

/** 全局共享 TanStack Query 客户端（4xx 与取消错误禁用重试，其余最多重试 1 次） */
export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,
      refetchOnWindowFocus: false,
      retry: (failureCount, error) => {
        if (isAbortApiError(error) || isTerminalClientError(error)) {
          return false
        }
        return failureCount < 1
      },
    },
  },
})
