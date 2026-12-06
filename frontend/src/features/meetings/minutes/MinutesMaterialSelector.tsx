import { Badge } from '@/components/ui/badge'
import { Checkbox } from '@/components/ui/checkbox'
import type { MaterialItem, MaterialType } from '@/types/meeting'

/** 资料类型短标签映射 */
const MATERIAL_TYPE_LABEL: Record<MaterialType, string> = {
  audio: '音频',
  video: '视频',
  markdown: 'Markdown',
}

/** 资料多选组件属性 */
interface MinutesMaterialSelectorProps {
  readyMaterials: MaterialItem[]
  selectedIds: number[]
  onChange: (nextIds: number[]) => void
}

/** 可复用的已就绪资料多选列表（空态生成与重新生成弹窗共用） */
export function MinutesMaterialSelector({
  readyMaterials,
  selectedIds,
  onChange,
}: MinutesMaterialSelectorProps) {
  const selectedSet = new Set(selectedIds)

  /** 切换单份资料的勾选状态 */
  const toggleMaterial = (materialId: number, checked: boolean) => {
    if (checked) {
      if (!selectedSet.has(materialId)) {
        onChange([...selectedIds, materialId])
      }
      return
    }
    onChange(selectedIds.filter((id) => id !== materialId))
  }

  return (
    <div className="divide-y rounded-lg border">
      {readyMaterials.map((item) => {
        const isChecked = selectedSet.has(item.id)
        return (
          <label
            key={item.id}
            className="flex cursor-pointer items-center justify-between gap-3 px-3.5 py-2.5 text-sm transition-colors hover:bg-muted/40"
          >
            <div className="flex min-w-0 items-center gap-2.5">
              <Checkbox
                checked={isChecked}
                onCheckedChange={(checked) => toggleMaterial(item.id, Boolean(checked))}
              />
              <span className="truncate font-medium">{item.original_filename}</span>
            </div>
            <Badge variant="secondary" className="shrink-0">
              {MATERIAL_TYPE_LABEL[item.material_type]}
            </Badge>
          </label>
        )
      })}
    </div>
  )
}
