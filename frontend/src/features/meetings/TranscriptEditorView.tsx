import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, Check, RefreshCw, Save } from 'lucide-react'
import { useRef, useState } from 'react'
import { toast } from 'sonner'
import { QueryErrorState } from '@/components/QueryErrorState'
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
import { toApiError } from '@/lib/apiError'
import { getCurrentSessionEpoch, isCurrentSessionEpoch } from '@/lib/session'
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

/** 音视频逐字稿人工校对与时间戳联动播放视图（保存期间禁用输入防新修改丢失） */
export function TranscriptEditorView({
  meetingId,
  material,
  durationMs,
  onBack,
}: TranscriptEditorViewProps) {
  const mediaRef = useRef<HTMLAudioElement & HTMLVideoElement>(null)
  const restoreTimeRef = useRef<number | null>(null)
  const segmentsQuery = useMaterialSegmentsQuery(meetingId, material.id)
  const updateMutation = useUpdateMaterialSegmentsMutation(meetingId, material.id)

  const [edits, setEdits] = useState<Record<number, SegmentDraft>>({})
  const [activeSegmentId, setActiveSegmentId] = useState<number | null>(null)
  const [saveSuccess, setSaveSuccess] = useState(false)
  const [mediaErrorUrl, setMediaErrorUrl] = useState<string | null>(null)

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

  const currentMediaUrl = accessTokenQuery.data?.content_url ?? null
  const isMediaLoadError = mediaErrorUrl !== null && mediaErrorUrl === currentMediaUrl

  /** 媒体播放失败（如 10 分钟短效票据过期）时记录位置并进入可恢复态 */
  const handleMediaError = () => {
    if (!currentMediaUrl) return
    const currentTime = mediaRef.current?.currentTime ?? 0
    if (currentTime > 0) {
      restoreTimeRef.current = currentTime
    }
    setMediaErrorUrl(currentMediaUrl)
  }

  /** 重新签发票据并重载播放器后恢复原播放进度 */
  const handleMediaLoadedMetadata = () => {
    const el = mediaRef.current
    const targetSec = restoreTimeRef.current
    if (!el || targetSec === null) return
    restoreTimeRef.current = null
    el.currentTime = targetSec
  }

  /** 重新申请短效票据以恢复媒体播放（不影响未保存的逐字稿草稿） */
  const handleReloadMedia = () => {
    setMediaErrorUrl(null)
    void accessTokenQuery.refetch()
  }

  /** 批量保存已修改的片段 */
  const handleSave = async () => {
    if (dirtyCount === 0 || updateMutation.isPending) return
    const payload: SegmentPatchInput[] = Object.entries(edits).map(([idStr, draft]) => ({
      id: Number(idStr),
      speaker: draft.speaker.trim() || null,
      text: draft.text,
    }))

    if (payload.some((item) => !item.text.trim())) {
      toast.error('片段文本不能为空')
      return
    }

    const epoch = getCurrentSessionEpoch()
    try {
      await updateMutation.mutateAsync(payload)
      if (isCurrentSessionEpoch(epoch)) {
        setEdits({})
        setSaveSuccess(true)
      }
    } catch (error) {
      if (!isCurrentSessionEpoch(epoch)) return
      toast.error(toApiError(error, '保存校对失败，请稍后重试').message)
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

      {accessTokenQuery.isError || isMediaLoadError ? (
        <div className="flex items-center justify-between gap-2 rounded-lg border border-dashed px-3.5 py-2.5 text-xs text-destructive">
          <span>
            {accessTokenQuery.isError
              ? `媒体播放器加载失败：${toApiError(accessTokenQuery.error, '无法获取访问票据').message}`
              : '媒体加载失败，访问票据可能已过期'}
          </span>
          <Button
            type="button"
            variant="outline"
            size="xs"
            disabled={accessTokenQuery.isFetching}
            onClick={handleReloadMedia}
          >
            <RefreshCw className="h-3 w-3" />
            重新加载
          </Button>
        </div>
      ) : (
        currentMediaUrl && (
          <div className="rounded-lg border bg-muted/20 p-3">
            {material.material_type === 'video' ? (
              <video
                ref={mediaRef}
                controls
                onError={handleMediaError}
                onLoadedMetadata={handleMediaLoadedMetadata}
                className="max-h-64 w-full rounded-md bg-black"
                src={currentMediaUrl}
              />
            ) : (
              <audio
                ref={mediaRef}
                controls
                onError={handleMediaError}
                onLoadedMetadata={handleMediaLoadedMetadata}
                className="w-full"
                src={currentMediaUrl}
              />
            )}
          </div>
        )
      )}

      {segmentsQuery.isLoading ? (
        <div className="py-12 text-center text-sm text-muted-foreground">正在加载逐字稿...</div>
      ) : segmentsQuery.isError ? (
        <QueryErrorState
          bordered
          error={segmentsQuery.error}
          fallbackMessage="加载逐字稿失败"
          onRetry={() => void segmentsQuery.refetch()}
        />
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
                  disabled={updateMutation.isPending}
                  onChange={(e) => updateDraft(seg.id, e.target.value, textValue)}
                />

                <Textarea
                  rows={2}
                  value={textValue}
                  className="min-h-14 text-sm"
                  disabled={updateMutation.isPending}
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
