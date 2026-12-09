import { AlertCircle, ArrowUpRight, BookOpen, ChevronDown, Loader2 } from 'lucide-react'
import { useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { Link } from 'react-router'
import remarkGfm from 'remark-gfm'
import { Badge } from '@/components/ui/badge'
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from '@/components/ui/collapsible'
import { cn } from '@/lib/utils'
import type { ChatMessage, ChatSourceItem } from '@/types/chat'

/** 单条对话消息渲染属性 */
interface ChatMessageItemProps {
  message: ChatMessage
}

/** 将毫秒时间戳格式化为 MM:SS */
function formatMs(ms: number | null): string | null {
  if (ms === null || ms < 0) return null
  const totalSeconds = Math.floor(ms / 1000)
  const minutes = Math.floor(totalSeconds / 60)
  const seconds = totalSeconds % 60
  return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`
}

/** 将切片来源类型映射为中文徽标文本 */
function getSourceTypeLabel(sourceType: string): string {
  if (sourceType === 'minutes') return '纪要'
  if (sourceType === 'transcript') return '逐字稿'
  if (sourceType === 'markdown') return 'Markdown'
  return sourceType
}

/** 构造参考来源副元信息文本（小节标题 / 说话人 / 时间区间） */
function buildSourceMeta(source: ChatSourceItem): string | null {
  const parts: string[] = []
  if (source.heading) parts.push(source.heading)
  if (source.speaker) parts.push(source.speaker)
  const start = formatMs(source.start_ms)
  const end = formatMs(source.end_ms)
  if (start && end) {
    parts.push(`${start}-${end}`)
  } else if (start) {
    parts.push(start)
  }
  return parts.length > 0 ? parts.join(' · ') : null
}

/** 默认折叠的轻量参考来源列表组件 */
function SourcesCollapsible({ sources }: { sources: ChatSourceItem[] }) {
  const [open, setOpen] = useState(false)

  return (
    <Collapsible open={open} onOpenChange={setOpen} className="mt-3">
      <CollapsibleTrigger className="inline-flex items-center gap-1.5 rounded-md border bg-muted/40 px-2.5 py-1 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground">
        <BookOpen className="h-3.5 w-3.5" />
        <span>参考来源 ({sources.length})</span>
        <ChevronDown
          className={cn('h-3.5 w-3.5 transition-transform duration-150', open && 'rotate-180')}
        />
      </CollapsibleTrigger>

      <CollapsibleContent className="mt-2">
        <div className="grid gap-2 sm:grid-cols-2">
          {sources.map((source) => {
            const meta = buildSourceMeta(source)
            return (
              <div
                key={source.chunk_id}
                className="flex flex-col gap-1.5 rounded-lg border bg-card p-3 text-xs"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                    <span className="truncate font-medium text-foreground">
                      {source.meeting_title}
                    </span>
                    <Badge variant="secondary" className="h-4 px-1.5 text-[10px]">
                      {getSourceTypeLabel(source.source_type)}
                    </Badge>
                  </div>
                  <Link
                    to={`/meetings?meetingId=${source.meeting_id}&tab=minutes`}
                    className="inline-flex shrink-0 items-center gap-0.5 text-[11px] text-muted-foreground transition-colors hover:text-foreground"
                    title="跳转至会议纪要"
                  >
                    <span>纪要</span>
                    <ArrowUpRight className="h-3 w-3" />
                  </Link>
                </div>

                {meta && <div className="truncate text-[11px] text-muted-foreground">{meta}</div>}

                <p className="line-clamp-3 leading-relaxed text-muted-foreground">
                  {source.snippet}
                </p>
              </div>
            )
          })}
        </div>
      </CollapsibleContent>
    </Collapsible>
  )
}

/** 单条对话消息气泡（用户消息右对齐，AI 回复支持 Markdown 与折叠参考来源） */
export function ChatMessageItem({ message }: ChatMessageItemProps) {
  if (message.role === 'user') {
    return (
      <div className="flex justify-end">
        <div className="max-w-[80%] rounded-2xl bg-primary px-4 py-2.5 text-sm leading-relaxed whitespace-pre-wrap break-words text-primary-foreground">
          {message.content}
        </div>
      </div>
    )
  }

  const isStreaming = message.status === 'streaming'
  const hasContent = message.content.length > 0
  const hasSources = (message.sources?.length ?? 0) > 0

  return (
    <div className="flex flex-col">
      {isStreaming && !hasContent ? (
        <div className="inline-flex items-center gap-2 py-1 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />
          <span>检索并生成回答中…</span>
        </div>
      ) : (
        hasContent && (
          <div className="text-sm leading-7 text-foreground [&_blockquote]:my-2 [&_blockquote]:border-l-2 [&_blockquote]:border-border [&_blockquote]:pl-3 [&_blockquote]:text-muted-foreground [&_code]:rounded [&_code]:bg-muted [&_code]:px-1 [&_code]:py-0.5 [&_code]:font-mono [&_code]:text-xs [&_h1]:mt-4 [&_h1]:mb-2 [&_h1]:text-base [&_h1]:font-semibold [&_h2]:mt-4 [&_h2]:mb-2 [&_h2]:text-sm [&_h2]:font-semibold [&_h3]:mt-3 [&_h3]:mb-1 [&_h3]:text-sm [&_h3]:font-medium [&_li]:my-1 [&_ol]:my-2 [&_ol]:list-decimal [&_ol]:pl-5 [&_p]:my-2 [&_p:first-child]:mt-0 [&_p:last-child]:mb-0 [&_pre]:my-2 [&_pre]:overflow-x-auto [&_pre]:rounded-md [&_pre]:bg-muted [&_pre]:p-3 [&_pre_code]:bg-transparent [&_pre_code]:p-0 [&_table]:my-2 [&_table]:w-full [&_table]:border-collapse [&_td]:border [&_td]:px-2 [&_td]:py-1 [&_th]:border [&_th]:bg-muted/50 [&_th]:px-2 [&_th]:py-1 [&_th]:text-left [&_ul]:my-2 [&_ul]:list-disc [&_ul]:pl-5">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{message.content}</ReactMarkdown>
            {isStreaming && (
              <span
                className="ml-1 inline-block h-3.5 w-1.5 animate-pulse rounded-xs bg-foreground/60 align-middle"
                aria-hidden="true"
              />
            )}
          </div>
        )
      )}

      {message.error && (
        <div className="mt-2 inline-flex items-center gap-1.5 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">
          <AlertCircle className="h-3.5 w-3.5 shrink-0" />
          <span>{message.error}</span>
        </div>
      )}

      {hasSources && <SourcesCollapsible sources={message.sources!} />}
    </div>
  )
}
