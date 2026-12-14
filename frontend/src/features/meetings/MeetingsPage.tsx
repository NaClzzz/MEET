import { Plus, Trash2 } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { MaterialsTab } from '@/features/meetings/MaterialsTab'
import { MeetingCreateDialog } from '@/features/meetings/MeetingCreateDialog'
import { MeetingInfoTab } from '@/features/meetings/MeetingInfoTab'
import { TranscriptionsTab } from '@/features/meetings/TranscriptionsTab'
import { MinutesTab } from '@/features/meetings/minutes/MinutesTab'
import {
  useDeleteMeetingMutation,
  useMeetingDetailQuery,
  useMeetingsQuery,
} from '@/features/meetings/api'
import { formatMeetingRange } from '@/features/meetings/utils'
import { cn } from '@/lib/utils'
import { useAuthStore } from '@/stores/authStore'

/** 会议工作台详情 Tab 配置 */
const MEETING_TABS = [
  { key: 'info', label: '信息编辑' },
  { key: 'materials', label: '资料管理' },
  { key: 'transcriptions', label: '转写任务' },
  { key: 'minutes', label: '会议纪要' },
] as const

/** 会议工作台 Tab URL Key 类型 */
type MeetingTabKey = (typeof MEETING_TABS)[number]['key']

/** 解析 URL 中的 meetingId 参数，仅接受正整数 */
function parseMeetingId(raw: string | null): number | null {
  if (!raw || !/^\d+$/.test(raw)) return null
  const num = Number(raw)
  return Number.isSafeInteger(num) && num > 0 ? num : null
}

/** 解析 URL 中的 tab 参数，非法值回落到 info */
function parseMeetingTab(raw: string | null): MeetingTabKey {
  return MEETING_TABS.some((item) => item.key === raw) ? (raw as MeetingTabKey) : 'info'
}

