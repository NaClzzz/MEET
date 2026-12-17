import { ArrowDownRight } from 'lucide-react'
import { useEffect, useMemo, useRef } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Separator } from '@/components/ui/separator'
import { MinutesCitationChips } from '@/features/meetings/minutes/MinutesCitationChips'
import { computeMinutesDiff, type DiffEntryKind } from '@/features/meetings/minutes/diff'
import type { MeetingMinutesDetail, MinutesCitation, MinutesRevisionPreview } from '@/types/meeting'

/** 分块详情定位缓动时长（毫秒） */
const SCROLL_DURATION_MS = 500

/** 定位顶部预留间距（像素） */
const SCROLL_OFFSET_PX = 16

/** 左侧原地 Diff 预览视图属性 */
interface MinutesDiffViewProps {
  minutes: MeetingMinutesDetail
  preview: MinutesRevisionPreview
  activeSegmentId: number | null
  onSelectCitation: (citation: MinutesCitation) => void
}

/** 将序号格式化为两位展示编号 */
function formatSectionNumber(index: number): string {
  return String(index + 1).padStart(2, '0')
}

/** 查找目标元素最近的纵向可滚动祖先容器 */
function findScrollContainer(element: HTMLElement): HTMLElement | null {
  let parent = element.parentElement
  while (parent) {
    const { overflowY } = window.getComputedStyle(parent)
    if (
      (overflowY === 'auto' || overflowY === 'scroll') &&
      parent.scrollHeight > parent.clientHeight
    ) {
      return parent
    }
    parent = parent.parentElement
  }
  return null
}

/** Markdown 安全渲染禁止元素列表（禁止未确认及阅读态触发外部图片请求） */
const MARKDOWN_DISALLOWED_ELEMENTS = ['img']

/** 更新条目新旧引用对照角标属性 */
interface DiffCitationChipsProps {
  before: MinutesCitation[]
  after: MinutesCitation[]
  changed: boolean
  activeSegmentId: number | null
  onSelect: (citation: MinutesCitation) => void
}

/** 渲染更新条目的新旧引用对照（保留、移除、新增角标均支持点击联动原文溯源） */
function DiffCitationChips({
  before,
  after,
  changed,
  activeSegmentId,
  onSelect,
}: DiffCitationChipsProps) {
  if (!changed) {
    return (
      <MinutesCitationChips
        citations={after}
        activeSegmentId={activeSegmentId}
        onSelect={onSelect}
      />
    )
  }

  const beforeIds = new Set(before.map((c) => c.segment_id))
  const afterIds = new Set(after.map((c) => c.segment_id))
  const kept = after.filter((c) => beforeIds.has(c.segment_id))
  const removed = before.filter((c) => !afterIds.has(c.segment_id))
  const added = after.filter((c) => !beforeIds.has(c.segment_id))

  if (kept.length === 0 && removed.length === 0 && added.length === 0) {
    return null
  }

  return (
    <div className="flex flex-wrap items-center gap-1">
      <MinutesCitationChips
        citations={kept}
        activeSegmentId={activeSegmentId}
        onSelect={onSelect}
      />
      <MinutesCitationChips
        citations={removed}
        tone="removed"
        activeSegmentId={activeSegmentId}
        onSelect={onSelect}
      />
      <MinutesCitationChips
        citations={added}
        tone="added"
        activeSegmentId={activeSegmentId}
        onSelect={onSelect}
      />
    </div>
  )
}

/** 根据 Diff 变更类型渲染紧凑状态角标 */
function DiffKindBadge({ kind }: { kind: DiffEntryKind }) {
  if (kind === 'unchanged') return null
  if (kind === 'added') {
    return (
      <Badge
        variant="outline"
        className="h-4 border-emerald-500/40 bg-emerald-500/10 px-1.5 text-[10px] text-emerald-700 dark:text-emerald-400"
      >
        新增
      </Badge>
    )
  }
  if (kind === 'deleted') {
    return (
      <Badge
        variant="outline"
        className="h-4 border-destructive/40 bg-destructive/10 px-1.5 text-[10px] text-destructive"
      >
        删除
      </Badge>
    )
  }
  return (
    <Badge
      variant="outline"
      className="h-4 border-amber-500/40 bg-amber-500/10 px-1.5 text-[10px] text-amber-700 dark:text-amber-400"
    >
      修改
    </Badge>
  )
}

