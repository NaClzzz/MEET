import { AlertCircle, Loader2, RefreshCw, Sparkles } from 'lucide-react'
import { useMemo, useState } from 'react'
import { toast } from 'sonner'
import { QueryErrorState } from '@/components/QueryErrorState'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Separator } from '@/components/ui/separator'
import { Skeleton } from '@/components/ui/skeleton'
import { useMaterialsQuery } from '@/features/meetings/api'
import { MinutesEditorView } from '@/features/meetings/minutes/MinutesEditorView'
import { MinutesGenerateDialog } from '@/features/meetings/minutes/MinutesGenerateDialog'
import { MinutesMaterialSelector } from '@/features/meetings/minutes/MinutesMaterialSelector'
import { MinutesReadView } from '@/features/meetings/minutes/MinutesReadView'
import { MinutesSourcePanel } from '@/features/meetings/minutes/MinutesSourcePanel'
import { MinutesToolbar } from '@/features/meetings/minutes/MinutesToolbar'
import {
  getReadyMaterials,
  useArchiveMinutesMutation,
  useDeleteMinutesMutation,
  useGenerateMinutesMutation,
  useMinutesQuery,
  useUnarchiveMinutesMutation,
  useUpdateMinutesMutation,
} from '@/features/meetings/minutes/api'
import { toApiError } from '@/lib/apiError'
import { getCurrentSessionEpoch, isCurrentSessionEpoch } from '@/lib/session'
import type {
  MeetingMinutesDetail,
  MinutesCitation,
  MinutesGenerationStage,
  MinutesUpdateInput,
} from '@/types/meeting'

/** 带递增序号的引用选中状态（用于支持重复点击同一引用时重新触发定位） */
interface CitationSelection {
  citation: MinutesCitation
  nonce: number
}

/** 检查指定片段 ID 是否仍存在于当前纪要的任意引用中 */
function hasCitationSegment(minutes: MeetingMinutesDetail, segmentId: number): boolean {
  const inDecisions = minutes.overview.key_decisions.some((d) =>
    d.citations.some((c) => c.segment_id === segmentId),
  )
  if (inDecisions) return true
  const inSections = minutes.sections.some((s) =>
    s.citations.some((c) => c.segment_id === segmentId),
  )
  if (inSections) return true
  return minutes.action_items.some((a) => a.citations.some((c) => c.segment_id === segmentId))
}

/** 会议纪要 Tab 属性 */
interface MinutesTabProps {
  meetingId: number
  onOpenMaterials: () => void
  onOpenTranscriptions: () => void
}

/** 纪要生成实时阶段中文文案映射 */
const GENERATION_STAGE_LABELS: Record<MinutesGenerationStage, string> = {
  PREPARING_INPUT: '准备会议资料',
  GENERATING_DRAFT: '生成纪要初稿',
  DETERMINISTIC_CHECKING: '校验引用与结构',
  SEMANTIC_REVIEWING: '语义自检核对',
  REWRITING_DRAFT: '定向修正草稿',
  FINALIZING: '固化引用入库',
  COMPLETED: '生成完成',
  COMPLETED_WITH_WARNINGS: '生成完成',
  FAILED: '生成失败',
}

