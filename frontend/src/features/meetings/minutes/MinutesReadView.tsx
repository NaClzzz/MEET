import { ArrowDownRight } from 'lucide-react'
import { useEffect, useRef } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Separator } from '@/components/ui/separator'
import { MinutesCitationChips } from '@/features/meetings/minutes/MinutesCitationChips'
import type { MeetingMinutesDetail, MinutesCitation } from '@/types/meeting'

/** 分块详情定位缓动时长（毫秒） */
const SCROLL_DURATION_MS = 500

/** 定位顶部预留间距（像素，与 scroll-mt-4 一致） */
const SCROLL_OFFSET_PX = 16

/** Markdown 安全渲染禁止元素列表（禁止纪要正文触发外部图片请求） */
const MARKDOWN_DISALLOWED_ELEMENTS = ['img']

/** 纪要清爽阅读视图属性 */
interface MinutesReadViewProps {
  minutes: MeetingMinutesDetail
  activeSegmentId: number | null
  onSelectCitation: (citation: MinutesCitation) => void
}

/** 将序号格式化为两位展示编号（如 01、02） */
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

/** 会议纪要四段式文档阅读视图（先总览速读，后分块详述，支持三类条目点击溯源） */
export function MinutesReadView({
  minutes,
  activeSegmentId,
  onSelectCitation,
}: MinutesReadViewProps) {
  const { overview, sections, action_items: actionItems } = minutes
  const scrollFrameRef = useRef<number | null>(null)

  useEffect(() => {
    return () => {
      if (scrollFrameRef.current !== null) {
        cancelAnimationFrame(scrollFrameRef.current)
      }
    }
  }, [])

  /** 使用短时长 easeOutCubic 缓动快速定位至下方对应分块详情 */
  const handleScrollToSection = (sectionId: string) => {
    const target = document.getElementById(`minutes-section-${sectionId}`)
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
    /** 逐帧推进容器滚动位置 */
    const step = (now: number) => {
      if (startTime === null) {
        startTime = now
      }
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
      {/* 1. 纪要总览（无 Card，类 Markdown 文档排版） */}
      <section className="flex flex-col gap-3">
        <h2 className="text-lg font-semibold tracking-tight">纪要总览</h2>
        <p className="text-base leading-7 text-foreground/90 whitespace-pre-wrap">
          {overview.summary || '暂无摘要'}
        </p>
      </section>

      {/* 2. 关键结论（支持原文引用角标） */}
      {overview.key_decisions.length > 0 && (
        <>
          <Separator />
          <section className="flex flex-col gap-3">
            <h2 className="text-lg font-semibold tracking-tight">关键结论</h2>
            <ul className="flex flex-col gap-2.5 pl-5 text-[15px] leading-7 list-disc text-foreground/90">
              {overview.key_decisions.map((decision) => (
                <li key={decision.id}>
                  <div className="flex flex-col items-start gap-1">
                    <span>{decision.text}</span>
                    <MinutesCitationChips
                      citations={decision.citations}
                      activeSegmentId={activeSegmentId}
                      onSelect={onSelectCitation}
                    />
                  </div>
                </li>
              ))}
            </ul>
          </section>
        </>
      )}

      {/* 3. 分块纪要概述（每行两列 Card 网格，点击平滑定位下方详情） */}
      {sections.length > 0 && (
        <>
          <Separator />
          <section className="flex flex-col gap-3">
            <h2 className="text-lg font-semibold tracking-tight">分块纪要概述</h2>
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              {sections.map((section, idx) => (
                <button
                  key={section.id}
                  type="button"
                  onClick={() => handleScrollToSection(section.id)}
                  className="group cursor-pointer text-left focus-visible:outline-none"
                >
                  <Card
                    size="sm"
                    className="h-full transition-colors group-hover:bg-muted/40 group-focus-visible:ring-2 group-focus-visible:ring-ring"
                  >
                    <CardHeader>
                      <CardTitle className="flex items-center justify-between gap-2 text-sm">
                        <span className="flex min-w-0 items-center gap-2">
                          <span className="font-mono text-xs text-muted-foreground">
                            {formatSectionNumber(idx)}
                          </span>
                          <span className="truncate">{section.title}</span>
                        </span>
                        <ArrowDownRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:translate-y-0.5" />
                      </CardTitle>
                    </CardHeader>
                    {section.overview && (
                      <CardContent>
                        <p className="line-clamp-3 text-xs leading-5 text-muted-foreground">
                          {section.overview}
                        </p>
                      </CardContent>
                    )}
                  </Card>
                </button>
              ))}
            </div>
          </section>
        </>
      )}

      {/* 4. 待办事项（轻量表格，支持原文引用角标） */}
      <Separator />
      <section className="flex flex-col gap-3">
        <h2 className="text-lg font-semibold tracking-tight">待办事项</h2>
        {actionItems.length === 0 ? (
          <div className="rounded-lg border border-dashed py-6 text-center text-sm text-muted-foreground">
            暂无待办事项
          </div>
        ) : (
          <div className="overflow-x-auto rounded-lg border">
            <table className="w-full text-left text-sm">
              <thead className="border-b bg-muted/40 text-xs text-muted-foreground">
                <tr>
                  <th className="px-3.5 py-2.5 font-medium">事项</th>
                  <th className="w-28 px-3.5 py-2.5 font-medium">负责人</th>
                  <th className="w-32 px-3.5 py-2.5 font-medium">截止时间</th>
                </tr>
              </thead>
              <tbody className="divide-y">
                {actionItems.map((item) => (
                  <tr key={item.id} className="hover:bg-muted/20">
                    <td className="px-3.5 py-2.5">
                      <div className="flex flex-col items-start gap-1">
                        <span>{item.title}</span>
                        <MinutesCitationChips
                          citations={item.citations}
                          activeSegmentId={activeSegmentId}
                          onSelect={onSelectCitation}
                        />
                      </div>
                    </td>
                    <td className="px-3.5 py-2.5 text-muted-foreground">{item.assignee || '-'}</td>
                    <td className="px-3.5 py-2.5 text-muted-foreground">{item.due_date || '-'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* 5. 分块纪要详情（无 Card，类 Markdown 干净排版，标题旁展示代表性引用角标） */}
      {sections.length > 0 && (
        <>
          <Separator />
          <section className="flex flex-col gap-7">
            <h2 className="text-lg font-semibold tracking-tight">分块纪要详情</h2>
            <div className="flex flex-col gap-7">
              {sections.map((section, idx) => (
                <div
                  key={section.id}
                  id={`minutes-section-${section.id}`}
                  className="flex scroll-mt-4 flex-col gap-3"
                >
                  <div className="flex flex-col items-start gap-1.5">
                    <h3 className="flex flex-wrap items-center gap-2 text-[15px] font-semibold">
                      <span className="font-mono text-xs font-medium text-muted-foreground">
                        {formatSectionNumber(idx)}
                      </span>
                      <span>{section.title}</span>
                    </h3>
                    <MinutesCitationChips
                      citations={section.citations}
                      activeSegmentId={activeSegmentId}
                      onSelect={onSelectCitation}
                    />
                  </div>

                  {section.overview && (
                    <blockquote className="border-l-2 border-border pl-3 text-sm leading-6 text-muted-foreground">
                      {section.overview}
                    </blockquote>
                  )}

                  <div className="markdown-body">
                    <ReactMarkdown
                      remarkPlugins={[remarkGfm]}
                      disallowedElements={MARKDOWN_DISALLOWED_ELEMENTS}
                      unwrapDisallowed
                    >
                      {section.detail}
                    </ReactMarkdown>
                  </div>
                </div>
              ))}
            </div>
          </section>
        </>
      )}
    </article>
  )
}
