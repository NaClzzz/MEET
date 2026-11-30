import { Plus, Send } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'

/** 全局 AI 助手一级视图骨架（左侧知识范围 + 右侧流式对话区） */
export function AssistantPage() {
  return (
    <div className="flex min-h-0 flex-1">
      <aside className="flex w-[240px] shrink-0 flex-col border-r">
        <div className="border-b p-3">
          <Button className="w-full" size="sm" disabled>
            <Plus className="h-3.5 w-3.5" />
            新对话
          </Button>
        </div>
        <div className="flex flex-1 items-center justify-center p-4 text-sm text-muted-foreground">
          暂无已归档会议
        </div>
      </aside>

      <section className="flex min-w-0 flex-1 flex-col">
        <div className="flex flex-1 items-center justify-center p-6 text-sm text-muted-foreground">
          AI 助手
        </div>
        <div className="flex gap-2 border-t px-5 py-3">
          <Input placeholder="提问" disabled />
          <Button size="sm" disabled>
            <Send className="h-3.5 w-3.5" />
            发送
          </Button>
        </div>
      </section>
    </div>
  )
}
