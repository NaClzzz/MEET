import { useEffect } from 'react'
import { NavLink, Outlet } from 'react-router'
import { AccountSwitcher } from '@/features/auth/AccountSwitcher'
import { useCurrentUserQuery } from '@/features/auth/api'
import { cn } from '@/lib/utils'
import { useAuthStore } from '@/stores/authStore'

/** 顶栏一级导航项定义 */
const NAV_ITEMS = [
  { to: '/meetings', label: '会议工作台' },
  { to: '/action-items', label: '待办总览' },
  { to: '/assistant', label: 'AI 助手' },
  { to: '/observability', label: '运行观测' },
] as const

/** 四视图共享主布局（52px 顶栏 + 主内容区） */
export function AppLayout() {
  const token = useAuthStore((s) => s.token)
  const setUser = useAuthStore((s) => s.setUser)
  const meQuery = useCurrentUserQuery(Boolean(token))

  useEffect(() => {
    if (meQuery.data) {
      setUser(meQuery.data)
    }
  }, [meQuery.data, setUser])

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
      <main className="flex min-h-0 flex-1">
        <Outlet />
      </main>
    </div>
  )
}
