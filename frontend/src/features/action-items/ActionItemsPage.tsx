import { ArrowUpRight, Check, Plus, Trash2, X } from 'lucide-react'
import { useState, type FormEvent } from 'react'
import { Link } from 'react-router'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import {
  useActionItemGroupsQuery,
  useCreateActionItemMutation,
  useDeleteActionItemMutation,
  useUpdateActionItemStatusMutation,
} from '@/features/action-items/api'
import { formatMeetingRange } from '@/features/meetings/utils'
import { cn } from '@/lib/utils'
import type { ActionItemStatus } from '@/types/actionItem'

/** 行内新增待办草稿状态 */
interface DraftActionItem {
  title: string
  assignee: string
  dueDate: string
}

/** 空白行内新增草稿 */
const EMPTY_DRAFT: DraftActionItem = {
  title: '',
  assignee: '',
  dueDate: '',
}

/** 待办总览一级视图（按会议分组展示全部已归档待办，支持勾选、新增、删除与跳转原会议纪要） */
export function ActionItemsPage() {
  const groupsQuery = useActionItemGroupsQuery()
  const createMutation = useCreateActionItemMutation()
  const toggleMutation = useUpdateActionItemStatusMutation()
  const deleteMutation = useDeleteActionItemMutation()

  const [addingMeetingId, setAddingMeetingId] = useState<number | null>(null)
  const [draft, setDraft] = useState<DraftActionItem>(EMPTY_DRAFT)
  const groups = groupsQuery.data ?? []

  /** 切换单条待办的完成状态 */
  const handleToggleStatus = (actionItemId: number, checked: boolean) => {
    const nextStatus: ActionItemStatus = checked ? 'completed' : 'pending'
    toggleMutation.mutate({ actionItemId, status: nextStatus })
  }

  /** 打开指定会议的行内新增输入行 */
  const handleOpenAdd = (meetingId: number) => {
    setAddingMeetingId(meetingId)
    setDraft(EMPTY_DRAFT)
  }

  /** 关闭行内新增输入行并清空草稿 */
  const handleCancelAdd = () => {
    setAddingMeetingId(null)
    setDraft(EMPTY_DRAFT)
  }

  /** 提交指定会议的新增待办条目 */
  const handleCreateSubmit = async (e: FormEvent, meetingId: number) => {
    e.preventDefault()
    const title = draft.title.trim()
    if (!title || createMutation.isPending) return
    await createMutation.mutateAsync({
      meeting_id: meetingId,
      title,
      assignee: draft.assignee.trim() || null,
      due_date: draft.dueDate.trim() || null,
    })
    handleCancelAdd()
  }

  /** 删除单条待办条目 */
  const handleDeleteItem = (actionItemId: number, meetingId: number) => {
    deleteMutation.mutate({ actionItemId, meetingId })
  }

  const mutationError =
    createMutation.isError || toggleMutation.isError || deleteMutation.isError

  return (
    <div className="flex-1 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-4xl flex-col gap-6 p-6">
        {mutationError && (
          <div className="rounded-md border border-destructive/30 bg-destructive/10 px-3.5 py-2 text-xs text-destructive">
            操作失败，请重试
          </div>
        )}

        {groupsQuery.isLoading ? (
          <div className="flex flex-col gap-6">
            {[0, 1].map((idx) => (
              <div key={idx} className="flex flex-col gap-2">
                <Skeleton className="h-4 w-56" />
                <div className="divide-y rounded-lg border">
                  <div className="flex items-center gap-3 px-4 py-3">
                    <Skeleton className="h-4 w-4 rounded" />
                    <Skeleton className="h-4 w-2/3" />
                  </div>
                  <div className="flex items-center gap-3 px-4 py-3">
                    <Skeleton className="h-4 w-4 rounded" />
                    <Skeleton className="h-4 w-1/2" />
                  </div>
                </div>
              </div>
            ))}
          </div>
        ) : groupsQuery.isError ? (
          <div className="py-16 text-center text-sm text-destructive">待办加载失败</div>
        ) : groups.length === 0 ? (
          <div className="py-16 text-center text-sm text-muted-foreground">暂无待办事项</div>
        ) : (
          groups.map((group) => {
            const minutesLink = `/meetings?meetingId=${group.meeting_id}&tab=minutes`
            const timeRange =
              group.meeting_start_time || group.meeting_end_time
                ? formatMeetingRange(group.meeting_start_time, group.meeting_end_time)
                : null
            const isAdding = addingMeetingId === group.meeting_id

            return (
              <section key={group.meeting_id} className="flex flex-col gap-2">
                <div className="flex items-center justify-between gap-3 px-1 text-xs text-muted-foreground">
                  <div className="flex min-w-0 items-center gap-2">
                    <span className="truncate font-medium text-foreground/85">
                      {group.meeting_title}
                    </span>
                    {timeRange && <span className="shrink-0">{timeRange}</span>}
                    {group.meeting_host && (
                      <span className="shrink-0">主持人：{group.meeting_host}</span>
                    )}
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      className="h-5 w-5 shrink-0 cursor-pointer text-muted-foreground hover:text-foreground"
                      onClick={() => handleOpenAdd(group.meeting_id)}
                      title="添加待办"
                      aria-label="添加待办"
                    >
                      <Plus className="h-3.5 w-3.5" />
                    </Button>
                  </div>

                  <Link
                    to={minutesLink}
                    className="inline-flex shrink-0 items-center gap-0.5 transition-colors hover:text-foreground"
                  >
                    <span>会议纪要</span>
                    <ArrowUpRight className="h-3.5 w-3.5" />
                  </Link>
                </div>

                <div className="divide-y rounded-lg border bg-card">
                  {group.items.map((item) => {
                    const isCompleted = item.status === 'completed'
                    return (
                      <div
                        key={item.id}
                        className="group flex items-center justify-between gap-4 px-4 py-3 text-sm transition-colors hover:bg-muted/30"
                      >
                        <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-3">
                          <Checkbox
                            checked={isCompleted}
                            onCheckedChange={(checked) =>
                              handleToggleStatus(item.id, Boolean(checked))
                            }
                          />
                          <span
                            className={cn(
                              'min-w-0 break-words leading-5',
                              isCompleted && 'text-muted-foreground line-through',
                            )}
                          >
                            {item.title}
                          </span>
                        </label>

                        <div className="flex shrink-0 items-center gap-3 text-xs text-muted-foreground">
                          {item.assignee && <span>{item.assignee}</span>}
                          {item.due_date && <span>{item.due_date}</span>}
                          <Button
                            type="button"
                            variant="ghost"
                            size="icon"
                            className="h-6 w-6 cursor-pointer text-muted-foreground/70 opacity-0 transition-opacity group-hover:opacity-100 hover:text-destructive focus-visible:opacity-100"
                            onClick={() => handleDeleteItem(item.id, group.meeting_id)}
                            title="删除待办"
                            aria-label="删除待办"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </Button>
                        </div>
                      </div>
                    )
                  })}

                  {isAdding && (
                    <form
                      onSubmit={(e) => {
                        void handleCreateSubmit(e, group.meeting_id)
                      }}
                      onKeyDown={(e) => {
                        if (e.key === 'Escape') {
                          handleCancelAdd()
                        }
                      }}
                      className="flex flex-wrap items-center gap-2 px-4 py-2.5 sm:flex-nowrap"
                    >
                      <Input
                        autoFocus
                        value={draft.title}
                        onChange={(e) =>
                          setDraft((prev) => ({ ...prev, title: e.target.value }))
                        }
                        placeholder="待办事项"
                        className="h-8 min-w-0 flex-1 text-sm"
                        disabled={createMutation.isPending}
                      />
                      <Input
                        value={draft.assignee}
                        onChange={(e) =>
                          setDraft((prev) => ({ ...prev, assignee: e.target.value }))
                        }
                        placeholder="负责人"
                        className="h-8 w-24 shrink-0 text-xs"
                        disabled={createMutation.isPending}
                      />
                      <Input
                        value={draft.dueDate}
                        onChange={(e) =>
                          setDraft((prev) => ({ ...prev, dueDate: e.target.value }))
                        }
                        placeholder="截止时间"
                        className="h-8 w-28 shrink-0 text-xs"
                        disabled={createMutation.isPending}
                      />
                      <Button
                        type="submit"
                        size="icon"
                        className="h-8 w-8 shrink-0 cursor-pointer"
                        disabled={!draft.title.trim() || createMutation.isPending}
                        title="确认添加"
                        aria-label="确认添加"
                      >
                        <Check className="h-3.5 w-3.5" />
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        className="h-8 w-8 shrink-0 cursor-pointer"
                        onClick={handleCancelAdd}
                        disabled={createMutation.isPending}
                        title="取消"
                        aria-label="取消"
                      >
                        <X className="h-3.5 w-3.5" />
                      </Button>
                    </form>
                  )}
                </div>
              </section>
            )
          })
        )}
      </div>
    </div>
  )
}
