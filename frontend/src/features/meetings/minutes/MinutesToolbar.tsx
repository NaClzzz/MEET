import { Archive, ArchiveRestore, FileText, Pencil, RefreshCw, Trash2 } from 'lucide-react'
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
import type { MaterialItem, MeetingMinutesDetail, MinutesStatus } from '@/types/meeting'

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
  isArchiving: boolean
  isUnarchiving: boolean
  isDeleting: boolean
  onEnterEdit: () => void
  onArchive: () => Promise<void>
  onUnarchive: () => Promise<void>
  onOpenRegenerate: () => void
  onDelete: () => Promise<void>
}

/** 会议纪要顶部状态与操作工具栏 */
export function MinutesToolbar({
  minutes,
  materials,
  isEditing,
  isArchiving,
  isUnarchiving,
  isDeleting,
  onEnterEdit,
  onArchive,
  onUnarchive,
  onOpenRegenerate,
  onDelete,
}: MinutesToolbarProps) {
  const [deleteOpen, setDeleteOpen] = useState(false)

  const statusMeta = MINUTES_STATUS_META[minutes.status]
  const materialMap = new Map(materials.map((m) => [m.id, m]))
  const sourceCount = minutes.source_material_ids.length

  /** 确认删除当前会议纪要 */
  const handleConfirmDelete = async () => {
    await onDelete()
    setDeleteOpen(false)
  }

  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3 border-b pb-3">
        <div className="flex items-center gap-2">
          <Badge variant={statusMeta.variant}>{statusMeta.label}</Badge>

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

        {!isEditing && (
          <div className="flex flex-wrap items-center gap-2">
            {minutes.status === 'draft' && (
              <>
                <Button type="button" variant="outline" size="sm" onClick={onEnterEdit}>
                  <Pencil className="h-3.5 w-3.5" />
                  编辑
                </Button>
                <Button
                  type="button"
                  size="sm"
                  disabled={isArchiving}
                  onClick={() => void onArchive()}
                >
                  <Archive className="h-3.5 w-3.5" />
                  {isArchiving ? '归档中...' : '一键归档'}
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
                <Button type="button" variant="outline" size="sm" onClick={onOpenRegenerate}>
                  <RefreshCw className="h-3.5 w-3.5" />
                  重新生成
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="text-destructive hover:text-destructive"
                  onClick={() => setDeleteOpen(true)}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  删除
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
