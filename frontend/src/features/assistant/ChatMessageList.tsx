import { ArrowDown, MessageSquare } from 'lucide-react'
import { Link } from 'react-router'
import { useStickToBottom } from 'use-stick-to-bottom'
import { Button } from '@/components/ui/button'
import { ChatMessageItem } from '@/features/assistant/ChatMessageItem'
import type { ChatMessage } from '@/types/chat'

/** 消息流滚动列表组件属性 */
interface ChatMessageListProps {
  messages: ChatMessage[]
  hasArchivedMeetings: boolean
}

/** 支持流式自动贴底与一键回底按钮的对话消息列表 */
export function ChatMessageList({ messages, hasArchivedMeetings }: ChatMessageListProps) {
  const { scrollRef, contentRef, isAtBottom, scrollToBottom } = useStickToBottom({
    resize: 'smooth',
    initial: 'smooth',
  })

  return (
    <div className="relative min-h-0 flex-1">
      <div ref={scrollRef} className="h-full overflow-y-auto">
        <div
          ref={contentRef}
          className="mx-auto flex min-h-full w-full max-w-3xl flex-col px-6 py-6"
        >
          {messages.length === 0 ? (
            <div className="flex flex-1 flex-col items-center justify-center gap-3 text-center">
              <div className="flex h-10 w-10 items-center justify-center rounded-full bg-muted text-muted-foreground">
                <MessageSquare className="h-5 w-5" />
              </div>
              <div className="text-sm font-medium text-foreground">
                {hasArchivedMeetings ? '基于已归档会议提问' : '请先归档至少一场会议'}
              </div>
              {!hasArchivedMeetings && (
                <Link
                  to="/meetings"
                  className="inline-flex h-8 items-center rounded-md border px-3 text-xs font-medium text-foreground transition-colors hover:bg-muted"
                >
                  前往会议工作台归档纪要
                </Link>
              )}
            </div>
          ) : (
            <div className="flex flex-col gap-6">
              {messages.map((message) => (
                <ChatMessageItem key={message.id} message={message} />
              ))}
            </div>
          )}
        </div>
      </div>

      {!isAtBottom && messages.length > 0 && (
        <div className="pointer-events-none absolute right-6 bottom-4">
          <Button
            type="button"
            size="icon-sm"
            variant="outline"
            className="pointer-events-auto rounded-full bg-background shadow-sm"
            onClick={() => void scrollToBottom()}
            aria-label="回到底部"
          >
            <ArrowDown className="h-4 w-4" />
          </Button>
        </div>
      )}
    </div>
  )
}
