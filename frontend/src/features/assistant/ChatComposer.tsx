import { Send, Square } from 'lucide-react'
import { useLayoutEffect, useRef } from 'react'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'

/** 底部对话输入框组件属性 */
interface ChatComposerProps {
  value: string
  disabled: boolean
  isStreaming: boolean
  placeholder: string
  onChange: (value: string) => void
  onSubmit: () => void
  onStop: () => void
}

/** 自适应高度对话输入框（Enter 发送 / Shift+Enter 换行 / 生成中切换停止按钮） */
export function ChatComposer({
  value,
  disabled,
  isStreaming,
  placeholder,
  onChange,
  onSubmit,
  onStop,
}: ChatComposerProps) {
  const textareaRef = useRef<HTMLTextAreaElement | null>(null)

  useLayoutEffect(() => {
    const el = textareaRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`
  }, [value])

  const handleKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault()
      if (!disabled && !isStreaming && value.trim()) {
        onSubmit()
      }
    }
  }

  return (
    <div className="border-t px-6 py-3.5">
      <div className="mx-auto flex w-full max-w-3xl items-end gap-2 rounded-xl border bg-background p-2 focus-within:border-ring">
        <Textarea
          ref={textareaRef}
          rows={1}
          value={value}
          disabled={disabled}
          placeholder={placeholder}
          onChange={(event) => onChange(event.target.value)}
          onKeyDown={handleKeyDown}
          className="min-h-[38px] max-h-[180px] flex-1 resize-none border-0 bg-transparent px-2 py-1.5 text-sm shadow-none focus-visible:ring-0"
        />

        {isStreaming ? (
          <Button
            type="button"
            size="sm"
            variant="destructive"
            onClick={onStop}
            className="shrink-0"
          >
            <Square className="h-3.5 w-3.5 fill-current" />
            停止
          </Button>
        ) : (
          <Button
            type="button"
            size="sm"
            disabled={disabled || !value.trim()}
            onClick={onSubmit}
            className="shrink-0"
          >
            <Send className="h-3.5 w-3.5" />
            发送
          </Button>
        )}
      </div>
    </div>
  )
}
