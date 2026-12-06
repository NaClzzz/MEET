import { AlertCircle, RefreshCw, Sparkles } from 'lucide-react'
import { useMemo, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Separator } from '@/components/ui/separator'
import { Skeleton } from '@/components/ui/skeleton'
import { useMaterialsQuery } from '@/features/meetings/api'
import { MinutesEditorView } from '@/features/meetings/minutes/MinutesEditorView'
import { MinutesGenerateDialog } from '@/features/meetings/minutes/MinutesGenerateDialog'
import { MinutesMaterialSelector } from '@/features/meetings/minutes/MinutesMaterialSelector'
import { MinutesReadView } from '@/features/meetings/minutes/MinutesReadView'
import { MinutesToolbar } from '@/features/meetings/minutes/MinutesToolbar'
import {
  extractApiErrorMessage,
  getReadyMaterials,
  useArchiveMinutesMutation,
  useDeleteMinutesMutation,
  useGenerateMinutesMutation,
  useMinutesQuery,
  useUnarchiveMinutesMutation,
  useUpdateMinutesMutation,
} from '@/features/meetings/minutes/api'
import type { MinutesUpdateInput } from '@/types/meeting'

/** 会议纪要 Tab 属性 */
interface MinutesTabProps {
  meetingId: number
  onOpenMaterials: () => void
  onOpenTranscriptions: () => void
}

/** 纪要生成中骨架屏占位（呼应四段式文档布局） */
function MinutesGeneratingSkeleton() {
  return (
    <div className="flex flex-col gap-7 pt-2">
      <div className="flex flex-col gap-2.5">
        <Skeleton className="h-5 w-24" />
        <Skeleton className="h-4 w-full" />
        <Skeleton className="h-4 w-5/6" />
        <Skeleton className="h-4 w-2/3" />
      </div>

      <div className="flex flex-col gap-3">
        <Skeleton className="h-5 w-28" />
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          <Skeleton className="h-24 rounded-xl" />
          <Skeleton className="h-24 rounded-xl" />
        </div>
      </div>

      <div className="flex flex-col gap-2.5">
        <Skeleton className="h-5 w-24" />
        <Skeleton className="h-20 rounded-lg" />
      </div>

      <Separator />

      <div className="flex flex-col gap-3">
        <Skeleton className="h-5 w-28" />
        <Skeleton className="h-4 w-full" />
        <Skeleton className="h-4 w-11/12" />
        <Skeleton className="h-4 w-4/5" />
      </div>
    </div>
  )
}

