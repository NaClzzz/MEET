import { useState } from 'react'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { MinutesMaterialSelector } from '@/features/meetings/minutes/MinutesMaterialSelector'
import type { MaterialItem, MinutesStatus } from '@/types/meeting'

/** 重新生成纪要弹窗属性 */
interface MinutesGenerateDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  currentStatus: MinutesStatus
  readyMaterials: MaterialItem[]
  defaultMaterialIds: number[]
  isPending: boolean
  onConfirm: (materialIds: number[]) => Promise<void>
}

/** 计算弹窗打开时默认选中的已就绪资料 ID 集合 */
function resolveInitialSelection(
  readyMaterials: MaterialItem[],
  defaultMaterialIds: number[],
): number[] {
  const readySet = new Set(readyMaterials.map((m) => m.id))
  const validDefaults = defaultMaterialIds.filter((id) => readySet.has(id))
  return validDefaults.length > 0 ? validDefaults : readyMaterials.map((m) => m.id)
}

/** 重新生成选材与覆盖确认弹窗 */
export function MinutesGenerateDialog({
  open,
  onOpenChange,
  currentStatus,
  readyMaterials,
  defaultMaterialIds,
  isPending,
  onConfirm,
}: MinutesGenerateDialogProps) {
  const [selectedIds, setSelectedIds] = useState<number[]>(() =>
    resolveInitialSelection(readyMaterials, defaultMaterialIds),
  )

  /** 弹窗开启时重置勾选为上次有效选材或全选 */
  const handleOpenChange = (nextOpen: boolean) => {
    if (nextOpen) {
      setSelectedIds(resolveInitialSelection(readyMaterials, defaultMaterialIds))
    }
    onOpenChange(nextOpen)
  }

  /** 提交重新生成请求 */
  const handleSubmit = async () => {
    if (selectedIds.length === 0) return
    await onConfirm(selectedIds)
    onOpenChange(false)
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>重新生成会议纪要</DialogTitle>
        </DialogHeader>

        <div className="flex flex-col gap-3">
          {currentStatus === 'archived' ? (
            <p className="text-sm text-destructive">
              重新生成将覆盖当前已归档纪要，并立即清空该会议原知识库切片与待办事项。
            </p>
          ) : currentStatus === 'draft' ? (
            <p className="text-sm text-muted-foreground">重新生成将覆盖当前草稿内容。</p>
          ) : null}

          {readyMaterials.length === 0 ? (
            <div className="rounded-lg border border-dashed py-8 text-center text-sm text-muted-foreground">
              暂无已就绪资料
            </div>
          ) : (
            <MinutesMaterialSelector
              readyMaterials={readyMaterials}
              selectedIds={selectedIds}
              onChange={setSelectedIds}
            />
          )}
        </div>

        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button
            type="button"
            disabled={isPending || selectedIds.length === 0}
            onClick={() => void handleSubmit()}
          >
            {isPending ? '提交中...' : '确认重新生成'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
