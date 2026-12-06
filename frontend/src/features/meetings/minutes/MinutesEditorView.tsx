import { zodResolver } from '@hookform/resolvers/zod'
import { Archive, Plus, Save, Trash2, X } from 'lucide-react'
import { useState } from 'react'
import { useFieldArray, useForm } from 'react-hook-form'
import { z } from 'zod'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Separator } from '@/components/ui/separator'
import { Textarea } from '@/components/ui/textarea'
import type { MeetingMinutesDetail, MinutesUpdateInput } from '@/types/meeting'

/** 草稿编辑表单校验规则（保留的分块与待办要求核心字段必填，空核心结论行保存时剔除） */
const minutesEditorSchema = z.object({
  summary: z.string().trim().min(1, '请填写主题摘要'),
  key_decisions: z.array(z.object({ text: z.string() })),
  sections: z.array(
    z.object({
      id: z.string(),
      title: z.string().trim().min(1, '请填写分块标题'),
      overview: z.string(),
      detail: z.string().trim().min(1, '请填写分块详情'),
    }),
  ),
  action_items: z.array(
    z.object({
      id: z.string(),
      title: z.string().trim().min(1, '请填写待办事项'),
      assignee: z.string(),
      due_date: z.string(),
    }),
  ),
})

/** 草稿编辑表单值类型 */
type MinutesEditorFormValues = z.infer<typeof minutesEditorSchema>

/** 纪要草稿编辑视图属性 */
interface MinutesEditorViewProps {
  minutes: MeetingMinutesDetail
  isSaving: boolean
  isArchiving: boolean
  onCancel: () => void
  onSaveDraft: (payload: MinutesUpdateInput) => Promise<void>
  onSaveAndArchive: (payload: MinutesUpdateInput) => Promise<void>
}

/** 生成浏览器端临时待办条目稳定标识 */
function createClientActionId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `act_${crypto.randomUUID().replace(/-/g, '').slice(0, 8)}`
  }
  return `act_${Date.now().toString(36)}`
}

/** 将表单值转换为后端更新请求体（自动过滤空白核心结论行） */
function toMinutesUpdatePayload(values: MinutesEditorFormValues): MinutesUpdateInput {
  return {
    overview: {
      summary: values.summary.trim(),
      key_decisions: values.key_decisions
        .map((item) => item.text.trim())
        .filter((text) => text.length > 0),
    },
    sections: values.sections.map((sec) => ({
      id: sec.id,
      title: sec.title.trim(),
      overview: sec.overview.trim(),
      detail: sec.detail.trim(),
    })),
    action_items: values.action_items.map((item) => ({
      id: item.id,
      title: item.title.trim(),
      assignee: item.assignee.trim() || null,
      due_date: item.due_date.trim() || null,
    })),
  }
}

