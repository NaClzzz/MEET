import { useQueryClient } from '@tanstack/react-query'
import { LogOut, RefreshCw } from 'lucide-react'
import { useLocation, useNavigate } from 'react-router'
import { Button } from '@/components/ui/button'
import { useDemoSwitchMutation, useDemoUsersQuery } from '@/features/auth/api'
import { useAssistantStore } from '@/stores/assistantStore'
import { useAuthStore } from '@/stores/authStore'

/** 顶栏演示账号快速切换与退出控件 */
export function AccountSwitcher() {
  const navigate = useNavigate()
  const location = useLocation()
  const queryClient = useQueryClient()
  const user = useAuthStore((s) => s.user)
  const clearAuth = useAuthStore((s) => s.clearAuth)
  const demoUsersQuery = useDemoUsersQuery()
  const demoSwitchMutation = useDemoSwitchMutation()

  /** 切换到另一个演示账号 */
  const handleSwitch = async () => {
    const list = demoUsersQuery.data ?? []
    if (list.length === 0) return
    const next = list.find((item) => item.username !== user?.username) ?? list[0]
    await demoSwitchMutation.mutateAsync(next.username)
    if (location.pathname === '/meetings') {
      void navigate('/meetings', { replace: true })
    }
  }

  /** 退出登录并返回登录页 */
  const handleLogout = () => {
    queryClient.clear()
    useAssistantStore.getState().resetAll()
    clearAuth()
    void navigate('/login', { replace: true })
  }

  return (
    <div className="flex items-center gap-2">
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={demoSwitchMutation.isPending}
        onClick={handleSwitch}
        title="切换演示账号"
      >
        <RefreshCw className="h-3.5 w-3.5" />
        <span>{user?.display_name ?? user?.username ?? '...'}</span>
      </Button>
      <Button type="button" variant="ghost" size="icon" onClick={handleLogout} title="退出登录">
        <LogOut className="h-4 w-4" />
      </Button>
    </div>
  )
}
