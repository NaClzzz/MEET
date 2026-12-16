import { useQuery } from '@tanstack/react-query'
import { ExternalLink, FileText, Play, RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { QueryErrorState } from '@/components/QueryErrorState'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { requestMaterialAccessToken, useMaterialSegmentsQuery } from '@/features/meetings/api'
import { formatDurationMs } from '@/features/meetings/utils'
import { toApiError } from '@/lib/apiError'
import { cn } from '@/lib/utils'
import type { MaterialItem, MinutesCitation } from '@/types/meeting'

/** 绑定目标资料身份的异步媒体待定位请求 */
interface PendingMediaSeek {
  materialId: number
  seconds: number
  autoPlay: boolean
}

/** 右侧原文溯源面板属性 */
interface MinutesSourcePanelProps {
  meetingId: number
  materials: MaterialItem[]
  materialsLoadError?: boolean
  materialsError?: unknown
  onRetryMaterials?: () => void
  sourceMaterialIds: number[]
  activeCitation: MinutesCitation | null
  citationNonce?: number
  onClearActiveCitation?: () => void
  onOpenTranscriptions: () => void
}

/** 纪要右侧原文溯源面板（统一承接音视频逐字稿联动播放、Markdown 章节定位与已删资料快照） */
export function MinutesSourcePanel({
  meetingId,
  materials,
  materialsLoadError = false,
  materialsError,
  onRetryMaterials,
  sourceMaterialIds,
  activeCitation,
  citationNonce = 0,
  onClearActiveCitation,
  onOpenTranscriptions,
}: MinutesSourcePanelProps) {
  const mediaRef = useRef<HTMLAudioElement & HTMLVideoElement>(null)
  const pendingSeekRef = useRef<PendingMediaSeek | null>(null)
  const segmentElementsRef = useRef<Map<number, HTMLDivElement>>(new Map())

  const [manualMaterialId, setManualMaterialId] = useState<number | null>(null)
  const [localHighlightId, setLocalHighlightId] = useState<number | null>(null)
  const [mediaErrorUrl, setMediaErrorUrl] = useState<string | null>(null)

  const materialMap = useMemo(() => new Map(materials.map((m) => [m.id, m])), [materials])

  const sourceMaterials = useMemo(() => {
    const ordered: MaterialItem[] = []
    for (const mid of sourceMaterialIds) {
      const mat = materialMap.get(mid)
      if (mat) ordered.push(mat)
    }
    if (ordered.length > 0) return ordered
    return materials.filter((m) => m.segment_count > 0)
  }, [materialMap, materials, sourceMaterialIds])

  const isDeletedCitation =
    !materialsLoadError && activeCitation !== null && !materialMap.has(activeCitation.material_id)

  const selectedMaterial: MaterialItem | null = useMemo(() => {
    if (materialsLoadError || isDeletedCitation) return null
    if (activeCitation && materialMap.has(activeCitation.material_id)) {
      return materialMap.get(activeCitation.material_id) ?? null
    }
    if (manualMaterialId !== null && materialMap.has(manualMaterialId)) {
      return materialMap.get(manualMaterialId) ?? null
    }
    return sourceMaterials[0] ?? null
  }, [
    activeCitation,
    isDeletedCitation,
    manualMaterialId,
    materialMap,
    materialsLoadError,
    sourceMaterials,
  ])

  const isMediaMaterial =
    selectedMaterial !== null &&
    (selectedMaterial.material_type === 'audio' || selectedMaterial.material_type === 'video')

  const segmentsQuery = useMaterialSegmentsQuery(
    meetingId,
    selectedMaterial ? selectedMaterial.id : null,
  )

  const accessTokenQuery = useQuery({
    queryKey: ['minutes-source-media-url', selectedMaterial?.id],
    enabled: isMediaMaterial && selectedMaterial !== null,
    queryFn: () => requestMaterialAccessToken(selectedMaterial!.id),
    staleTime: 5 * 60 * 1000,
  })

  const highlightedSegmentId = activeCitation?.segment_id ?? localHighlightId

  const selectedMaterialId = selectedMaterial?.id ?? null

  /** 将指定资料的音视频播放器定位到目标毫秒位置（未就绪时按资料 ID 暂存待 metadata 加载后应用） */
  const seekMediaToMs = useCallback(
    (materialId: number, startMs: number | null, autoPlay = false) => {
      if (startMs === null || startMs < 0) return
      const seconds = startMs / 1000
      const el = mediaRef.current
      if (!el || selectedMaterialId !== materialId || el.readyState < 1) {
        pendingSeekRef.current = { materialId, seconds, autoPlay }
        return
      }
      pendingSeekRef.current = null
      el.currentTime = seconds
      if (autoPlay) {
        void el.play().catch(() => undefined)
      }
    },
    [selectedMaterialId],
  )

  /** 媒体元数据就绪后仅消费与当前资料匹配的待定位请求 */
  const handleLoadedMetadata = (materialId: number) => {
    const el = mediaRef.current
    const pending = pendingSeekRef.current
    if (!el || !pending || pending.materialId !== materialId) return
    pendingSeekRef.current = null
    el.currentTime = pending.seconds
    if (pending.autoPlay) {
      void el.play().catch(() => undefined)
    }
  }

  // 切换为删除快照、资料加载失败或无选中资料时，清空遗留的异步定位请求
  useEffect(() => {
    if (materialsLoadError || isDeletedCitation || !selectedMaterial) {
      pendingSeekRef.current = null
    } else if (
      pendingSeekRef.current &&
      pendingSeekRef.current.materialId !== selectedMaterial.id
    ) {
      pendingSeekRef.current = null
    }
  }, [isDeletedCitation, materialsLoadError, selectedMaterial])

  // 点击引用（含重复点击同一引用）后自动定位对应资料的音视频播放器时间戳
  useEffect(() => {
    if (!activeCitation || materialsLoadError || isDeletedCitation) return
    if (activeCitation.source_type === 'transcript' && activeCitation.start_ms !== null) {
      seekMediaToMs(activeCitation.material_id, activeCitation.start_ms, false)
    }
  }, [
    activeCitation,
    citationNonce,
    isDeletedCitation,
    materialsLoadError,
    seekMediaToMs,
    accessTokenQuery.data?.content_url,
  ])

  // 片段加载完成或重复点击引用后自动滚动并居中高亮目标片段
  useEffect(() => {
    if (!highlightedSegmentId || !segmentsQuery.data?.length) return
    const targetEl = segmentElementsRef.current.get(highlightedSegmentId)
    if (!targetEl) return
    targetEl.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }, [highlightedSegmentId, citationNonce, segmentsQuery.data])

  const segments = segmentsQuery.data ?? []
  const currentMediaUrl = accessTokenQuery.data?.content_url ?? null
  const isMediaLoadError = mediaErrorUrl !== null && mediaErrorUrl === currentMediaUrl

  /** 媒体播放失败（如票据过期）时记录当前播放位置并进入重载提示态 */
  const handleMediaError = (materialId: number) => {
    if (!currentMediaUrl) return
    const currentSec = mediaRef.current?.currentTime ?? 0
    if (currentSec > 0) {
      pendingSeekRef.current = { materialId, seconds: currentSec, autoPlay: false }
    }
    setMediaErrorUrl(currentMediaUrl)
  }

  /** 重新签发短效访问票据并恢复播放器 */
  const handleReloadMedia = () => {
    setMediaErrorUrl(null)
    void accessTokenQuery.refetch()
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {/* 顶部资料切换条 */}
      <div className="flex items-center justify-between gap-2 border-b px-4 py-2.5">
        <div className="flex min-w-0 items-center gap-1.5 overflow-x-auto">
          {sourceMaterials.length > 1 ? (
            sourceMaterials.map((mat) => {
              const isSelected = selectedMaterial?.id === mat.id
              return (
                <button
                  key={mat.id}
                  type="button"
                  onClick={() => {
                    pendingSeekRef.current = null
                    onClearActiveCitation?.()
                    setManualMaterialId(mat.id)
                    setLocalHighlightId(null)
                  }}
                  className={cn(
                    'max-w-[160px] shrink-0 cursor-pointer truncate rounded-md px-2 py-1 text-xs font-medium transition-colors',
                    isSelected
                      ? 'bg-accent text-accent-foreground'
                      : 'text-muted-foreground hover:bg-muted/60 hover:text-foreground',
                  )}
                  title={mat.original_filename}
                >
                  {mat.original_filename}
                </button>
              )
            })
          ) : (
            <span className="truncate text-xs font-medium text-foreground">
              {materialsLoadError
                ? (activeCitation?.filename ?? '原文资料')
                : isDeletedCitation
                  ? activeCitation.filename
                  : (selectedMaterial?.original_filename ?? '原文资料')}
            </span>
          )}
        </div>

        {isMediaMaterial && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="h-7 shrink-0 px-2 text-xs text-muted-foreground"
            onClick={onOpenTranscriptions}
          >
            <ExternalLink className="h-3 w-3" />
            校对
          </Button>
        )}
      </div>

      {/* 资料列表加载失败：保留引用快照并提示重试，避免误判为已删除 */}
      {materialsLoadError ? (
        <div className="flex flex-1 flex-col gap-3 overflow-y-auto p-4">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs text-destructive">
              {toApiError(materialsError, '加载资料列表失败').message}
            </span>
            {onRetryMaterials && (
              <Button type="button" variant="outline" size="xs" onClick={onRetryMaterials}>
                <RefreshCw className="h-3 w-3" />
                重试
              </Button>
            )}
          </div>
          {activeCitation && (
            <div className="rounded-lg border bg-muted/30 p-3.5 text-sm">
              <div className="mb-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                <span className="font-medium text-foreground">{activeCitation.filename}</span>
                {activeCitation.source_type === 'transcript' &&
                  activeCitation.start_ms !== null && (
                    <span className="font-mono">{formatDurationMs(activeCitation.start_ms)}</span>
                  )}
                {activeCitation.speaker && <span>{activeCitation.speaker}</span>}
                {activeCitation.heading && <span>{activeCitation.heading}</span>}
              </div>
              <p className="leading-6 text-foreground/90 whitespace-pre-wrap">
                {activeCitation.quote || '无原文快照内容'}
              </p>
            </div>
          )}
        </div>
      ) : isDeletedCitation && activeCitation ? (
        <div className="flex flex-1 flex-col gap-3 overflow-y-auto p-4">
          <div className="flex items-center justify-between gap-2">
            <span className="truncate text-sm font-medium">{activeCitation.filename}</span>
            <Badge variant="outline">原资料已删除</Badge>
          </div>

          <div className="rounded-lg border bg-muted/30 p-3.5 text-sm">
            <div className="mb-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              {activeCitation.source_type === 'transcript' && activeCitation.start_ms !== null && (
                <span className="font-mono">{formatDurationMs(activeCitation.start_ms)}</span>
              )}
              {activeCitation.speaker && <span>{activeCitation.speaker}</span>}
              {activeCitation.heading && <span>{activeCitation.heading}</span>}
            </div>
            <p className="leading-6 text-foreground/90 whitespace-pre-wrap">
              {activeCitation.quote || '无原文快照内容'}
            </p>
          </div>
        </div>
      ) : !selectedMaterial ? (
        <div className="flex flex-1 items-center justify-center p-6 text-xs text-muted-foreground">
          暂无可定位的原文资料
        </div>
      ) : (
        <>
          {/* 音视频紧凑播放器（按资料 ID 隔离 DOM 生命周期，票据失败或过期支持局部重载且不阻塞片段浏览） */}
          {isMediaMaterial && (accessTokenQuery.isError || isMediaLoadError) ? (
            <div className="flex shrink-0 items-center justify-between gap-2 border-b bg-destructive/5 px-4 py-2 text-xs text-destructive">
              <span className="truncate">
                {accessTokenQuery.isError
                  ? `播放器加载失败：${toApiError(accessTokenQuery.error, '无法获取访问票据').message}`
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
            isMediaMaterial &&
            currentMediaUrl && (
              <div className="shrink-0 border-b bg-muted/20 px-4 py-2.5">
                {selectedMaterial.material_type === 'video' ? (
                  <video
                    key={selectedMaterial.id}
                    ref={mediaRef}
                    controls
                    onError={() => handleMediaError(selectedMaterial.id)}
                    onLoadedMetadata={() => handleLoadedMetadata(selectedMaterial.id)}
                    className="max-h-44 w-full rounded-md bg-black"
                    src={currentMediaUrl}
                  />
                ) : (
                  <audio
                    key={selectedMaterial.id}
                    ref={mediaRef}
                    controls
                    onError={() => handleMediaError(selectedMaterial.id)}
                    onLoadedMetadata={() => handleLoadedMetadata(selectedMaterial.id)}
                    className="h-9 w-full"
                    src={currentMediaUrl}
                  />
                )}
              </div>
            )
          )}

          {/* 片段列表独立滚动区 */}
          <div className="min-h-0 flex-1 overflow-y-auto p-3">
            {segmentsQuery.isLoading ? (
              <div className="py-10 text-center text-xs text-muted-foreground">
                正在加载原文片段...
              </div>
            ) : segmentsQuery.isError ? (
              <QueryErrorState
                compact
                error={segmentsQuery.error}
                fallbackMessage="加载原文片段失败"
                onRetry={() => void segmentsQuery.refetch()}
              />
            ) : segments.length === 0 ? (
              <div className="py-10 text-center text-xs text-muted-foreground">暂无原文片段</div>
            ) : (
              <div className="flex flex-col gap-1.5">
                {segments.map((seg) => {
                  const isHighlighted = highlightedSegmentId === seg.id
                  return (
                    <div
                      key={seg.id}
                      ref={(node) => {
                        if (node) {
                          segmentElementsRef.current.set(seg.id, node)
                        } else {
                          segmentElementsRef.current.delete(seg.id)
                        }
                      }}
                      className={cn(
                        'rounded-lg border px-3 py-2.5 text-xs transition-colors',
                        isHighlighted
                          ? 'border-primary/50 bg-primary/8 ring-1 ring-primary/25'
                          : 'border-transparent hover:bg-muted/40',
                      )}
                    >
                      <div className="mb-1 flex items-center gap-2 text-[11px] text-muted-foreground">
                        {seg.source_type === 'transcript' ? (
                          <button
                            type="button"
                            onClick={() => {
                              setManualMaterialId(selectedMaterial.id)
                              onClearActiveCitation?.()
                              setLocalHighlightId(seg.id)
                              seekMediaToMs(selectedMaterial.id, seg.start_ms, true)
                            }}
                            className="inline-flex cursor-pointer items-center gap-1 font-mono hover:text-foreground"
                          >
                            <Play className="h-2.5 w-2.5" />
                            {formatDurationMs(seg.start_ms)}
                          </button>
                        ) : (
                          <span className="inline-flex items-center gap-1 font-medium text-foreground/80">
                            <FileText className="h-3 w-3 shrink-0 text-muted-foreground" />
                            {seg.heading || `片段 #${seg.seq + 1}`}
                          </span>
                        )}
                        {seg.speaker && (
                          <span className="truncate font-medium text-foreground/80">
                            {seg.speaker}
                          </span>
                        )}
                      </div>
                      <p className="leading-5 text-foreground/90 whitespace-pre-wrap">{seg.text}</p>
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        </>
      )}
    </div>
  )
}