/** 会议纪要草稿编辑表单（仅待办支持增删行，其余区块仅条目内编辑） */
export function MinutesEditorView({
  minutes,
  isSaving,
  isArchiving,
  onCancel,
  onSaveDraft,
  onSaveAndArchive,
}: MinutesEditorViewProps) {
  const [submitMode, setSubmitMode] = useState<'save' | 'archive'>('save')

  const {
    control,
    register,
    handleSubmit,
    formState: { errors },
  } = useForm<MinutesEditorFormValues>({
    resolver: zodResolver(minutesEditorSchema),
    defaultValues: {
      summary: minutes.overview.summary,
      key_decisions: minutes.overview.key_decisions.map((text) => ({ text })),
      sections: minutes.sections.map((sec) => ({
        id: sec.id,
        title: sec.title,
        overview: sec.overview,
        detail: sec.detail,
      })),
      action_items: minutes.action_items.map((item) => ({
        id: item.id,
        title: item.title,
        assignee: item.assignee ?? '',
        due_date: item.due_date ?? '',
      })),
    },
  })

  const { fields: decisionFields } = useFieldArray({
    control,
    name: 'key_decisions',
  })

  const { fields: sectionFields } = useFieldArray({
    control,
    name: 'sections',
  })

  const {
    fields: actionFields,
    append: appendAction,
    remove: removeAction,
  } = useFieldArray({
    control,
    name: 'action_items',
  })

  const isBusy = isSaving || isArchiving

  /** 按当前点击动作提交保存草稿或保存并归档 */
  const onSubmit = async (values: MinutesEditorFormValues) => {
    const payload = toMinutesUpdatePayload(values)
    if (submitMode === 'archive') {
      await onSaveAndArchive(payload)
      return
    }
    await onSaveDraft(payload)
  }

  return (
    <form onSubmit={handleSubmit(onSubmit)} className="flex flex-col gap-7">
      <div className="flex flex-wrap items-center justify-end gap-2">
        <Button type="button" variant="outline" size="sm" disabled={isBusy} onClick={onCancel}>
          <X className="h-3.5 w-3.5" />
          取消
        </Button>
        <Button
          type="submit"
          variant="outline"
          size="sm"
          disabled={isBusy}
          onClick={() => setSubmitMode('save')}
        >
          <Save className="h-3.5 w-3.5" />
          {isSaving && submitMode === 'save' ? '保存中...' : '保存草稿'}
        </Button>
        <Button
          type="submit"
          size="sm"
          disabled={isBusy}
          onClick={() => setSubmitMode('archive')}
        >
          <Archive className="h-3.5 w-3.5" />
          {isBusy && submitMode === 'archive' ? '归档中...' : '保存并归档'}
        </Button>
      </div>

      {/* 1. 纪要总览编辑（仅条目内编辑） */}
      <section className="flex flex-col gap-4">
        <h2 className="text-base font-semibold tracking-tight">纪要总览</h2>

        <div className="flex flex-col gap-1.5">
          <Label htmlFor="minutes-summary">主题摘要</Label>
          <Textarea id="minutes-summary" rows={4} {...register('summary')} />
          {errors.summary && <p className="text-xs text-destructive">{errors.summary.message}</p>}
        </div>

        {decisionFields.length > 0 && (
          <div className="flex flex-col gap-2">
            <Label>核心结论</Label>
            <div className="flex flex-col gap-2">
              {decisionFields.map((field, idx) => (
                <Input
                  key={field.id}
                  placeholder={`核心结论 ${idx + 1}`}
                  {...register(`key_decisions.${idx}.text`)}
                />
              ))}
            </div>
          </div>
        )}
      </section>

      {/* 2. 待办事项编辑（支持新增与删除行） */}
      <section className="flex flex-col gap-3">
        <div className="flex items-center justify-between gap-3">
          <h2 className="text-base font-semibold tracking-tight">待办事项</h2>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() =>
              appendAction({
                id: createClientActionId(),
                title: '',
                assignee: '',
                due_date: '',
              })
            }
          >
            <Plus className="h-3.5 w-3.5" />
            添加待办
          </Button>
        </div>

        {actionFields.length === 0 ? (
          <div className="rounded-lg border border-dashed py-6 text-center text-sm text-muted-foreground">
            暂无待办事项
          </div>
        ) : (
          <div className="overflow-x-auto rounded-lg border">
            <table className="w-full text-left text-sm">
              <thead className="border-b bg-muted/40 text-xs text-muted-foreground">
                <tr>
                  <th className="px-3 py-2 font-medium">事项</th>
                  <th className="w-36 px-3 py-2 font-medium">负责人</th>
                  <th className="w-40 px-3 py-2 font-medium">截止时间</th>
                  <th className="w-14 px-3 py-2 text-right font-medium">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y">
                {actionFields.map((field, idx) => (
                  <tr key={field.id} className="align-top">
                    <td className="px-3 py-2">
                      <Input
                        placeholder="待办任务描述"
                        {...register(`action_items.${idx}.title`)}
                      />
                      {errors.action_items?.[idx]?.title && (
                        <p className="mt-1 text-xs text-destructive">
                          {errors.action_items[idx]?.title?.message}
                        </p>
                      )}
                    </td>
                    <td className="px-3 py-2">
                      <Input
                        placeholder="负责人"
                        {...register(`action_items.${idx}.assignee`)}
                      />
                    </td>
                    <td className="px-3 py-2">
                      <Input
                        placeholder="YYYY-MM-DD"
                        {...register(`action_items.${idx}.due_date`)}
                      />
                    </td>
                    <td className="px-3 py-2 text-right">
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-sm"
                        className="text-destructive hover:text-destructive"
                        aria-label="删除待办"
                        onClick={() => removeAction(idx)}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* 3. 分块纪要编辑（仅编辑已有分块，不做增删） */}
      {sectionFields.length > 0 && (
        <>
          <Separator />
          <section className="flex flex-col gap-6">
            <h2 className="text-base font-semibold tracking-tight">分块纪要</h2>
            <div className="flex flex-col gap-6">
              {sectionFields.map((field, idx) => (
                <div key={field.id} className="flex flex-col gap-3">
                  <div className="flex items-center gap-2 text-xs font-medium text-muted-foreground">
                    <span className="font-mono">{String(idx + 1).padStart(2, '0')}</span>
                  </div>

                  <div className="flex flex-col gap-1.5">
                    <Label htmlFor={`section-title-${idx}`}>议题标题</Label>
                    <Input id={`section-title-${idx}`} {...register(`sections.${idx}.title`)} />
                    {errors.sections?.[idx]?.title && (
                      <p className="text-xs text-destructive">
                        {errors.sections[idx]?.title?.message}
                      </p>
                    )}
                  </div>

                  <div className="flex flex-col gap-1.5">
                    <Label htmlFor={`section-overview-${idx}`}>速览概述</Label>
                    <Input
                      id={`section-overview-${idx}`}
                      {...register(`sections.${idx}.overview`)}
                    />
                  </div>

                  <div className="flex flex-col gap-1.5">
                    <Label htmlFor={`section-detail-${idx}`}>详细展开</Label>
                    <Textarea
                      id={`section-detail-${idx}`}
                      rows={5}
                      {...register(`sections.${idx}.detail`)}
                    />
                    {errors.sections?.[idx]?.detail && (
                      <p className="text-xs text-destructive">
                        {errors.sections[idx]?.detail?.message}
                      </p>
                    )}
                  </div>

                  {idx < sectionFields.length - 1 && <Separator className="mt-2" />}
                </div>
              ))}
            </div>
          </section>
        </>
      )}
    </form>
  )
}
