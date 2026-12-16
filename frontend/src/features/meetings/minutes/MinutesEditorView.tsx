import { zodResolver } from '@hookform/resolvers/zod'
import { Archive, Plus, Save, Trash2, X } from 'lucide-react'
import { useState } from 'react'
import { useFieldArray, useForm, useWatch } from 'react-hook-form'
import { z } from 'zod'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Separator } from '@/components/ui/separator'
import { Textarea } from '@/components/ui/textarea'
import { MinutesCitationChips } from '@/features/meetings/minutes/MinutesCitationChips'
import type { MeetingMinutesDetail, MinutesCitation, MinutesUpdateInput } from '@/types/meeting'

/** 单条原文引用表单校验结构 */
const citationSchema = z.object({
  segment_id: z.number(),
  material_id: z.number(),
  filename: z.string(),
  source_type: z.enum(['transcript', 'markdown']),
  speaker: z.string().nullable(),
  start_ms: z.number().nullable(),
  end_ms: z.number().nullable(),
  heading: z.string().nullable(),
  quote: z.string(),
})

/** 草稿编辑表单校验规则（保留的分块与待办要求核心字段必填，空核心结论行保存时剔除） */
const minutesEditorSchema = z.object({
  summary: z.string().trim().min(1, '请填写主题摘要'),
  key_decisions: z.array(
    z.object({
      id: z.string(),
      text: z.string(),
      citations: z.array(citationSchema),
    }),
  ),
  sections: z.array(
    z.object({
      id: z.string(),
      title: z.string().trim().min(1, '请填写分块标题'),
      overview: z.string(),
      detail: z.string().trim().min(1, '请填写分块详情'),
      citations: z.array(citationSchema),
    }),
  ),
  action_items: z.array(
    z.object({
      id: z.string(),
      title: z.string().trim().min(1, '请填写待办事项'),
      assignee: z.string(),
      due_date: z.string(),
      citations: z.array(citationSchema),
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
  remoteEditBlocked?: boolean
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

/** 将表单值转换为后端更新请求体（自动过滤空白核心结论行并保留未删除的引用） */
function toMinutesUpdatePayload(values: MinutesEditorFormValues): MinutesUpdateInput {
  return {
    overview: {
      summary: values.summary.trim(),
      key_decisions: values.key_decisions
        .map((item) => ({
          id: item.id,
          text: item.text.trim(),
          citations: item.citations,
        }))
        .filter((item) => item.text.length > 0),
    },
    sections: values.sections.map((sec) => ({
      id: sec.id,
      title: sec.title.trim(),
      overview: sec.overview.trim(),
      detail: sec.detail.trim(),
      citations: sec.citations,
    })),
    action_items: values.action_items.map((item) => ({
      id: item.id,
      title: item.title.trim(),
      assignee: item.assignee.trim() || null,
      due_date: item.due_date.trim() || null,
      citations: item.citations,
    })),
  }
}

/** 会议纪要草稿编辑表单（支持保留既有引用与点击移除，仅待办支持增删行） */
export function MinutesEditorView({
  minutes,
  isSaving,
  isArchiving,
  remoteEditBlocked = false,
  onCancel,
  onSaveDraft,
  onSaveAndArchive,
}: MinutesEditorViewProps) {
  const [submitMode, setSubmitMode] = useState<'save' | 'archive'>('save')

  const {
    control,
    register,
    setValue,
    handleSubmit,
    formState: { errors },
  } = useForm<MinutesEditorFormValues>({
    resolver: zodResolver(minutesEditorSchema),
    defaultValues: {
      summary: minutes.overview.summary,
      key_decisions: minutes.overview.key_decisions.map((item) => ({
        id: item.id,
        text: item.text,
        citations: item.citations,
      })),
      sections: minutes.sections.map((sec) => ({
        id: sec.id,
        title: sec.title,
        overview: sec.overview,
        detail: sec.detail,
        citations: sec.citations,
      })),
      action_items: minutes.action_items.map((item) => ({
        id: item.id,
        title: item.title,
        assignee: item.assignee ?? '',
        due_date: item.due_date ?? '',
        citations: item.citations,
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

  const watchedDecisions = useWatch({ control, name: 'key_decisions' })
  const watchedSections = useWatch({ control, name: 'sections' })
  const watchedActions = useWatch({ control, name: 'action_items' })

  const isBusy = isSaving || isArchiving

  /** 移除指定关键结论下的单条原文引用 */
  const handleRemoveDecisionCitation = (index: number, segmentId: number) => {
    const current: MinutesCitation[] = watchedDecisions?.[index]?.citations ?? []
    setValue(
      `key_decisions.${index}.citations`,
      current.filter((item) => item.segment_id !== segmentId),
      { shouldDirty: true },
    )
  }

  /** 移除指定分块纪要下的单条原文引用 */
  const handleRemoveSectionCitation = (index: number, segmentId: number) => {
    const current: MinutesCitation[] = watchedSections?.[index]?.citations ?? []
    setValue(
      `sections.${index}.citations`,
      current.filter((item) => item.segment_id !== segmentId),
      { shouldDirty: true },
    )
  }

  /** 移除指定待办事项下的单条原文引用 */
  const handleRemoveActionCitation = (index: number, segmentId: number) => {
    const current: MinutesCitation[] = watchedActions?.[index]?.citations ?? []
    setValue(
      `action_items.${index}.citations`,
      current.filter((item) => item.segment_id !== segmentId),
      { shouldDirty: true },
    )
  }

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
      {remoteEditBlocked && (
        <div className="rounded-md border border-amber-500/40 bg-amber-500/10 px-3.5 py-2.5 text-xs text-amber-800">
          服务端纪要状态已变更为只读或生成中，当前本地草稿已保留供复制或核对，确认放弃后点击「取消」即可退出编辑。
        </div>
      )}

      <div className="flex flex-wrap items-center justify-end gap-2">
        <Button type="button" variant="outline" size="sm" disabled={isBusy} onClick={onCancel}>
          <X className="h-3.5 w-3.5" />
          取消
        </Button>
        <Button
          type="submit"
          variant="outline"
          size="sm"
          disabled={isBusy || remoteEditBlocked}
          onClick={() => setSubmitMode('save')}
        >
          <Save className="h-3.5 w-3.5" />
          {isSaving && submitMode === 'save' ? '保存中...' : '保存草稿'}
        </Button>
        <Button
          type="submit"
          size="sm"
          disabled={isBusy || remoteEditBlocked}
          onClick={() => setSubmitMode('archive')}
        >
          <Archive className="h-3.5 w-3.5" />
          {isBusy && submitMode === 'archive' ? '归档中...' : '保存并归档'}
        </Button>
      </div>

      {/* 保存与归档期间锁定全部表单输入与增删操作，防止请求在途新输入被静默丢弃 */}
      <fieldset disabled={isBusy} className="flex flex-col gap-7">
        {/* 1. 纪要总览编辑（仅条目内编辑，保留并支持移除引用） */}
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
              <div className="flex flex-col gap-3">
                {decisionFields.map((field, idx) => {
                  const cites = watchedDecisions?.[idx]?.citations ?? []
                  return (
                    <div key={field.id} className="flex flex-col gap-1.5">
                      <Input
                        placeholder={`核心结论 ${idx + 1}`}
                        {...register(`key_decisions.${idx}.text`)}
                      />
                      {cites.length > 0 && (
                        <MinutesCitationChips
                          citations={cites}
                          onRemove={(segmentId) => handleRemoveDecisionCitation(idx, segmentId)}
                        />
                      )}
                    </div>
                  )
                })}
              </div>
            </div>
          )}
        </section>

        {/* 2. 待办事项编辑（支持新增与删除行，保留既有引用并可移除） */}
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
                  citations: [],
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
                    <th className="w-32 px-3 py-2 font-medium">负责人</th>
                    <th className="w-36 px-3 py-2 font-medium">截止时间</th>
                    <th className="w-12 px-3 py-2 text-right font-medium">操作</th>
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {actionFields.map((field, idx) => {
                    const cites = watchedActions?.[idx]?.citations ?? []
                    return (
                      <tr key={field.id} className="align-top">
                        <td className="px-3 py-2">
                          <div className="flex flex-col gap-1.5">
                            <Input
                              placeholder="待办任务描述"
                              {...register(`action_items.${idx}.title`)}
                            />
                            {cites.length > 0 && (
                              <MinutesCitationChips
                                citations={cites}
                                onRemove={(segmentId) => handleRemoveActionCitation(idx, segmentId)}
                              />
                            )}
                            {errors.action_items?.[idx]?.title && (
                              <p className="text-xs text-destructive">
                                {errors.action_items[idx]?.title?.message}
                              </p>
                            )}
                          </div>
                        </td>
                        <td className="px-3 py-2">
                          <Input
                            placeholder="负责人"
                            maxLength={64}
                            {...register(`action_items.${idx}.assignee`)}
                          />
                        </td>
                        <td className="px-3 py-2">
                          <Input
                            placeholder="YYYY-MM-DD"
                            maxLength={64}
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
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>

        {/* 3. 分块纪要编辑（仅编辑已有分块，支持移除引用） */}
        {sectionFields.length > 0 && (
          <>
            <Separator />
            <section className="flex flex-col gap-6">
              <h2 className="text-base font-semibold tracking-tight">分块纪要</h2>
              <div className="flex flex-col gap-6">
                {sectionFields.map((field, idx) => {
                  const cites = watchedSections?.[idx]?.citations ?? []
                  return (
                    <div key={field.id} className="flex flex-col gap-3">
                      <div className="flex flex-col items-start gap-1.5 text-xs font-medium text-muted-foreground">
                        <span className="font-mono">{String(idx + 1).padStart(2, '0')}</span>
                        {cites.length > 0 && (
                          <MinutesCitationChips
                            citations={cites}
                            onRemove={(segmentId) => handleRemoveSectionCitation(idx, segmentId)}
                          />
                        )}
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
                  )
                })}
              </div>
            </section>
          </>
        )}
      </fieldset>
    </form>
  )
}
