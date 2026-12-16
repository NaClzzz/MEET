import { RefreshCw } from 'lucide-react'
import { useEffect } from 'react'
import { NavLink, Outlet } from 'react-router'
import { Button } from '@/components/ui/button'
import { AccountSwitcher } from '@/features/auth/AccountSwitcher'
import { useCurrentUserQuery } from '@/features/auth/api'
import { ApiError, toApiError } from '@/lib/apiError'
import { cn } from '@/lib/utils'
import { useAuthStore } from '@/stores/authStore'

/** 顶栏一级导航项定义 */
const NAV_ITEMS = [
  { to: '/meetings', label: '会议工作台' },
  { to: '/action-items', label: '待办总览' },
  { to: '/assistant', label: 'AI 助手' },
  { to: '/observability', label: '运行观测' },
] as const

/** 四视图共享主布局（52px 顶栏 + 主内容区 + auth/me 网络/服务端异常恢复条） */
export function AppLayout() {
  const token = useAuthStore((s) => s.token)
  const setUser = useAuthStore((s) => s.setUser)
  const meQuery = useCurrentUserQuery(Boolean(token))

  useEffect(() => {
    if (meQuery.data) {
      setUser(meQuery.data)
    }
  }, [meQuery.data, setUser])

  const showProfileRecoveryBanner =
    Boolean(token) &&
    meQuery.isError &&
    !(meQuery.error instanceof ApiError && meQuery.error.status === 401)

  return (
    <div className="flex h-screen flex-col overflow-hidden bg-background">
      <header className="flex h-[52px] shrink-0 items-center gap-6 border-b px-4">
        <span className="font-bold tracking-wider">MEET</span>
        <nav className="flex flex-1 items-center gap-1">
          {NAV_ITEMS.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              className={({ isActive }) =>
                cn(
                  'rounded-md px-3.5 py-1.5 text-sm transition-colors',
                  isActive
                    ? 'bg-muted font-medium text-foreground'
                    : 'text-muted-foreground hover:bg-muted/60 hover:text-foreground',
                )
              }
            >
              {item.label}
            </NavLink>
          ))}
        </nav>
        <AccountSwitcher />
      </header>
      {showProfileRecoveryBanner && (
        <div className="flex shrink-0 items-center justify-between gap-3 border-b bg-destructive/10 px-4 py-1.5 text-xs text-destructive">
          <span className="truncate">
            用户信息同步失败：{toApiError(meQuery.error, '无法连接服务端').message}
          </span>
          <Button type="button" variant="outline" size="xs" onClick={() => void meQuery.refetch()}>
            <RefreshCw className="h-3 w-3" />
            重试
          </Button>
        </div>
      )}
      <main className="flex min-h-0 flex-1">
        <Outlet />
      </main>
    </div>
  )
}