/** 会议工作台主内容（按用户 ID 挂载以在切换账号时重置局部状态） */
function MeetingsWorkbench() {
  const [searchParams, setSearchParams] = useSearchParams()
  const [searchText, setSearchText] = useState('')
  const [createOpen, setCreateOpen] = useState(false)
  const [deleteOpen, setDeleteOpen] = useState(false)

  const urlMeetingId = parseMeetingId(searchParams.get('meetingId'))
  const activeTab = parseMeetingTab(searchParams.get('tab'))

  const meetingsQuery = useMeetingsQuery(searchText)
  const meetings = meetingsQuery.data ?? []
  const deleteMutation = useDeleteMeetingMutation()

  const resolvedMeetingId = meetingsQuery.isLoading
    ? urlMeetingId
    : urlMeetingId !== null && meetings.some((m) => m.id === urlMeetingId)
      ? urlMeetingId
      : (meetings[0]?.id ?? null)

  /** 统一更新 URL 中的 meetingId 与 tab 查询参数 */
  const updateUrlState = (
    next: { meetingId?: number | null; tab?: MeetingTabKey },
    replace = false,
  ) => {
    const params = new URLSearchParams(searchParams)
    if (next.meetingId !== undefined) {
      if (next.meetingId !== null) {
        params.set('meetingId', String(next.meetingId))
      } else {
        params.delete('meetingId')
      }
    }
    if (next.tab !== undefined) {
      params.set('tab', next.tab)
    }
    setSearchParams(params, { replace })
  }

  useEffect(() => {
    if (!meetingsQuery.isSuccess) return
    const expectedMeetingId = resolvedMeetingId !== null ? String(resolvedMeetingId) : null
    const currentMeetingParam = searchParams.get('meetingId')
    const currentTabParam = searchParams.get('tab')
    if (currentMeetingParam === expectedMeetingId && currentTabParam === activeTab) {
      return
    }
    const next = new URLSearchParams(searchParams)
    if (expectedMeetingId !== null) {
      next.set('meetingId', expectedMeetingId)
    } else {
      next.delete('meetingId')
    }
    next.set('tab', activeTab)
    setSearchParams(next, { replace: true })
  }, [meetingsQuery.isSuccess, resolvedMeetingId, activeTab, searchParams, setSearchParams])

  const detailQuery = useMeetingDetailQuery(resolvedMeetingId)
  const activeMeeting = detailQuery.data ?? meetings.find((m) => m.id === resolvedMeetingId) ?? null

  /** 确认删除当前会议 */
  const handleConfirmDelete = async () => {
    if (!activeMeeting) return
    await deleteMutation.mutateAsync(activeMeeting.id)
    setDeleteOpen(false)
    updateUrlState({ meetingId: null, tab: activeTab }, true)
  }

  return (
    <div className="flex min-h-0 flex-1">
      <aside className="flex w-[272px] shrink-0 flex-col border-r">
        <div className="flex gap-2 border-b p-3">
          <Input
            value={searchText}
            onChange={(e) => setSearchText(e.target.value)}
            placeholder="搜索会议"
          />
          <Button size="sm" onClick={() => setCreateOpen(true)}>
            <Plus className="h-3.5 w-3.5" />
            新建
          </Button>
        </div>

        <div className="flex-1 overflow-y-auto p-2">
          {meetingsQuery.isLoading ? (
            <div className="py-10 text-center text-sm text-muted-foreground">正在加载...</div>
          ) : meetings.length === 0 ? (
            <div className="py-10 text-center text-sm text-muted-foreground">暂无会议</div>
          ) : (
            <div className="flex flex-col gap-1">
              {meetings.map((item) => {
                const isSelected = item.id === resolvedMeetingId
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => updateUrlState({ meetingId: item.id, tab: activeTab })}
                    className={cn(
                      'flex w-full cursor-pointer flex-col gap-1 rounded-md px-3 py-2 text-left transition-colors',
                      isSelected ? 'bg-accent text-accent-foreground' : 'hover:bg-muted/60',
                    )}
                  >
                    <span className="truncate text-sm font-medium">{item.title}</span>
                    <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
                      <span className="truncate">
                        {formatMeetingRange(item.start_time, item.end_time)}
                      </span>
                      <Badge variant="secondary" className="shrink-0">
                        {item.material_count} 资料
                      </Badge>
                    </div>
                  </button>
                )
              })}
            </div>
          )}
        </div>
      </aside>

      {activeMeeting ? (
        <Tabs
          value={activeTab}
          onValueChange={(value) =>
            updateUrlState({ meetingId: resolvedMeetingId, tab: value as MeetingTabKey })
          }
          className="flex min-w-0 flex-1 flex-col gap-0"
        >
          <div className="border-b px-5 pt-3.5">
            <div className="flex items-center justify-between gap-3">
              <div className="flex min-w-0 items-center gap-2">
                <h2 className="truncate text-base font-semibold">{activeMeeting.title}</h2>
                <Badge variant="secondary">{activeMeeting.material_count} 份资料</Badge>
              </div>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="shrink-0 text-destructive hover:text-destructive"
                onClick={() => setDeleteOpen(true)}
              >
                <Trash2 className="h-3.5 w-3.5" />
                删除
              </Button>
            </div>

            <div className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
              <span>{formatMeetingRange(activeMeeting.start_time, activeMeeting.end_time)}</span>
              {activeMeeting.host && <span>主持人：{activeMeeting.host}</span>}
              {activeMeeting.participants && <span>参会人：{activeMeeting.participants}</span>}
            </div>

            <TabsList variant="line" className="mt-2 h-9 px-0">
              {MEETING_TABS.map((tab) => (
                <TabsTrigger key={tab.key} value={tab.key} className="cursor-pointer px-3">
                  {tab.label}
                </TabsTrigger>
              ))}
            </TabsList>
          </div>

          <TabsContent value="info" className="min-h-0 flex-1 overflow-y-auto p-6">
            <MeetingInfoTab key={activeMeeting.id} meeting={activeMeeting} />
          </TabsContent>

          <TabsContent value="materials" className="min-h-0 flex-1 overflow-y-auto p-6">
            <MaterialsTab
              meetingId={activeMeeting.id}
              onOpenTranscriptions={() =>
                updateUrlState({ meetingId: activeMeeting.id, tab: 'transcriptions' })
              }
            />
          </TabsContent>

          <TabsContent value="transcriptions" className="min-h-0 flex-1 overflow-y-auto p-6">
            <TranscriptionsTab key={activeMeeting.id} meetingId={activeMeeting.id} />
          </TabsContent>

          <TabsContent value="minutes" className="flex min-h-0 flex-1 flex-col overflow-hidden p-0">
            <MinutesTab
              key={activeMeeting.id}
              meetingId={activeMeeting.id}
              onOpenMaterials={() =>
                updateUrlState({ meetingId: activeMeeting.id, tab: 'materials' })
              }
              onOpenTranscriptions={() =>
                updateUrlState({ meetingId: activeMeeting.id, tab: 'transcriptions' })
              }
            />
          </TabsContent>
        </Tabs>
      ) : (
        <div className="flex flex-1 items-center justify-center p-6 text-sm text-muted-foreground">
          选择或新建会议
        </div>
      )}

      <MeetingCreateDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        onCreated={(newId) => {
          updateUrlState({ meetingId: newId, tab: 'materials' })
        }}
      />

      <Dialog open={deleteOpen} onOpenChange={setDeleteOpen}>
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle>删除会议</DialogTitle>
          </DialogHeader>
          <p className="text-sm text-muted-foreground">
            确认删除「{activeMeeting?.title}」及其全部关联资料？删除后不可恢复。
          </p>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setDeleteOpen(false)}>
              取消
            </Button>
            <Button
              type="button"
              variant="destructive"
              disabled={deleteMutation.isPending}
              onClick={handleConfirmDelete}
            >
              {deleteMutation.isPending ? '删除中...' : '确认删除'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}

/** 会议工作台一级视图（左侧会议列表 + 右侧四 Tab） */
export function MeetingsPage() {
  const userId = useAuthStore((s) => s.user?.id ?? 'anon')
  return <MeetingsWorkbench key={userId} />
}