/** 纪要生成中骨架屏占位（展示当前实时生成阶段并呼应四段式文档布局） */
function MinutesGeneratingSkeleton({ stage }: { stage: MinutesGenerationStage | null }) {
  const stageLabel = stage ? GENERATION_STAGE_LABELS[stage] : '正在生成会议纪要'

  return (
    <div className="flex flex-col gap-7 pt-2">
      <div className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin text-primary" />
        <span>{stageLabel}</span>
      </div>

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

/** 会议工作台 Tab 4：左文档右溯源双栏布局、实时阶段轮询、条目编辑草稿保护与归档 */
export function MinutesTab({ meetingId, onOpenMaterials, onOpenTranscriptions }: MinutesTabProps) {
  const materialsQuery = useMaterialsQuery(meetingId)
  const minutesQuery = useMinutesQuery(meetingId)
  const generateMutation = useGenerateMinutesMutation(meetingId)
  const updateMutation = useUpdateMinutesMutation(meetingId)
  const archiveMutation = useArchiveMinutesMutation(meetingId)
  const unarchiveMutation = useUnarchiveMinutesMutation(meetingId)
  const deleteMutation = useDeleteMinutesMutation(meetingId)

  const [isEditing, setIsEditing] = useState(false)
  const [regenerateOpen, setRegenerateOpen] = useState(false)
  const [customSelection, setCustomSelection] = useState<number[] | null>(null)
  const [citationSelection, setCitationSelection] = useState<CitationSelection | null>(null)

  const activeCitation = citationSelection?.citation ?? null
  const citationNonce = citationSelection?.nonce ?? 0

  /** 选中左侧引用并递增序号以支持重复点击重新定位 */
  const handleSelectCitation = (citation: MinutesCitation) => {
    setCitationSelection((prev) => ({
      citation,
      nonce: (prev?.nonce ?? 0) + 1,
    }))
  }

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
    const epoch = getCurrentSessionEpoch()
    try {
      await generateMutation.mutateAsync({ material_ids: materialIds })
      if (isCurrentSessionEpoch(epoch)) {
        setIsEditing(false)
        setCitationSelection(null)
      }
    } catch (error) {
      if (!isCurrentSessionEpoch(epoch)) return
      toast.error(toApiError(error, '发起纪要生成失败，请稍后重试').message)
    }
  }

  /** 保存草稿编辑内容并切回阅读态（409 冲突时保留本地草稿供用户处理） */
  const handleSaveDraft = async (payload: MinutesUpdateInput) => {
    const epoch = getCurrentSessionEpoch()
    try {
      const updated = await updateMutation.mutateAsync(payload)
      if (isCurrentSessionEpoch(epoch)) {
        setCitationSelection((prev) =>
          prev && hasCitationSegment(updated, prev.citation.segment_id) ? prev : null,
        )
        setIsEditing(false)
      }
    } catch (error) {
      if (!isCurrentSessionEpoch(epoch)) return
      toast.error(toApiError(error, '保存草稿失败，请检查输入后重试').message)
    }
  }

  /** 先保存草稿再同步一键归档（任一步骤失败均保留编辑态草稿） */
  const handleSaveAndArchive = async (payload: MinutesUpdateInput) => {
    const epoch = getCurrentSessionEpoch()
    try {
      const updated = await updateMutation.mutateAsync(payload)
      if (!isCurrentSessionEpoch(epoch)) return
      setCitationSelection((prev) =>
        prev && hasCitationSegment(updated, prev.citation.segment_id) ? prev : null,
      )
      await archiveMutation.mutateAsync()
      if (isCurrentSessionEpoch(epoch)) {
        setIsEditing(false)
      }
    } catch (error) {
      if (!isCurrentSessionEpoch(epoch)) return
      toast.error(toApiError(error, '保存并归档失败，请稍后重试').message)
    }
  }

  /** 阅读态直接一键归档 */
  const handleArchive = async () => {
    const epoch = getCurrentSessionEpoch()
    try {
      await archiveMutation.mutateAsync()
    } catch (error) {
      if (!isCurrentSessionEpoch(epoch)) return
      toast.error(toApiError(error, '归档失败，请稍后重试').message)
    }
  }

  /** 解除归档退回草稿态 */
  const handleUnarchive = async () => {
    const epoch = getCurrentSessionEpoch()
    try {
      await unarchiveMutation.mutateAsync()
    } catch (error) {
      if (!isCurrentSessionEpoch(epoch)) return
      toast.error(toApiError(error, '解除归档失败，请稍后重试').message)
    }
  }

  /** 删除会议纪要 */
  const handleDelete = async () => {
    const epoch = getCurrentSessionEpoch()
    try {
      await deleteMutation.mutateAsync()
      if (isCurrentSessionEpoch(epoch)) {
        setIsEditing(false)
        setCitationSelection(null)
      }
    } catch (error) {
      if (!isCurrentSessionEpoch(epoch)) return
      toast.error(toApiError(error, '删除纪要失败，请稍后重试').message)
    }
  }

  if (minutesQuery.isLoading || materialsQuery.isLoading) {
    return (
      <div className="flex-1 overflow-y-auto p-6">
        <div className="py-12 text-center text-sm text-muted-foreground">正在加载会议纪要...</div>
      </div>
    )
  }

  if (minutesQuery.isError && minutesQuery.data === undefined) {
    return (
      <div className="flex-1 overflow-y-auto p-6">
        <div className="mx-auto max-w-2xl">
          <QueryErrorState
            bordered
            error={minutesQuery.error}
            fallbackMessage="加载会议纪要失败"
            onRetry={() => void minutesQuery.refetch()}
          />
        </div>
      </div>
    )
  }

  // 空态：尚无纪要
  if (!minutes) {
    if (materialsQuery.isError) {
      return (
        <div className="flex-1 overflow-y-auto p-6">
          <div className="mx-auto max-w-2xl">
            <QueryErrorState
              bordered
              error={materialsQuery.error}
              fallbackMessage="加载会议资料失败"
              onRetry={() => void materialsQuery.refetch()}
            />
          </div>
        </div>
      )
    }

    if (readyMaterials.length === 0) {
      return (
        <div className="flex-1 overflow-y-auto p-6">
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
        </div>
      )
    }

    return (
      <div className="flex-1 overflow-y-auto p-6">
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
      </div>
    )
  }

  // 编辑态保持挂载以防 409 刷新或远端状态变更直接销毁本地未保存草稿
  const editingActive = isEditing
  const remoteEditBlocked = isEditing && minutes.status !== 'draft'
  const showDualPane = editingActive || minutes.status === 'draft' || minutes.status === 'archived'

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <MinutesToolbar
        minutes={minutes}
        materials={materials}
        isEditing={editingActive}
        isArchiving={archiveMutation.isPending}
        isUnarchiving={unarchiveMutation.isPending}
        isDeleting={deleteMutation.isPending}
        onEnterEdit={() => setIsEditing(true)}
        onArchive={handleArchive}
        onUnarchive={handleUnarchive}
        onOpenRegenerate={() => setRegenerateOpen(true)}
        onDelete={handleDelete}
      />

      {showDualPane ? (
        <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
          {/* 左栏：纪要正文在左区块内水平居中并独立滚动 */}
          <div className="min-h-0 flex-1 overflow-y-auto px-6 py-6">
            <div className="mx-auto flex max-w-3xl flex-col gap-5">
              {minutesQuery.isError && (
                <div className="flex items-center justify-between gap-2 rounded-md border border-destructive/30 bg-destructive/10 px-3.5 py-2 text-xs text-destructive">
                  <span className="truncate">
                    同步最新纪要状态失败：{toApiError(minutesQuery.error, '请稍后重试').message}
                  </span>
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    onClick={() => void minutesQuery.refetch()}
                  >
                    <RefreshCw className="h-3 w-3" />
                    重试
                  </Button>
                </div>
              )}
              {editingActive ? (
                <MinutesEditorView
                  key={minutes.id}
                  minutes={minutes}
                  isSaving={updateMutation.isPending}
                  isArchiving={archiveMutation.isPending}
                  remoteEditBlocked={remoteEditBlocked}
                  onCancel={() => setIsEditing(false)}
                  onSaveDraft={handleSaveDraft}
                  onSaveAndArchive={handleSaveAndArchive}
                />
              ) : (
                <MinutesReadView
                  minutes={minutes}
                  activeSegmentId={activeCitation?.segment_id ?? null}
                  onSelectCitation={handleSelectCitation}
                />
              )}
            </div>
          </div>

          {/* 右栏：独立滚动协同/溯源栏（上槽预留后续 Agent 自然语言修订，下区展示原文溯源） */}
          <aside className="flex min-h-[260px] shrink-0 flex-col border-t lg:min-h-0 lg:w-[380px] lg:border-t-0 lg:border-l xl:w-[420px]">
            <div data-slot="minutes-agent-revision-slot" className="shrink-0" />
            <MinutesSourcePanel
              meetingId={meetingId}
              materials={materials}
              materialsLoadError={materialsQuery.isError}
              materialsError={materialsQuery.error}
              onRetryMaterials={() => void materialsQuery.refetch()}
              sourceMaterialIds={minutes.source_material_ids}
              activeCitation={activeCitation}
              citationNonce={citationNonce}
              onClearActiveCitation={() => setCitationSelection(null)}
              onOpenTranscriptions={onOpenTranscriptions}
            />
          </aside>
        </div>
      ) : (
        <div className="min-h-0 flex-1 overflow-y-auto p-6">
          <div className="mx-auto flex max-w-4xl flex-col gap-6">
            {minutes.status === 'generating' && (
              <MinutesGeneratingSkeleton stage={minutes.generation_stage} />
            )}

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
          </div>
        </div>
      )}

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
