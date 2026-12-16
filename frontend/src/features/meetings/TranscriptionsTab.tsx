import { useQueryClient } from '@tanstack/react-query'
import { FileText, Play, RotateCcw } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import { QueryErrorState } from '@/components/QueryErrorState'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { TranscriptEditorView } from '@/features/meetings/TranscriptEditorView'
import {
  useMaterialsQuery,
  useRetryTranscriptionMutation,
  useStartTranscriptionMutation,
  useTranscriptionsQuery,
} from '@/features/meetings/api'
import { toApiError } from '@/lib/apiError'
import { getCurrentSessionEpoch, isCurrentSessionEpoch } from '@/lib/session'
import type { MaterialTranscriptionStatus, TranscriptionTaskItem } from '@/types/meeting'

/** 转写任务 Tab 属性 */
interface TranscriptionsTabProps {
  meetingId: number
}

/** 任务状态展示标签与样式映射 */
const STATUS_META: Record<
  MaterialTranscriptionStatus,
  { label: string; variant: 'secondary' | 'default' | 'destructive' | 'outline' }
> = {
  none: { label: '未转写', variant: 'outline' },
  queued: { label: '排队中', variant: 'secondary' },
  running: { label: '转写中', variant: 'secondary' },
  completed: { label: '已完成', variant: 'default' },
  failed: { label: '失败', variant: 'destructive' },
}

