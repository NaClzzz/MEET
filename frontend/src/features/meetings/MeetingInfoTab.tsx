import { zodResolver } from '@hookform/resolvers/zod'
import { format } from 'date-fns'
import { ChevronDownIcon } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { zhCN } from 'react-day-picker/locale'
import { Controller, useForm } from 'react-hook-form'
import { z } from 'zod'
import { Button } from '@/components/ui/button'
import { Calendar } from '@/components/ui/calendar'
import { Field, FieldGroup, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { Textarea } from '@/components/ui/textarea'
import { useUpdateMeetingMutation } from '@/features/meetings/api'
import { combineDateAndTime, splitIsoDateTime } from '@/features/meetings/utils'
import { toApiError } from '@/lib/apiError'
import type { MeetingDetail } from '@/types/meeting'

/** 会议信息编辑表单校验规则 */
const meetingInfoSchema = z
  .object({
    title: z.string().trim().min(1, '请填写会议主题').max(200, '主题不超过 200 字'),
    start_date: z.date().optional(),
    start_clock: z.string(),
    end_date: z.date().optional(),
    end_clock: z.string(),
    host: z.string().max(100, '主持人不超过 100 字'),
    participants: z.string().max(2000),
    agenda: z.string().max(10000),
  })
  .refine(
    (values) => {
      const startIso = combineDateAndTime(values.start_date, values.start_clock)
      const endIso = combineDateAndTime(values.end_date, values.end_clock)
      if (!startIso || !endIso) return true
      return new Date(endIso).getTime() >= new Date(startIso).getTime()
    },
    {
      message: '结束时间不能早于开始时间',
      path: ['end_clock'],
    },
  )

/** 会议信息编辑表单值类型 */
type MeetingInfoFormValues = z.infer<typeof meetingInfoSchema>

/** 会议信息编辑 Tab 属性 */
interface MeetingInfoTabProps {
  meeting: MeetingDetail
}

/** 将服务端会议详情转换为表单值结构 */
function toMeetingInfoFormValues(meeting: MeetingDetail): MeetingInfoFormValues {
  const startParts = splitIsoDateTime(meeting.start_time, '09:00')
  const endParts = splitIsoDateTime(meeting.end_time, '10:00')
  return {
    title: meeting.title,
    start_date: startParts.date,
    start_clock: startParts.time,
    end_date: endParts.date,
    end_clock: endParts.time,
    host: meeting.host,
    participants: meeting.participants,
    agenda: meeting.agenda,
  }
}

/** 会议基础信息编辑表单 Tab（仅在表单未脏时同步后台更新，防止未保存修改被静默覆盖） */
export function MeetingInfoTab({ meeting }: MeetingInfoTabProps) {
  const updateMutation = useUpdateMeetingMutation(meeting.id)
  const [startOpen, setStartOpen] = useState(false)
  const [endOpen, setEndOpen] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)

  const formValues = useMemo(() => toMeetingInfoFormValues(meeting), [meeting])

  const {
    control,
    register,
    reset,
    handleSubmit,
    formState: { errors, isDirty },
  } = useForm<MeetingInfoFormValues>({
    resolver: zodResolver(meetingInfoSchema),
    defaultValues: formValues,
  })

  // 仅当用户当前无未保存修改时才将服务端最新数据同步入表单
  useEffect(() => {
    if (!isDirty) {
      reset(formValues)
    }
  }, [formValues, isDirty, reset])

  /** 保存修改后的会议信息 */
  const onSubmit = async (values: MeetingInfoFormValues) => {
    setSubmitError(null)
    try {
      const updated = await updateMutation.mutateAsync({
        title: values.title.trim(),
        start_time: combineDateAndTime(values.start_date, values.start_clock),
        end_time: combineDateAndTime(values.end_date, values.end_clock),
        host: values.host.trim(),
        participants: values.participants.trim(),
        agenda: values.agenda.trim(),
      })
      reset(toMeetingInfoFormValues(updated))
    } catch (error) {
      setSubmitError(toApiError(error, '保存失败，请稍后重试').message)
    }
  }

  return (
    <form onSubmit={handleSubmit(onSubmit)} className="mx-auto flex w-full max-w-xl flex-col gap-4">
      <fieldset disabled={updateMutation.isPending} className="flex flex-col gap-4">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="info-title">主题</Label>
          <Input id="info-title" {...register('title')} />
          {errors.title && <p className="text-xs text-destructive">{errors.title.message}</p>}
        </div>

        <FieldGroup className="flex-row gap-2">
          <Field className="flex-1">
            <FieldLabel htmlFor="info-start-date">开始日期</FieldLabel>
            <Controller
              control={control}
              name="start_date"
              render={({ field }) => (
                <Popover open={startOpen} onOpenChange={setStartOpen}>
                  <PopoverTrigger
                    render={
                      <Button
                        type="button"
                        variant="outline"
                        id="info-start-date"
                        className="w-full justify-between font-normal"
                      />
                    }
                  >
                    {field.value ? format(field.value, 'yyyy-MM-dd') : '选择日期'}
                    <ChevronDownIcon data-icon="inline-end" className="h-4 w-4 opacity-60" />
                  </PopoverTrigger>
                  <PopoverContent className="z-[60] w-auto overflow-hidden p-0" align="start">
                    <Calendar
                      mode="single"
                      selected={field.value}
                      captionLayout="dropdown"
                      defaultMonth={field.value}
                      locale={zhCN}
                      onSelect={(date) => {
                        field.onChange(date)
                        setStartOpen(false)
                      }}
                    />
                  </PopoverContent>
                </Popover>
              )}
            />
          </Field>
          <Field className="w-28 shrink-0">
            <FieldLabel htmlFor="info-start-time">开始时间</FieldLabel>
            <Input
              type="time"
              id="info-start-time"
              {...register('start_clock')}
              className="appearance-none bg-background [&::-webkit-calendar-picker-indicator]:hidden [&::-webkit-calendar-picker-indicator]:appearance-none"
            />
          </Field>
        </FieldGroup>

        <div className="flex flex-col gap-1">
          <FieldGroup className="flex-row gap-2">
            <Field className="flex-1">
              <FieldLabel htmlFor="info-end-date">结束日期</FieldLabel>
              <Controller
                control={control}
                name="end_date"
                render={({ field }) => (
                  <Popover open={endOpen} onOpenChange={setEndOpen}>
                    <PopoverTrigger
                      render={
                        <Button
                          type="button"
                          variant="outline"
                          id="info-end-date"
                          className="w-full justify-between font-normal"
                        />
                      }
                    >
                      {field.value ? format(field.value, 'yyyy-MM-dd') : '选择日期'}
                      <ChevronDownIcon data-icon="inline-end" className="h-4 w-4 opacity-60" />
                    </PopoverTrigger>
                    <PopoverContent className="z-[60] w-auto overflow-hidden p-0" align="start">
                      <Calendar
                        mode="single"
                        selected={field.value}
                        captionLayout="dropdown"
                        defaultMonth={field.value}
                        locale={zhCN}
                        onSelect={(date) => {
                          field.onChange(date)
                          setEndOpen(false)
                        }}
                      />
                    </PopoverContent>
                  </Popover>
                )}
              />
            </Field>
            <Field className="w-28 shrink-0">
              <FieldLabel htmlFor="info-end-time">结束时间</FieldLabel>
              <Input
                type="time"
                id="info-end-time"
                {...register('end_clock')}
                className="appearance-none bg-background [&::-webkit-calendar-picker-indicator]:hidden [&::-webkit-calendar-picker-indicator]:appearance-none"
              />
            </Field>
          </FieldGroup>
          {errors.end_clock && (
            <p className="text-xs text-destructive">{errors.end_clock.message}</p>
          )}
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="info-host">主持人</Label>
            <Input id="info-host" {...register('host')} />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="info-participants">参会人</Label>
            <Input id="info-participants" {...register('participants')} />
          </div>
        </div>

        <div className="flex flex-col gap-1.5">
          <Label htmlFor="info-agenda">议程</Label>
          <Textarea id="info-agenda" rows={4} {...register('agenda')} />
        </div>
      </fieldset>

      <div className="flex items-center gap-3">
        <Button type="submit" disabled={updateMutation.isPending || !isDirty}>
          {updateMutation.isPending ? '保存中...' : '保存修改'}
        </Button>
        {updateMutation.isSuccess && !isDirty && !submitError && (
          <span className="text-xs text-muted-foreground">已保存</span>
        )}
        {submitError && <span className="text-xs text-destructive">{submitError}</span>}
      </div>
    </form>
  )
}
