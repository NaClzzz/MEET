import { zodResolver } from '@hookform/resolvers/zod'
import { format } from 'date-fns'
import { ChevronDownIcon } from 'lucide-react'
import { useState } from 'react'
import { zhCN } from 'react-day-picker/locale'
import { Controller, useForm } from 'react-hook-form'
import { z } from 'zod'
import { Button } from '@/components/ui/button'
import { Calendar } from '@/components/ui/calendar'
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Field, FieldGroup, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { Textarea } from '@/components/ui/textarea'
import { useCreateMeetingMutation } from '@/features/meetings/api'
import { combineDateAndTime } from '@/features/meetings/utils'
import { toApiError } from '@/lib/apiError'
import { useAuthStore } from '@/stores/authStore'

/** 新建会议表单校验规则 */
const meetingCreateSchema = z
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

/** 新建会议表单值类型 */
type MeetingCreateFormValues = z.infer<typeof meetingCreateSchema>

/** 新建会议弹窗属性 */
interface MeetingCreateDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  onCreated: (meetingId: number) => void
}

/** 新建会议弹窗内部表单（每次打开自动重置，失败透出真实后端错误文案） */
function MeetingCreateForm({
  onCancel,
  onCreated,
}: {
  onCancel: () => void
  onCreated: (meetingId: number) => void
}) {
  const user = useAuthStore((s) => s.user)
  const createMutation = useCreateMeetingMutation()
  const [startOpen, setStartOpen] = useState(false)
  const [endOpen, setEndOpen] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)

  const {
    control,
    register,
    handleSubmit,
    formState: { errors },
  } = useForm<MeetingCreateFormValues>({
    resolver: zodResolver(meetingCreateSchema),
    defaultValues: {
      title: '',
      start_date: undefined,
      start_clock: '09:00',
      end_date: undefined,
      end_clock: '10:00',
      host: user?.display_name ?? '',
      participants: '',
      agenda: '',
    },
  })

  /** 提交新建会议表单 */
  const onSubmit = async (values: MeetingCreateFormValues) => {
    setSubmitError(null)
    try {
      const created = await createMutation.mutateAsync({
        title: values.title.trim(),
        start_time: combineDateAndTime(values.start_date, values.start_clock),
        end_time: combineDateAndTime(values.end_date, values.end_clock),
        host: values.host.trim(),
        participants: values.participants.trim(),
        agenda: values.agenda.trim(),
      })
      onCreated(created.id)
    } catch (error) {
      setSubmitError(toApiError(error, '创建失败，请检查输入后重试').message)
    }
  }

  return (
    <form onSubmit={handleSubmit(onSubmit)} className="flex flex-col gap-3.5">
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="create-title">主题</Label>
        <Input id="create-title" placeholder="例如：Q4 发布评审会" {...register('title')} />
        {errors.title && <p className="text-xs text-destructive">{errors.title.message}</p>}
      </div>

      <FieldGroup className="flex-row gap-2">
        <Field className="flex-1">
          <FieldLabel htmlFor="create-start-date">开始日期</FieldLabel>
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
                      id="create-start-date"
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
          <FieldLabel htmlFor="create-start-time">开始时间</FieldLabel>
          <Input
            type="time"
            id="create-start-time"
            {...register('start_clock')}
            className="appearance-none bg-background [&::-webkit-calendar-picker-indicator]:hidden [&::-webkit-calendar-picker-indicator]:appearance-none"
          />
        </Field>
      </FieldGroup>

      <div className="flex flex-col gap-1">
        <FieldGroup className="flex-row gap-2">
          <Field className="flex-1">
            <FieldLabel htmlFor="create-end-date">结束日期</FieldLabel>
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
                        id="create-end-date"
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
            <FieldLabel htmlFor="create-end-time">结束时间</FieldLabel>
            <Input
              type="time"
              id="create-end-time"
              {...register('end_clock')}
              className="appearance-none bg-background [&::-webkit-calendar-picker-indicator]:hidden [&::-webkit-calendar-picker-indicator]:appearance-none"
            />
          </Field>
        </FieldGroup>
        {errors.end_clock && <p className="text-xs text-destructive">{errors.end_clock.message}</p>}
      </div>

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="create-host">主持人</Label>
          <Input id="create-host" {...register('host')} />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="create-participants">参会人</Label>
          <Input
            id="create-participants"
            placeholder="例如：林川、陈默"
            {...register('participants')}
          />
        </div>
      </div>

      <div className="flex flex-col gap-1.5">
        <Label htmlFor="create-agenda">议程</Label>
        <Textarea id="create-agenda" rows={3} {...register('agenda')} />
      </div>

      {submitError && <p className="text-xs text-destructive">{submitError}</p>}

      <DialogFooter>
        <Button type="button" variant="outline" onClick={onCancel}>
          取消
        </Button>
        <Button type="submit" disabled={createMutation.isPending}>
          {createMutation.isPending ? '创建中...' : '创建'}
        </Button>
      </DialogFooter>
    </form>
  )
}

/** 新建会议弹窗组件 */
export function MeetingCreateDialog({ open, onOpenChange, onCreated }: MeetingCreateDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>新建会议</DialogTitle>
        </DialogHeader>
        {open && (
          <MeetingCreateForm
            onCancel={() => onOpenChange(false)}
            onCreated={(meetingId) => {
              onOpenChange(false)
              onCreated(meetingId)
            }}
          />
        )}
      </DialogContent>
    </Dialog>
  )
}
