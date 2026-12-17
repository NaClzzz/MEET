import { FileText, Play, X } from 'lucide-react'
import { formatDurationMs } from '@/features/meetings/utils'
import { cn } from '@/lib/utils'
import type { MinutesCitation } from '@/types/meeting'

/** 原文引用角标语义风格 */
export type CitationChipTone = 'default' | 'added' | 'removed'

/** 原文引用角标组属性 */
interface MinutesCitationChipsProps {
  citations: MinutesCitation[]
  activeSegmentId?: number | null
  tone?: CitationChipTone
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

/** 纪要原文引用角标组件（阅读态与 Diff 态支持点击定位右侧原文，编辑态支持点击移除） */
export function MinutesCitationChips({
  citations,
  activeSegmentId = null,
  tone = 'default',
  onSelect,
  onRemove,
  className,
}: MinutesCitationChipsProps) {
  if (citations.length === 0) return null

  return (
    <div className={cn('flex flex-wrap items-center gap-1', className)}>
      {citations.map((citation) => {
        const isActive = activeSegmentId === citation.segment_id
        const label = formatCitationLabel(citation)
        const title = citation.quote ? `${citation.filename}: ${citation.quote}` : citation.filename

        if (onRemove) {
          return (
            <span
              key={citation.segment_id}
              title={title}
              className="inline-flex h-5 items-center gap-1 rounded border bg-muted/40 px-1.5 text-[10px] leading-none font-medium text-muted-foreground"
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

        const toneClass = isActive
          ? 'border-primary bg-primary/10 text-primary'
          : tone === 'added'
            ? 'border-emerald-500/45 bg-emerald-500/10 text-emerald-700 hover:border-emerald-500 dark:text-emerald-400'
            : tone === 'removed'
              ? 'border-destructive/40 bg-destructive/10 text-destructive line-through opacity-85 hover:border-destructive'
              : 'border-border/80 bg-muted/40 text-muted-foreground hover:border-primary/50 hover:bg-accent hover:text-foreground'

        return (
          <button
            key={citation.segment_id}
            type="button"
            title={title}
            onClick={() => onSelect?.(citation)}
            className={cn(
              'inline-flex h-5 cursor-pointer items-center gap-1 rounded border px-1.5 text-[10px] leading-none font-medium transition-colors',
              toneClass,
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
    </div>
  )
}