/** 会议工作台 Tab 4：会议纪要生成、阅读、条目编辑与归档 */
export function MinutesTab({
  meetingId,
  onOpenMaterials,
  onOpenTranscriptions,
}: MinutesTabProps) {
  const materialsQuery = useMaterialsQuery(meetingId)
  const minutesQuery = useMinutesQuery(meetingId)
  const generateMutation = useGenerateMinutesMutation(meetingId)
  const updateMutation = useUpdateMinutesMutation(meetingId)
  const archiveMutation = useArchiveMinutesMutation(meetingId)
  const unarchiveMutation = useUnarchiveMinutesMutation(meetingId)
  const deleteMutation = useDeleteMinutesMutation(meetingId)

  const [isEditing, setIsEditing] = useState(false)
  const [regenerateOpen, setRegenerateOpen] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  const [customSelection, setCustomSelection] = useState<number[] | null>(null)

  const materials = useMemo(() => materialsQuery.data ?? [], [materialsQuery.data])
  const readyMaterials = useMemo(() => getReadyMaterials(materials), [materials])
  const selectedIds = useMemo(() => {
    const readySet = new Set(readyMaterials.map((m) => m.id))
    if (customSelection === null) {
      return readyMaterials.map((m) => m.id)
    }
    return customSelection.filter((id) => readySet.has(id))
  }, [readyMaterials, customSelection])

  const minutes = minutesQuery.data ?? null

  /** 触发初次生成或覆盖重新生成 */
  const handleGenerate = async (materialIds: number[]) => {
    setActionError(null)
    try {
      setIsEditing(false)
      await generateMutation.mutateAsync({ material_ids: materialIds })
    } catch (error) {
      setActionError(await extractApiErrorMessage(error, '发起纪要生成失败，请稍后重试'))
    }
  }

  /** 保存草稿编辑内容并切回阅读态 */
  const handleSaveDraft = async (payload: MinutesUpdateInput) => {
    setActionError(null)
    try {
      await updateMutation.mutateAsync(payload)
      setIsEditing(false)
    } catch (error) {
      setActionError(await extractApiErrorMessage(error, '保存草稿失败，请检查输入后重试'))
    }
  }

  /** 先保存草稿再同步一键归档 */
  const handleSaveAndArchive = async (payload: MinutesUpdateInput) => {
    setActionError(null)
    try {
      await updateMutation.mutateAsync(payload)
      await archiveMutation.mutateAsync()
      setIsEditing(false)
    } catch (error) {
      setActionError(await extractApiErrorMessage(error, '保存并归档失败，请稍后重试'))
    }
  }

  /** 阅读态直接一键归档 */
  const handleArchive = async () => {
    setActionError(null)
    try {
      await archiveMutation.mutateAsync()
    } catch (error) {
      setActionError(await extractApiErrorMessage(error, '归档失败，请稍后重试'))
    }
  }

  /** 解除归档退回草稿态 */
  const handleUnarchive = async () => {
    setActionError(null)
    try {
      await unarchiveMutation.mutateAsync()
    } catch (error) {
      setActionError(await extractApiErrorMessage(error, '解除归档失败，请稍后重试'))
    }
  }

  /** 删除会议纪要 */
  const handleDelete = async () => {
    setActionError(null)
    try {
      setIsEditing(false)
      await deleteMutation.mutateAsync()
    } catch (error) {
      setActionError(await extractApiErrorMessage(error, '删除纪要失败，请稍后重试'))
    }
  }

  if (minutesQuery.isLoading || materialsQuery.isLoading) {
    return (
      <div className="py-12 text-center text-sm text-muted-foreground">正在加载会议纪要...</div>
    )
  }

  // 空态：尚无纪要
  if (!minutes) {
    if (readyMaterials.length === 0) {
      return (
        <div className="mx-auto flex max-w-2xl flex-col items-center gap-4 rounded-lg border border-dashed px-6 py-12 text-center">
          <p className="text-sm text-muted-foreground">暂无已就绪的会议资料</p>
          <div className="flex items-center gap-2">
            <Button type="button" variant="outline" size="sm" onClick={onOpenMaterials}>
              前往资料管理
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={onOpenTranscriptions}>
              前往转写任务
            </Button>
          </div>
        </div>
      )
    }

    return (
      <div className="mx-auto max-w-2xl">
        <Card>
          <CardHeader>
            <CardTitle className="text-base">选择资料生成会议纪要</CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            <MinutesMaterialSelector
              readyMaterials={readyMaterials}
              selectedIds={selectedIds}
              onChange={setCustomSelection}
            />
            {actionError && <p className="text-xs text-destructive">{actionError}</p>}
            <div className="flex justify-end">
              <Button
                type="button"
                disabled={selectedIds.length === 0 || generateMutation.isPending}
                onClick={() => void handleGenerate(selectedIds)}
              >
                <Sparkles className="h-4 w-4" />
                {generateMutation.isPending ? '正在提交...' : '生成纪要'}
              </Button>
            </div>
          </CardContent>
        </Card>
      </div>
    )
  }

  const editingActive = isEditing && minutes.status === 'draft'

  return (
    <div className="mx-auto flex max-w-4xl flex-col gap-6">
      <MinutesToolbar
        minutes={minutes}
        materials={materials}
        isEditing={editingActive}
        isArchiving={archiveMutation.isPending}
        isUnarchiving={unarchiveMutation.isPending}
        isDeleting={deleteMutation.isPending}
        onEnterEdit={() => {
          setActionError(null)
          setIsEditing(true)
        }}
        onArchive={handleArchive}
        onUnarchive={handleUnarchive}
        onOpenRegenerate={() => {
          setActionError(null)
          setRegenerateOpen(true)
        }}
        onDelete={handleDelete}
      />

      {actionError && <div className="text-xs text-destructive">{actionError}</div>}

      {minutes.status === 'generating' && <MinutesGeneratingSkeleton />}

      {minutes.status === 'failed' && (
        <Card>
          <CardContent className="flex flex-col items-start gap-4 py-2">
            <div className="flex items-start gap-2.5 text-sm text-destructive">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{minutes.error_message || '纪要生成失败，请重试'}</span>
            </div>
            <Button
              type="button"
              size="sm"
              disabled={readyMaterials.length === 0}
              onClick={() => setRegenerateOpen(true)}
            >
              <RefreshCw className="h-3.5 w-3.5" />
              重新生成
            </Button>
          </CardContent>
        </Card>
      )}

      {(minutes.status === 'draft' || minutes.status === 'archived') &&
        (editingActive ? (
          <MinutesEditorView
            key={`${minutes.id}-${minutes.updated_at}`}
            minutes={minutes}
            isSaving={updateMutation.isPending}
            isArchiving={archiveMutation.isPending}
            onCancel={() => {
              setActionError(null)
              setIsEditing(false)
            }}
            onSaveDraft={handleSaveDraft}
            onSaveAndArchive={handleSaveAndArchive}
          />
        ) : (
          <MinutesReadView minutes={minutes} />
        ))}

      <MinutesGenerateDialog
        open={regenerateOpen}
        onOpenChange={setRegenerateOpen}
        currentStatus={minutes.status}
        readyMaterials={readyMaterials}
        defaultMaterialIds={minutes.source_material_ids}
        isPending={generateMutation.isPending}
        onConfirm={handleGenerate}
      />
    </div>
  )
}
