import { FileText, Play, X } from 'lucide-react'
import { formatDurationMs } from '@/features/meetings/utils'
import { cn } from '@/lib/utils'
import type { MinutesCitation } from '@/types/meeting'

/** 原文引用角标组属性 */
interface MinutesCitationChipsProps {
  citations: MinutesCitation[]
  activeSegmentId?: number | null
  onSelect?: (citation: MinutesCitation) => void
  onRemove?: (segmentId: number) => void
  className?: string
}

/** 格式化单条原文引用的紧凑展示文本 */
function formatCitationLabel(citation: MinutesCitation): string {
  if (citation.source_type === 'transcript') {
    return formatDurationMs(citation.start_ms)
  }
  const heading = citation.heading?.trim()
  if (heading) {
    return heading.length > 14 ? `${heading.slice(0, 14)}…` : heading
  }
  const baseName = citation.filename.replace(/\.[^.]+$/, '')
  return baseName.length > 14 ? `${baseName.slice(0, 14)}…` : baseName
}

/** 纪要原文引用角标组件（阅读态支持点击定位右侧原文，编辑态支持点击移除） */
export function MinutesCitationChips({
  citations,
  activeSegmentId = null,
  onSelect,
  onRemove,
  className,
}: MinutesCitationChipsProps) {
  if (citations.length === 0) return null

  return (
    <span className={cn('inline-flex flex-wrap items-center gap-1 align-middle', className)}>
      {citations.map((citation) => {
        const isActive = activeSegmentId === citation.segment_id
        const label = formatCitationLabel(citation)
        const title = citation.quote ? `${citation.filename}: ${citation.quote}` : citation.filename

        if (onRemove) {
          return (
            <span
              key={citation.segment_id}
              title={title}
              className="inline-flex items-center gap-1 rounded-md border bg-muted/40 px-1.5 py-0.5 text-[11px] font-medium text-muted-foreground"
            >
              {citation.source_type === 'transcript' ? (
                <Play className="h-2.5 w-2.5 shrink-0" />
              ) : (
                <FileText className="h-2.5 w-2.5 shrink-0" />
              )}
              <span className="font-mono">{label}</span>
              <button
                type="button"
                aria-label={`移除引用 ${label}`}
                onClick={() => onRemove(citation.segment_id)}
                className="ml-0.5 inline-flex cursor-pointer items-center rounded-sm p-0.5 hover:bg-muted hover:text-foreground"
              >
                <X className="h-2.5 w-2.5" />
              </button>
            </span>
          )
        }

        return (
          <button
            key={citation.segment_id}
            type="button"
            title={title}
            onClick={() => onSelect?.(citation)}
            className={cn(
              'inline-flex cursor-pointer items-center gap-1 rounded-md border px-1.5 py-0.5 text-[11px] font-medium transition-colors',
              isActive
                ? 'border-primary bg-primary/10 text-primary'
                : 'border-border/80 bg-muted/40 text-muted-foreground hover:border-primary/50 hover:bg-accent hover:text-foreground',
            )}
          >
            {citation.source_type === 'transcript' ? (
              <Play className="h-2.5 w-2.5 shrink-0" />
            ) : (
              <FileText className="h-2.5 w-2.5 shrink-0" />
            )}
            <span className="font-mono">{label}</span>
          </button>
        )
      })}
    </span>
  )
}