/** 左侧纪要原地 Diff 对比视图（沿用五段式排版，高亮增/改/删并保持溯源角标联动） */
export function MinutesDiffView({
  minutes,
  preview,
  activeSegmentId,
  onSelectCitation,
}: MinutesDiffViewProps) {
  const diff = useMemo(() => computeMinutesDiff(minutes, preview), [minutes, preview])
  const scrollFrameRef = useRef<number | null>(null)

  useEffect(() => {
    return () => {
      if (scrollFrameRef.current !== null) {
        cancelAnimationFrame(scrollFrameRef.current)
      }
    }
  }, [])

  /** 平滑滚动定位至下方对应分块详情 */
  const handleScrollToSection = (sectionId: string) => {
    const target = document.getElementById(`minutes-diff-section-${sectionId}`)
    if (!target) return

    const container = findScrollContainer(target)
    if (!container) {
      target.scrollIntoView({ behavior: 'smooth', block: 'start' })
      return
    }

    if (scrollFrameRef.current !== null) {
      cancelAnimationFrame(scrollFrameRef.current)
      scrollFrameRef.current = null
    }

    const startTop = container.scrollTop
    const maxTop = Math.max(0, container.scrollHeight - container.clientHeight)
    const deltaTop =
      target.getBoundingClientRect().top - container.getBoundingClientRect().top - SCROLL_OFFSET_PX
    const endTop = Math.min(maxTop, Math.max(0, startTop + deltaTop))
    const distance = endTop - startTop
    if (Math.abs(distance) < 1) return

    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      container.scrollTop = endTop
      return
    }

    let startTime: number | null = null
    const step = (now: number) => {
      if (startTime === null) startTime = now
      const progress = Math.min(1, (now - startTime) / SCROLL_DURATION_MS)
      const eased = 1 - (1 - progress) ** 3
      container.scrollTop = startTop + distance * eased
      if (progress < 1) {
        scrollFrameRef.current = requestAnimationFrame(step)
      } else {
        scrollFrameRef.current = null
      }
    }
    scrollFrameRef.current = requestAnimationFrame(step)
  }

  return (
    <article className="flex flex-col gap-7">
      {/* 1. 纪要总览 */}
      <section className="flex flex-col gap-3">
        <div className="flex items-center gap-2">
          <h2 className="text-lg font-semibold tracking-tight">纪要总览</h2>
          {diff.summary.changed && <DiffKindBadge kind="updated" />}
        </div>
        {diff.summary.changed ? (
          <div className="flex flex-col gap-2">
            <p className="rounded-md border border-destructive/25 bg-destructive/5 px-3 py-2 text-[15px] leading-7 text-muted-foreground line-through whitespace-pre-wrap">
              {diff.summary.before || '暂无摘要'}
            </p>
            <p className="rounded-md border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-base leading-7 text-foreground whitespace-pre-wrap">
              {diff.summary.after}
            </p>
          </div>
        ) : (
          <p className="text-base leading-7 text-foreground/90 whitespace-pre-wrap">
            {diff.summary.after || '暂无摘要'}
          </p>
        )}
      </section>

      {/* 2. 关键结论 */}
      {diff.keyDecisions.length > 0 && (
        <>
          <Separator />
          <section className="flex flex-col gap-3">
            <h2 className="text-lg font-semibold tracking-tight">关键结论</h2>
            <ul className="flex flex-col gap-2.5 pl-5 text-[15px] leading-7 list-disc text-foreground/90">
              {diff.keyDecisions.map((entry) => {
                if (entry.kind === 'unchanged' && entry.after) {
                  return (
                    <li key={entry.id}>
                      <div className="flex flex-col items-start gap-1">
                        <span>{entry.after.text}</span>
                        <MinutesCitationChips
                          citations={entry.after.citations}
                          activeSegmentId={activeSegmentId}
                          onSelect={onSelectCitation}
                        />
                      </div>
                    </li>
                  )
                }

                if (entry.kind === 'added' && entry.after) {
                  return (
                    <li key={entry.id}>
                      <div className="flex flex-col items-start gap-1 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <DiffKindBadge kind="added" />
                          <span>{entry.after.text}</span>
                        </div>
                        <MinutesCitationChips
                          citations={entry.after.citations}
                          activeSegmentId={activeSegmentId}
                          onSelect={onSelectCitation}
                        />
                      </div>
                    </li>
                  )
                }

                if (entry.kind === 'deleted' && entry.before) {
                  return (
                    <li key={entry.id}>
                      <div className="flex flex-col items-start gap-1 rounded-md border border-destructive/25 bg-destructive/5 px-2.5 py-1.5 opacity-80">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <DiffKindBadge kind="deleted" />
                          <span className="text-muted-foreground line-through">
                            {entry.before.text}
                          </span>
                        </div>
                        <MinutesCitationChips
                          citations={entry.before.citations}
                          activeSegmentId={activeSegmentId}
                          onSelect={onSelectCitation}
                        />
                      </div>
                    </li>
                  )
                }

                // updated
                return (
                  <li key={entry.id}>
                    <div className="flex flex-col items-start gap-1.5 rounded-md border border-amber-500/35 bg-amber-500/5 px-2.5 py-2">
                      <DiffKindBadge kind="updated" />
                      {entry.textChanged && entry.before && (
                        <span className="text-sm text-muted-foreground line-through">
                          {entry.before.text}
                        </span>
                      )}
                      {entry.after && <span>{entry.after.text}</span>}
                      {entry.after && (
                        <DiffCitationChips
                          before={entry.before?.citations ?? []}
                          after={entry.after.citations}
                          changed={entry.citationsChanged}
                          activeSegmentId={activeSegmentId}
                          onSelect={onSelectCitation}
                        />
                      )}
                    </div>
                  </li>
                )
              })}
            </ul>
          </section>
        </>
      )}

      {/* 3. 分块纪要概述卡片 */}
      {diff.sections.length > 0 && (
        <>
          <Separator />
          <section className="flex flex-col gap-3">
            <h2 className="text-lg font-semibold tracking-tight">分块纪要概述</h2>
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              {diff.sections.map((entry, idx) => {
                const display = entry.after ?? entry.before
                if (!display) return null
                const cardClass =
                  entry.kind === 'added'
                    ? 'border-emerald-500/40 bg-emerald-500/5'
                    : entry.kind === 'deleted'
                      ? 'border-destructive/30 bg-destructive/5 opacity-75'
                      : entry.kind === 'updated'
                        ? 'border-amber-500/40 bg-amber-500/5'
                        : ''

                return (
                  <button
                    key={entry.id}
                    type="button"
                    onClick={() => handleScrollToSection(entry.id)}
                    className="group cursor-pointer text-left focus-visible:outline-none"
                  >
                    <Card
                      size="sm"
                      className={`h-full transition-colors group-hover:bg-muted/40 group-focus-visible:ring-2 group-focus-visible:ring-ring ${cardClass}`}
                    >
                      <CardHeader>
                        <CardTitle className="flex items-center justify-between gap-2 text-sm">
                          <span className="flex min-w-0 items-center gap-2">
                            <span className="font-mono text-xs text-muted-foreground">
                              {formatSectionNumber(idx)}
                            </span>
                            <span
                              className={`truncate ${entry.kind === 'deleted' ? 'line-through text-muted-foreground' : ''}`}
                            >
                              {display.title}
                            </span>
                          </span>
                          <span className="flex shrink-0 items-center gap-1.5">
                            <DiffKindBadge kind={entry.kind} />
                            <ArrowDownRight className="h-3.5 w-3.5 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:translate-y-0.5" />
                          </span>
                        </CardTitle>
                      </CardHeader>
                      {display.overview && (
                        <CardContent>
                          <p
                            className={`line-clamp-3 text-xs leading-5 text-muted-foreground ${entry.kind === 'deleted' ? 'line-through' : ''}`}
                          >
                            {display.overview}
                          </p>
                        </CardContent>
                      )}
                    </Card>
                  </button>
                )
              })}
            </div>
          </section>
        </>
      )}

      {/* 4. 待办事项表格 */}
      <Separator />
      <section className="flex flex-col gap-3">
        <h2 className="text-lg font-semibold tracking-tight">待办事项</h2>
        {diff.actionItems.length === 0 ? (
          <div className="rounded-lg border border-dashed py-6 text-center text-sm text-muted-foreground">
            暂无待办事项
          </div>
        ) : (
          <div className="overflow-x-auto rounded-lg border">
            <table className="w-full text-left text-sm">
              <thead className="border-b bg-muted/40 text-xs text-muted-foreground">
                <tr>
                  <th className="px-3.5 py-2.5 font-medium">事项</th>
                  <th className="w-32 px-3.5 py-2.5 font-medium">负责人</th>
                  <th className="w-36 px-3.5 py-2.5 font-medium">截止时间</th>
                </tr>
              </thead>
              <tbody className="divide-y">
                {diff.actionItems.map((entry) => {
                  const rowClass =
                    entry.kind === 'added'
                      ? 'bg-emerald-500/10'
                      : entry.kind === 'deleted'
                        ? 'bg-destructive/5 opacity-80'
                        : entry.kind === 'updated'
                          ? 'bg-amber-500/5'
                          : 'hover:bg-muted/20'

                  const display = entry.after ?? entry.before
                  if (!display) return null

                  return (
                    <tr key={entry.id} className={rowClass}>
                      <td className="px-3.5 py-2.5">
                        <div className="flex flex-col items-start gap-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <DiffKindBadge kind={entry.kind} />
                            {entry.kind === 'updated' && entry.titleChanged && entry.before ? (
                              <div className="flex flex-col gap-0.5">
                                <span className="text-xs text-muted-foreground line-through">
                                  {entry.before.title}
                                </span>
                                <span>{display.title}</span>
                              </div>
                            ) : (
                              <span
                                className={
                                  entry.kind === 'deleted'
                                    ? 'text-muted-foreground line-through'
                                    : ''
                                }
                              >
                                {display.title}
                              </span>
                            )}
                          </div>
                          {entry.kind === 'updated' && entry.after ? (
                            <DiffCitationChips
                              before={entry.before?.citations ?? []}
                              after={entry.after.citations}
                              changed={entry.citationsChanged}
                              activeSegmentId={activeSegmentId}
                              onSelect={onSelectCitation}
                            />
                          ) : (
                            <MinutesCitationChips
                              citations={display.citations}
                              tone={
                                entry.kind === 'added'
                                  ? 'added'
                                  : entry.kind === 'deleted'
                                    ? 'removed'
                                    : 'default'
                              }
                              activeSegmentId={activeSegmentId}
                              onSelect={onSelectCitation}
                            />
                          )}
                        </div>
                      </td>
                      <td className="px-3.5 py-2.5 text-muted-foreground">
                        {entry.kind === 'updated' && entry.assigneeChanged && entry.before ? (
                          <div className="flex flex-col text-xs">
                            <span className="line-through">{entry.before.assignee || '-'}</span>
                            <span className="font-medium text-foreground">
                              {display.assignee || '-'}
                            </span>
                          </div>
                        ) : (
                          <span className={entry.kind === 'deleted' ? 'line-through' : ''}>
                            {display.assignee || '-'}
                          </span>
                        )}
                      </td>
                      <td className="px-3.5 py-2.5 text-muted-foreground">
                        {entry.kind === 'updated' && entry.dueDateChanged && entry.before ? (
                          <div className="flex flex-col text-xs">
                            <span className="line-through">{entry.before.due_date || '-'}</span>
                            <span className="font-medium text-foreground">
                              {display.due_date || '-'}
                            </span>
                          </div>
                        ) : (
                          <span className={entry.kind === 'deleted' ? 'line-through' : ''}>
                            {display.due_date || '-'}
                          </span>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* 5. 分块纪要详情 */}
      {diff.sections.length > 0 && (
        <>
          <Separator />
          <section className="flex flex-col gap-7">
            <h2 className="text-lg font-semibold tracking-tight">分块纪要详情</h2>
            <div className="flex flex-col gap-7">
              {diff.sections.map((entry, idx) => {
                const display = entry.after ?? entry.before
                if (!display) return null

                const boxClass =
                  entry.kind === 'added'
                    ? 'rounded-lg border border-emerald-500/35 bg-emerald-500/5 p-4'
                    : entry.kind === 'deleted'
                      ? 'rounded-lg border border-destructive/30 bg-destructive/5 p-4 opacity-80'
                      : entry.kind === 'updated'
                        ? 'rounded-lg border border-amber-500/35 bg-amber-500/5 p-4'
                        : ''

                return (
                  <div
                    key={entry.id}
                    id={`minutes-diff-section-${entry.id}`}
                    className={`flex scroll-mt-4 flex-col gap-3 ${boxClass}`}
                  >
                    <div className="flex flex-col items-start gap-1.5">
                      <h3 className="flex flex-wrap items-center gap-2 text-[15px] font-semibold">
                        <span className="font-mono text-xs font-medium text-muted-foreground">
                          {formatSectionNumber(idx)}
                        </span>
                        <DiffKindBadge kind={entry.kind} />
                        {entry.kind === 'updated' && entry.titleChanged && entry.before ? (
                          <>
                            <span className="text-sm font-normal text-muted-foreground line-through">
                              {entry.before.title}
                            </span>
                            <span>{display.title}</span>
                          </>
                        ) : (
                          <span
                            className={
                              entry.kind === 'deleted' ? 'text-muted-foreground line-through' : ''
                            }
                          >
                            {display.title}
                          </span>
                        )}
                      </h3>
                      {entry.kind === 'updated' && entry.after ? (
                        <DiffCitationChips
                          before={entry.before?.citations ?? []}
                          after={entry.after.citations}
                          changed={entry.citationsChanged}
                          activeSegmentId={activeSegmentId}
                          onSelect={onSelectCitation}
                        />
                      ) : (
                        <MinutesCitationChips
                          citations={display.citations}
                          tone={
                            entry.kind === 'added'
                              ? 'added'
                              : entry.kind === 'deleted'
                                ? 'removed'
                                : 'default'
                          }
                          activeSegmentId={activeSegmentId}
                          onSelect={onSelectCitation}
                        />
                      )}
                    </div>

                    {entry.kind === 'updated' && entry.overviewChanged ? (
                      <div className="flex flex-col gap-1.5">
                        {entry.before?.overview && (
                          <blockquote className="border-l-2 border-destructive/40 pl-3 text-sm leading-6 text-muted-foreground line-through">
                            {entry.before.overview}
                          </blockquote>
                        )}
                        {display.overview && (
                          <blockquote className="border-l-2 border-emerald-500/60 pl-3 text-sm leading-6 text-foreground">
                            {display.overview}
                          </blockquote>
                        )}
                      </div>
                    ) : (
                      display.overview && (
                        <blockquote
                          className={`border-l-2 border-border pl-3 text-sm leading-6 text-muted-foreground ${entry.kind === 'deleted' ? 'line-through' : ''}`}
                        >
                          {display.overview}
                        </blockquote>
                      )
                    )}

                    {entry.kind === 'updated' && entry.detailChanged && entry.before ? (
                      <div className="flex flex-col gap-2.5">
                        <div className="markdown-body rounded-md border border-destructive/25 bg-destructive/5 px-3 py-2 text-muted-foreground line-through">
                          <ReactMarkdown
                            remarkPlugins={[remarkGfm]}
                            disallowedElements={MARKDOWN_DISALLOWED_ELEMENTS}
                            unwrapDisallowed
                          >
                            {entry.before.detail}
                          </ReactMarkdown>
                        </div>
                        <div className="markdown-body rounded-md border border-emerald-500/30 bg-emerald-500/10 px-3 py-2">
                          <ReactMarkdown
                            remarkPlugins={[remarkGfm]}
                            disallowedElements={MARKDOWN_DISALLOWED_ELEMENTS}
                            unwrapDisallowed
                          >
                            {display.detail}
                          </ReactMarkdown>
                        </div>
                      </div>
                    ) : (
                      <div
                        className={`markdown-body ${entry.kind === 'deleted' ? 'text-muted-foreground line-through' : ''}`}
                      >
                        <ReactMarkdown
                          remarkPlugins={[remarkGfm]}
                          disallowedElements={MARKDOWN_DISALLOWED_ELEMENTS}
                          unwrapDisallowed
                        >
                          {display.detail}
                        </ReactMarkdown>
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          </section>
        </>
      )}
    </article>
  )
}
