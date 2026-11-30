import { Navigate, Outlet } from 'react-router'
import { useAuthStore } from '@/stores/authStore'

/** 受保护路由守卫：未登录时重定向至 /login */
export function ProtectedRoute() {
  const token = useAuthStore((s) => s.token)
  if (!token) {
    return <Navigate to="/login" replace />
  }
  return <Outlet />
}