/** 会议转写任务列表与逐字稿校对入口 Tab（轮询收敛后自动同步资料列表） */
export function TranscriptionsTab({ meetingId }: TranscriptionsTabProps) {
  const queryClient = useQueryClient()
  const materialsQuery = useMaterialsQuery(meetingId)
  const tasksQuery = useTranscriptionsQuery(meetingId)
  const startMutation = useStartTranscriptionMutation(meetingId)
  const retryMutation = useRetryTranscriptionMutation(meetingId)

  const [editingMaterialId, setEditingMaterialId] = useState<number | null>(null)
  const prevStatusByTaskIdRef = useRef<Map<number, MaterialTranscriptionStatus>>(new Map())

  // 按单任务 ID 追踪终态变化，任一任务完成/失败或与资料列表状态不一致时立即刷新资料缓存
  useEffect(() => {
    const list = tasksQuery.data
    if (!list) return

    const prevMap = prevStatusByTaskIdRef.current
    const materialStatusMap = new Map<number, MaterialTranscriptionStatus>(
      (materialsQuery.data ?? []).map((m) => [m.id, m.transcription_status]),
    )

    let shouldInvalidateMaterials = false
    for (const task of list) {
      const prevStatus = prevMap.get(task.id)
      const transitionedToTerminal =
        (prevStatus === 'queued' || prevStatus === 'running') &&
        (task.status === 'completed' || task.status === 'failed')
      const outOfSyncWithMaterial =
        (task.status === 'completed' || task.status === 'failed') &&
        materialStatusMap.has(task.material_id) &&
        materialStatusMap.get(task.material_id) !== task.status

      if (transitionedToTerminal || outOfSyncWithMaterial) {
        shouldInvalidateMaterials = true
      }
    }

    prevStatusByTaskIdRef.current = new Map(list.map((t) => [t.id, t.status]))

    if (shouldInvalidateMaterials) {
      void queryClient.invalidateQueries({ queryKey: ['materials', meetingId] })
    }
  }, [tasksQuery.data, materialsQuery.data, queryClient, meetingId])

  const mediaMaterials = (materialsQuery.data ?? []).filter(
    (m) => m.material_type === 'audio' || m.material_type === 'video',
  )
  const taskByMaterialId = new Map<number, TranscriptionTaskItem>(
    (tasksQuery.data ?? []).map((t) => [t.material_id, t]),
  )

  const editingMaterial =
    editingMaterialId !== null
      ? (mediaMaterials.find((m) => m.id === editingMaterialId) ?? null)
      : null

  if (editingMaterial) {
    const task = taskByMaterialId.get(editingMaterial.id)
    return (
      <TranscriptEditorView
        key={editingMaterial.id}
        meetingId={meetingId}
        material={editingMaterial}
        durationMs={task?.duration_ms ?? null}
        onBack={() => setEditingMaterialId(null)}
      />
    )
  }

  /** 发起单份音视频转写 */
  const handleStart = async (materialId: number) => {
    const epoch = getCurrentSessionEpoch()
    try {
      await startMutation.mutateAsync(materialId)
    } catch (error) {
      if (!isCurrentSessionEpoch(epoch)) return
      toast.error(toApiError(error, '发起转写失败，请确认任务状态后重试').message)
    }
  }

  /** 重试失败任务 */
  const handleRetry = async (taskId: number) => {
    const epoch = getCurrentSessionEpoch()
    try {
      await retryMutation.mutateAsync(taskId)
    } catch (error) {
      if (!isCurrentSessionEpoch(epoch)) return
      toast.error(toApiError(error, '重试转写失败，请稍后重试').message)
    }
  }

  if (materialsQuery.isLoading || tasksQuery.isLoading) {
    return (
      <div className="py-12 text-center text-sm text-muted-foreground">正在加载转写任务...</div>
    )
  }

  if (materialsQuery.isError || tasksQuery.isError) {
    const err = tasksQuery.error ?? materialsQuery.error
    return (
      <QueryErrorState
        bordered
        error={err}
        fallbackMessage="加载转写任务失败"
        onRetry={() => {
          void materialsQuery.refetch()
          void tasksQuery.refetch()
        }}
      />
    )
  }

  if (mediaMaterials.length === 0) {
    return (
      <div className="rounded-lg border border-dashed py-12 text-center text-sm text-muted-foreground">
        暂无音视频资料，请先在「资料管理」上传
      </div>
    )
  }

  return (
    <div className="flex flex-col gap-3">
      <div className="overflow-x-auto rounded-lg border">
        <table className="w-full text-left text-sm">
          <thead className="border-b bg-muted/40 text-xs text-muted-foreground">
            <tr>
              <th className="px-3.5 py-2.5 font-medium">文件名</th>
              <th className="px-3.5 py-2.5 font-medium">状态</th>
              <th className="px-3.5 py-2.5 font-medium">进度</th>
              <th className="px-3.5 py-2.5 font-medium">重试次数</th>
              <th className="px-3.5 py-2.5 text-right font-medium">操作</th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {mediaMaterials.map((material) => {
              const task = taskByMaterialId.get(material.id)
              const status: MaterialTranscriptionStatus = task?.status ?? 'none'
              const meta = STATUS_META[status]
              const progress = task?.progress ?? 0

              return (
                <tr key={material.id} className="hover:bg-muted/30">
                  <td className="max-w-[260px] truncate px-3.5 py-2.5 font-medium">
                    {material.original_filename}
                  </td>
                  <td className="px-3.5 py-2.5">
                    <div className="flex flex-col gap-1">
                      <Badge variant={meta.variant} className="w-fit">
                        {meta.label}
                      </Badge>
                      {status === 'failed' && task?.error_message && (
                        <span
                          className="max-w-[260px] truncate text-xs text-destructive"
                          title={task.error_message}
                        >
                          {task.error_message}
                        </span>
                      )}
                    </div>
                  </td>
                  <td className="px-3.5 py-2.5">
                    {status === 'queued' || status === 'running' ? (
                      <div className="flex items-center gap-2">
                        <div className="h-1.5 w-24 overflow-hidden rounded-full bg-muted">
                          <div
                            className="h-full bg-primary transition-all"
                            style={{ width: `${progress}%` }}
                          />
                        </div>
                        <span className="text-xs text-muted-foreground">{progress}%</span>
                      </div>
                    ) : status === 'completed' ? (
                      <span className="text-xs text-muted-foreground">100%</span>
                    ) : (
                      <span className="text-xs text-muted-foreground">-</span>
                    )}
                  </td>
                  <td className="px-3.5 py-2.5 text-muted-foreground">{task?.retry_count ?? 0}</td>
                  <td className="px-3.5 py-2.5 text-right">
                    {status === 'none' && (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={startMutation.isPending}
                        onClick={() => void handleStart(material.id)}
                      >
                        <Play className="h-3.5 w-3.5" />
                        发起转写
                      </Button>
                    )}
                    {status === 'failed' && task && (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={retryMutation.isPending}
                        onClick={() => void handleRetry(task.id)}
                      >
                        <RotateCcw className="h-3.5 w-3.5" />
                        重试
                      </Button>
                    )}
                    {status === 'completed' && (
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        onClick={() => setEditingMaterialId(material.id)}
                      >
                        <FileText className="h-3.5 w-3.5" />
                        查看逐字稿
                      </Button>
                    )}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}
