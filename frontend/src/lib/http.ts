import ky from 'ky'
import { useAuthStore } from '@/stores/authStore'

/** 统一 API 请求客户端（自动附带 JWT 并处理 401） */
export const http = ky.create({
  prefix: '/api/v1',
  hooks: {
    beforeRequest: [
      ({ request }) => {
        const token = useAuthStore.getState().token
        if (token) {
          request.headers.set('Authorization', `Bearer ${token}`)
        }
      },
    ],
    afterResponse: [
      ({ response }) => {
        if (response.status === 401) {
          useAuthStore.getState().clearAuth()
        }
      },
    ],
  },
})
