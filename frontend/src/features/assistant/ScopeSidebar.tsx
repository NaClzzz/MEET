import { Layers, Plus } from 'lucide-react'
import { Link } from 'react-router'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Skeleton } from '@/components/ui/skeleton'
import { cn } from '@/lib/utils'
import type { ChatMeetingScopeItem } from '@/types/chat'

/** 左侧知识范围栏组件属性 */
interface ScopeSidebarProps {
  meetings: ChatMeetingScopeItem[]
  isLoading: boolean
  isError: boolean
  selectedMeetingIds: number[]
  canResetChat: boolean
  onNewChat: () => void
  onSelectAll: () => void
  onToggleMeeting: (meetingId: number) => void
  onRetry: () => void
}

/** AI 助手左侧边栏（新对话触发 + 已归档会议范围选择） */
export function ScopeSidebar({
  meetings,
  isLoading,
  isError,
  selectedMeetingIds,
  canResetChat,
  onNewChat,
  onSelectAll,
  onToggleMeeting,
  onRetry,
}: ScopeSidebarProps) {
  const isAllSelected = selectedMeetingIds.length === 0

  return (
    <aside className="flex w-[240px] shrink-0 flex-col border-r bg-background">
      <div className="border-b p-3">
        <Button
          type="button"
          className="w-full"
          size="sm"
          variant={canResetChat ? 'default' : 'outline'}
          onClick={onNewChat}
        >
          <Plus className="h-3.5 w-3.5" />
          新对话
        </Button>
      </div>

      <div className="flex min-h-0 flex-1 flex-col overflow-y-auto p-2">
        {isLoading ? (
          <div className="flex flex-col gap-2 p-1">
            <Skeleton className="h-8 w-full" />
            <Skeleton className="h-8 w-full" />
            <Skeleton className="h-8 w-full" />
          </div>
        ) : isError ? (
          <div className="flex flex-1 flex-col items-center justify-center gap-2 p-4 text-center text-sm text-muted-foreground">
            <span>加载已归档会议失败</span>
            <Button type="button" size="xs" variant="outline" onClick={onRetry}>
              重试
            </Button>
          </div>
        ) : meetings.length === 0 ? (
          <div className="flex flex-1 flex-col items-center justify-center gap-3 p-4 text-center">
            <span className="text-sm text-muted-foreground">暂无已归档会议</span>
            <Link
              to="/meetings"
              className="inline-flex h-7 items-center rounded-md border px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-muted"
            >
              前往会议工作台
            </Link>
          </div>
        ) : (
          <div className="flex flex-col gap-1">
            <button
              type="button"
              onClick={onSelectAll}
              className={cn(
                'flex w-full items-center justify-between gap-2 rounded-md px-2.5 py-2 text-left text-sm transition-colors',
                isAllSelected
                  ? 'bg-secondary font-medium text-foreground'
                  : 'text-muted-foreground hover:bg-muted/60 hover:text-foreground',
              )}
            >
              <span className="flex min-w-0 items-center gap-2">
                <Layers className="h-3.5 w-3.5 shrink-0" />
                <span className="truncate">全部已归档会议</span>
              </span>
              <Badge variant="secondary" className="shrink-0 text-[11px]">
                {meetings.length}
              </Badge>
            </button>

            <div className="mt-1 flex flex-col gap-0.5">
              {meetings.map((meeting) => {
                const checked = selectedMeetingIds.includes(meeting.id)
                return (
                  <label
                    key={meeting.id}
                    className={cn(
                      'flex cursor-pointer items-center gap-2 rounded-md px-2.5 py-1.5 text-sm transition-colors hover:bg-muted/60',
                      checked && 'bg-muted/70 text-foreground',
                    )}
                  >
                    <Checkbox
                      checked={checked}
                      onCheckedChange={() => onToggleMeeting(meeting.id)}
                      aria-label={meeting.title}
                    />
                    <span className="min-w-0 flex-1 truncate" title={meeting.title}>
                      {meeting.title}
                    </span>
                  </label>
                )
              })}
            </div>
          </div>
        )}
      </div>
    </aside>
  )
}
