import { LogOut, RefreshCw } from 'lucide-react'
import { useLocation, useNavigate } from 'react-router'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { useDemoSwitchMutation, useDemoUsersQuery } from '@/features/auth/api'
import { toApiError } from '@/lib/apiError'
import { getCurrentSessionEpoch, invalidateSession, isCurrentSessionEpoch } from '@/lib/session'
import { useAuthStore } from '@/stores/authStore'

/** 顶栏演示账号快速切换与退出控件 */
export function AccountSwitcher() {
  const navigate = useNavigate()
  const location = useLocation()
  const user = useAuthStore((s) => s.user)
  const demoUsersQuery = useDemoUsersQuery()
  const demoSwitchMutation = useDemoSwitchMutation()

  /** 切换到另一个演示账号 */
  const handleSwitch = async () => {
    if (demoSwitchMutation.isPending) return
    const epoch = getCurrentSessionEpoch()
    let list = demoUsersQuery.data ?? []
    if (list.length === 0) {
      const refetched = await demoUsersQuery.refetch()
      if (!isCurrentSessionEpoch(epoch)) return
      if (refetched.isError) {
        toast.error(toApiError(refetched.error, '获取演示账号列表失败').message)
        return
      }
      list = refetched.data ?? []
      if (list.length === 0) {
        toast.error('当前无可用的演示账号')
        return
      }
    }

    const next = list.find((item) => item.username !== user?.username) ?? list[0]
    try {
      await demoSwitchMutation.mutateAsync(next.username)
      // 仅当本次切换实际生效（未在途被退出或其他操作抢占）时执行路由复位
      const current = useAuthStore.getState()
      if (current.token && current.user?.username === next.username) {
        if (location.pathname === '/meetings') {
          void navigate('/meetings', { replace: true })
        }
      }
    } catch (error) {
      if (!isCurrentSessionEpoch(epoch)) return
      toast.error(toApiError(error, '切换演示账号失败，请稍后重试').message)
    }
  }

  /** 退出登录并返回登录页（复用统一会话清理入口） */
  const handleLogout = () => {
    invalidateSession()
    void navigate('/login', { replace: true })
  }

  return (
    <div className="flex items-center gap-2">
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={demoSwitchMutation.isPending}
        onClick={() => void handleSwitch()}
        title="切换演示账号"
      >
        <RefreshCw className="h-3.5 w-3.5" />
        <span>{user?.display_name ?? user?.username ?? '...'}</span>
      </Button>
      <Button
        type="button"
        variant="ghost"
        size="icon"
        disabled={demoSwitchMutation.isPending}
        onClick={handleLogout}
        title="退出登录"
      >
        <LogOut className="h-4 w-4" />
      </Button>
    </div>
  )
}
