import { FileText, Play, RotateCcw } from 'lucide-react'
import { useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { TranscriptEditorView } from '@/features/meetings/TranscriptEditorView'
import {
  useMaterialsQuery,
  useRetryTranscriptionMutation,
  useStartTranscriptionMutation,
  useTranscriptionsQuery,
} from '@/features/meetings/api'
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

/** 会议转写任务列表与逐字稿校对入口 Tab */
export function TranscriptionsTab({ meetingId }: TranscriptionsTabProps) {
  const materialsQuery = useMaterialsQuery(meetingId)
  const tasksQuery = useTranscriptionsQuery(meetingId)
  const startMutation = useStartTranscriptionMutation(meetingId)
  const retryMutation = useRetryTranscriptionMutation(meetingId)

  const [editingMaterialId, setEditingMaterialId] = useState<number | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)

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
    setActionError(null)
    try {
      await startMutation.mutateAsync(materialId)
    } catch {
      setActionError('发起转写失败，请确认任务状态后重试')
    }
  }

  /** 重试失败任务 */
  const handleRetry = async (taskId: number) => {
    setActionError(null)
    try {
      await retryMutation.mutateAsync(taskId)
    } catch {
      setActionError('重试转写失败，请稍后重试')
    }
  }

  if (materialsQuery.isLoading || tasksQuery.isLoading) {
    return (
      <div className="py-12 text-center text-sm text-muted-foreground">正在加载转写任务...</div>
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
      {actionError && <div className="text-xs text-destructive">{actionError}</div>}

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
                        <span className="max-w-[260px] truncate text-xs text-destructive">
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
