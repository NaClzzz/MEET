import ky, { TimeoutError, isHTTPError } from 'ky'
import { toast } from 'sonner'
import { ApiError, parseErrorEnvelopeData, toApiError } from '@/lib/apiError'
import { getCurrentSessionEpoch, invalidateSession } from '@/lib/session'
import { useAuthStore } from '@/stores/authStore'

/** 不触发业务登录态清理的认证接口路径片段 */
function isCredentialAuthRequest(url: string): boolean {
  return url.includes('/auth/login') || url.includes('/auth/demo-switch')
}

/** 统一 API 请求客户端（自动附带 JWT、按会话代次隔离 401、禁用默认重试并归一化为 ApiError） */
export const http = ky.create({
  prefix: '/api/v1',
  timeout: 30_000,
  retry: 0,
  hooks: {
    beforeRequest: [
      ({ request, options }) => {
        const ctx = options.context as Record<string, unknown>
        ctx.sessionEpoch = getCurrentSessionEpoch()

        const token = useAuthStore.getState().token
        if (token) {
          request.headers.set('Authorization', `Bearer ${token}`)
        }
      },
    ],
    afterResponse: [
      ({ request, options, response }) => {
        if (response.status === 401 && !isCredentialAuthRequest(request.url)) {
          const ctx = options.context as Record<string, unknown>
          const requestEpoch = typeof ctx.sessionEpoch === 'number' ? ctx.sessionEpoch : undefined
          const didInvalidate = invalidateSession(requestEpoch)
          if (didInvalidate) {
            toast.error('登录状态已失效，请重新登录')
          }
        }
      },
    ],
    beforeError: [
      ({ error }) => {
        if (error instanceof ApiError) {
          return error
        }
        if (isHTTPError(error)) {
          return parseErrorEnvelopeData(
            error.data,
            error.response.status,
            undefined,
            error.response.headers.get('X-Request-Id'),
          )
        }
        if (error instanceof TimeoutError) {
          return new ApiError({
            status: null,
            code: 'TIMEOUT',
            message: '请求超时，请稍后确认最新状态或重试',
            kind: 'timeout',
          })
        }
        return toApiError(error)
      },
    ],
  },
})
