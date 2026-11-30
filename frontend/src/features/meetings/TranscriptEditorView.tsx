import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, Check, Save } from 'lucide-react'
import { useRef, useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import {
  requestMaterialAccessToken,
  useMaterialSegmentsQuery,
  useUpdateMaterialSegmentsMutation,
} from '@/features/meetings/api'
import { formatDurationMs } from '@/features/meetings/utils'
import { cn } from '@/lib/utils'
import type { MaterialItem, SegmentPatchInput } from '@/types/meeting'

/** 逐字稿校对视图属性 */
interface TranscriptEditorViewProps {
  meetingId: number
  material: MaterialItem
  durationMs: number | null
  onBack: () => void
}

/** 单条逐字稿草稿覆盖值 */
interface SegmentDraft {
  speaker: string
  text: string
}

/** 音视频逐字稿人工校对与时间戳联动播放视图 */
export function TranscriptEditorView({
  meetingId,
  material,
  durationMs,
  onBack,
}: TranscriptEditorViewProps) {
  const mediaRef = useRef<HTMLAudioElement & HTMLVideoElement>(null)
  const segmentsQuery = useMaterialSegmentsQuery(meetingId, material.id)
  const updateMutation = useUpdateMaterialSegmentsMutation(meetingId, material.id)

  const [edits, setEdits] = useState<Record<number, SegmentDraft>>({})
  const [activeSegmentId, setActiveSegmentId] = useState<number | null>(null)
  const [saveSuccess, setSaveSuccess] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)

  const accessTokenQuery = useQuery({
    queryKey: ['material-player-url', material.id],
    queryFn: () => requestMaterialAccessToken(material.id),
    staleTime: 5 * 60 * 1000,
  })

  const segments = segmentsQuery.data ?? []
  const dirtyCount = Object.keys(edits).length

  /** 更新单条片段草稿 */
  const updateDraft = (segmentId: number, speaker: string, text: string) => {
    setSaveSuccess(false)
    setSaveError(null)
    setEdits((prev) => ({
      ...prev,
      [segmentId]: { speaker, text },
    }))
  }

  /** 点击时间戳跳转音视频播放位置 */
  const handleSeekTo = (segmentId: number, startMs: number | null) => {
    setActiveSegmentId(segmentId)
    const el = mediaRef.current
    if (!el || startMs === null) return
    el.currentTime = startMs / 1000
    void el.play().catch(() => undefined)
  }

  /** 批量保存已修改的片段 */
  const handleSave = async () => {
    if (dirtyCount === 0) return
    setSaveError(null)
    const payload: SegmentPatchInput[] = Object.entries(edits).map(([idStr, draft]) => ({
      id: Number(idStr),
      speaker: draft.speaker.trim() || null,
      text: draft.text,
    }))

    if (payload.some((item) => !item.text.trim())) {
      setSaveError('片段文本不能为空')
      return
    }

    try {
      await updateMutation.mutateAsync(payload)
      setEdits({})
      setSaveSuccess(true)
    } catch {
      setSaveError('保存校对失败，请稍后重试')
    }
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2">
          <Button type="button" variant="outline" size="sm" onClick={onBack}>
            <ArrowLeft className="h-3.5 w-3.5" />
            返回列表
          </Button>
          <span className="truncate text-sm font-medium">{material.original_filename}</span>
          {durationMs !== null && <Badge variant="secondary">{formatDurationMs(durationMs)}</Badge>}
        </div>

        <div className="flex items-center gap-2">
          {saveError && <span className="text-xs text-destructive">{saveError}</span>}
          {saveSuccess && (
            <span className="inline-flex items-center gap-1 text-xs text-emerald-600">
              <Check className="h-3.5 w-3.5" />
              已保存
            </span>
          )}
          <Button
            type="button"
            size="sm"
            disabled={dirtyCount === 0 || updateMutation.isPending}
            onClick={() => void handleSave()}
          >
            <Save className="h-3.5 w-3.5" />
            {updateMutation.isPending ? '保存中...' : '保存校对'}
          </Button>
        </div>
      </div>

      {accessTokenQuery.data && (
        <div className="rounded-lg border bg-muted/20 p-3">
          {material.material_type === 'video' ? (
            <video
              ref={mediaRef}
              controls
              className="max-h-64 w-full rounded-md bg-black"
              src={accessTokenQuery.data.content_url}
            />
          ) : (
            <audio
              ref={mediaRef}
              controls
              className="w-full"
              src={accessTokenQuery.data.content_url}
            />
          )}
        </div>
      )}

      {segmentsQuery.isLoading ? (
        <div className="py-12 text-center text-sm text-muted-foreground">正在加载逐字稿...</div>
      ) : segments.length === 0 ? (
        <div className="rounded-lg border border-dashed py-12 text-center text-sm text-muted-foreground">
          暂无逐字稿片段
        </div>
      ) : (
        <div className="divide-y rounded-lg border">
          {segments.map((seg) => {
            const draft = edits[seg.id]
            const speakerValue = draft?.speaker ?? seg.speaker ?? ''
            const textValue = draft?.text ?? seg.text
            const isActive = activeSegmentId === seg.id

            return (
              <div
                key={seg.id}
                className={cn(
                  'grid grid-cols-[64px_150px_1fr] items-start gap-3 p-3 transition-colors',
                  isActive && 'bg-accent/50',
                )}
              >
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="h-8 justify-start px-2 font-mono text-xs text-primary"
                  onClick={() => handleSeekTo(seg.id, seg.start_ms)}
                >
                  {formatDurationMs(seg.start_ms)}
                </Button>

                <Input
                  value={speakerValue}
                  placeholder="说话人"
                  className="h-8 text-xs"
                  onChange={(e) => updateDraft(seg.id, e.target.value, textValue)}
                />

                <Textarea
                  rows={2}
                  value={textValue}
                  className="min-h-14 text-sm"
                  onChange={(e) => updateDraft(seg.id, speakerValue, e.target.value)}
                />
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
