import {
  AlertTriangle,
  Archive,
  ArchiveRestore,
  CheckCircle2,
  FileText,
  Pencil,
  RefreshCw,
  Save,
  Trash2,
  X,
} from 'lucide-react'
import { useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { Separator } from '@/components/ui/separator'
import type {
  MaterialItem,
  MeetingMinutesDetail,
  MinutesQualityReport,
  MinutesStatus,
} from '@/types/meeting'

/** 纪要状态标签样式映射 */
const MINUTES_STATUS_META: Record<
  MinutesStatus,
  { label: string; variant: 'default' | 'secondary' | 'destructive' | 'outline' }
> = {
  generating: { label: '生成中', variant: 'secondary' },
  draft: { label: '待修订', variant: 'outline' },
  archived: { label: '已归档', variant: 'default' },
  failed: { label: '生成失败', variant: 'destructive' },
}

/** 纪要顶部操作栏属性 */
interface MinutesToolbarProps {
  minutes: MeetingMinutesDetail
  materials: MaterialItem[]
  isEditing: boolean
  editorFormId?: string
  remoteEditBlocked?: boolean
  isSaving?: boolean
  isArchiving: boolean
  isUnarchiving: boolean
  isDeleting: boolean
  isRevisionRunning: boolean
  hasActiveRevision: boolean
  onEnterEdit: () => void
  onCancelEdit: () => void
  onArchive: () => Promise<void>
  onUnarchive: () => Promise<void>
  onOpenRegenerate: () => void
  onDelete: () => Promise<void>
}

/** 根据质量报告计算工具栏徽章展示文案与风格 */
function getQualityBadgeMeta(report: MinutesQualityReport): {
  label: string
  tone: 'passed' | 'warning' | 'stale'
} {
  if (report.stale_after_edit) {
    return { label: '已人工修订', tone: 'stale' }
  }
  if (report.outcome === 'COMPLETED_PASSED') {
    return { label: '自检通过', tone: 'passed' }
  }
  if (report.outcome === 'COMPLETED_AFTER_RETRY') {
    return { label: `修正通过 (${report.retry_count} 轮)`, tone: 'passed' }
  }
  const issueCount = report.issues.length
  return {
    label: issueCount > 0 ? `${issueCount} 项待复核` : '含提示',
    tone: 'warning',
  }
}

/** 将毫秒耗时格式化为易读秒数文本 */
function formatSeconds(ms: number): string {
  return `${(ms / 1000).toFixed(1)}s`
}

/** 会议纪要顶部状态、自检徽章与操作工具栏 */
export function MinutesToolbar({
  minutes,
  materials,
  isEditing,
  editorFormId,
  remoteEditBlocked = false,
  isSaving = false,
  isArchiving,
  isUnarchiving,
  isDeleting,
  isRevisionRunning,
  hasActiveRevision,
  onEnterEdit,
  onCancelEdit,
  onArchive,
  onUnarchive,
  onOpenRegenerate,
  onDelete,
}: MinutesToolbarProps) {
  const [deleteOpen, setDeleteOpen] = useState(false)

  const statusMeta = MINUTES_STATUS_META[minutes.status]
  const materialMap = new Map(materials.map((m) => [m.id, m]))
  const sourceCount = minutes.source_material_ids.length
  const qualityReport = minutes.quality_report
  const qualityMeta = qualityReport ? getQualityBadgeMeta(qualityReport) : null

  /** 确认删除当前会议纪要 */
  const handleConfirmDelete = async () => {
    await onDelete()
    setDeleteOpen(false)
  }

  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3 border-b px-6 py-3">
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant={statusMeta.variant}>{statusMeta.label}</Badge>

          {qualityReport && qualityMeta && (
            <Popover>
              <PopoverTrigger
                render={
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className={
                      qualityMeta.tone === 'warning'
                        ? 'h-7 px-2 text-xs text-amber-600 hover:text-amber-700'
                        : qualityMeta.tone === 'stale'
                          ? 'h-7 px-2 text-xs text-muted-foreground hover:text-foreground'
                          : 'h-7 px-2 text-xs text-emerald-600 hover:text-emerald-700'
                    }
                  />
                }
              >
                {qualityMeta.tone === 'warning' ? (
                  <AlertTriangle className="h-3.5 w-3.5" />
                ) : qualityMeta.tone === 'stale' ? (
                  <Pencil className="h-3.5 w-3.5" />
                ) : (
                  <CheckCircle2 className="h-3.5 w-3.5" />
                )}
                {qualityMeta.label}
              </PopoverTrigger>
              <PopoverContent align="start" className="w-80 p-3">
                <div className="flex flex-col gap-2.5 text-xs">
                  {qualityReport.stale_after_edit && (
                    <p className="text-muted-foreground">内容已人工修订，以下为生成时自检结果</p>
                  )}
                  <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-muted-foreground">
                    <span>自检轮次：{qualityReport.critic_rounds}</span>
                    <span>定向重写：{qualityReport.retry_count}</span>
                    <span>硬校验：{qualityReport.deterministic_passed ? '通过' : '未通过'}</span>
                    <span>语义审阅：{qualityReport.semantic_passed ? '通过' : '未通过'}</span>
                    <span>采纳轮次：#{qualityReport.selected_attempt + 1}</span>
                    <span>耗时：{formatSeconds(qualityReport.stage_timings_ms.total_ms)}</span>
                  </div>

                  {qualityReport.issues.length > 0 && (
                    <>
                      <Separator />
                      <div className="flex max-h-56 flex-col gap-1.5 overflow-y-auto">
                        {qualityReport.issues.map((issue, idx) => (
                          <div
                            key={`${issue.code}-${issue.target_id ?? idx}-${idx}`}
                            className="rounded-md border bg-muted/30 px-2.5 py-2"
                          >
                            <div className="mb-0.5 flex items-center gap-1.5">
                              <Badge
                                variant={issue.severity === 'error' ? 'destructive' : 'outline'}
                                className="h-4 px-1 text-[10px]"
                              >
                                {issue.severity === 'error' ? '待复核' : '提示'}
                              </Badge>
                              <span className="text-[11px] text-muted-foreground">
                                {issue.layer === 'deterministic' ? '硬校验' : '语义审阅'}
                              </span>
                            </div>
                            <p className="leading-5 text-foreground/90">{issue.message}</p>
                          </div>
                        ))}
                      </div>
                    </>
                  )}
                </div>
              </PopoverContent>
            </Popover>
          )}

          {sourceCount > 0 && (
            <Popover>
              <PopoverTrigger
                render={
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="h-7 px-2 text-xs text-muted-foreground"
                  />
                }
              >
                <FileText className="h-3.5 w-3.5" />
                基于 {sourceCount} 份资料
              </PopoverTrigger>
              <PopoverContent align="start" className="w-72 p-2">
                <div className="flex flex-col gap-1">
                  {minutes.source_material_ids.map((mid) => {
                    const mat = materialMap.get(mid)
                    return (
                      <div
                        key={mid}
                        className="flex items-center justify-between gap-2 rounded px-2 py-1 text-xs"
                      >
                        <span className="truncate">
                          {mat ? mat.original_filename : `已删除资料 (#${mid})`}
                        </span>
                      </div>
                    )
                  })}
                </div>
              </PopoverContent>
            </Popover>
          )}
        </div>

        {isEditing ? (
          <div className="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={isSaving}
              onClick={onCancelEdit}
            >
              <X className="h-3.5 w-3.5" />
              取消
            </Button>
            <Button
              type="submit"
              form={editorFormId}
              size="sm"
              disabled={isSaving || remoteEditBlocked}
            >
              <Save className="h-3.5 w-3.5" />
              {isSaving ? '保存中...' : '保存'}
            </Button>
          </div>
        ) : (
          <div className="flex flex-wrap items-center gap-2">
            {minutes.status === 'draft' && (
              <>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={hasActiveRevision}
                  onClick={onEnterEdit}
                >
                  <Pencil className="h-3.5 w-3.5" />
                  编辑
                </Button>
                <Button
                  type="button"
                  size="sm"
                  disabled={isArchiving || hasActiveRevision}
                  onClick={() => void onArchive()}
                >
                  <Archive className="h-3.5 w-3.5" />
                  {isArchiving ? '归档中...' : '归档'}
                </Button>
              </>
            )}

            {minutes.status === 'archived' && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={isUnarchiving}
                onClick={() => void onUnarchive()}
              >
                <ArchiveRestore className="h-3.5 w-3.5" />
                {isUnarchiving ? '处理中...' : '解除归档'}
              </Button>
            )}

            {minutes.status !== 'generating' && (
              <>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={isRevisionRunning}
                  onClick={onOpenRegenerate}
                >
                  <RefreshCw className="h-3.5 w-3.5" />
                  重新生成
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  disabled={isRevisionRunning}
                  className="text-destructive hover:text-destructive"
                  onClick={() => setDeleteOpen(true)}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  删除纪要
                </Button>
              </>
            )}
          </div>
        )}
      </div>

      <Dialog open={deleteOpen} onOpenChange={setDeleteOpen}>
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle>删除会议纪要</DialogTitle>
          </DialogHeader>
          <p className="text-sm text-muted-foreground">
            {minutes.status === 'archived'
              ? '确认删除当前已归档纪要及其关联的待办与知识库切片？删除后不可恢复。'
              : '确认删除当前会议纪要？删除后不可恢复。'}
          </p>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setDeleteOpen(false)}>
              取消
            </Button>
            <Button
              type="button"
              variant="destructive"
              disabled={isDeleting}
              onClick={() => void handleConfirmDelete()}
            >
              {isDeleting ? '删除中...' : '确认删除'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
