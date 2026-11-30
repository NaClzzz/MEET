import { useState } from 'react'
import { Plus } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { cn } from '@/lib/utils'

/** 会议工作台详情 Tab 列表 */
const MEETING_TABS = ['信息编辑', '资料管理', '转写任务', '会议纪要'] as const

/** 会议工作台一级视图骨架（左侧列表 + 右侧四 Tab） */
export function MeetingsPage() {
  const [activeTab, setActiveTab] = useState<(typeof MEETING_TABS)[number]>('信息编辑')

  return (
    <div className="flex min-h-0 flex-1">
      <aside className="flex w-[272px] shrink-0 flex-col border-r">
        <div className="flex gap-2 border-b p-3">
          <Input placeholder="搜索会议" />
          <Button size="sm" disabled>
            <Plus className="h-3.5 w-3.5" />
            新建
          </Button>
        </div>
        <div className="flex flex-1 items-center justify-center p-4 text-sm text-muted-foreground">
          暂无会议
        </div>
      </aside>

      <section className="flex min-w-0 flex-1 flex-col">
        <div className="border-b px-5 pt-3.5">
          <div className="flex items-center gap-2">
            <h2 className="text-base font-semibold">未选择会议</h2>
            <Badge variant="secondary">阶段 0</Badge>
          </div>
          <div className="mt-3 flex gap-1">
            {MEETING_TABS.map((tab) => (
              <button
                key={tab}
                type="button"
                onClick={() => setActiveTab(tab)}
                className={cn(
                  'cursor-pointer border-b-2 px-3.5 py-1.5 text-sm transition-colors',
                  activeTab === tab
                    ? 'border-foreground font-medium text-foreground'
                    : 'border-transparent text-muted-foreground hover:text-foreground',
                )}
              >
                {tab}
              </button>
            ))}
          </div>
        </div>

        <div className="flex flex-1 items-center justify-center p-6 text-sm text-muted-foreground">
          {activeTab}
        </div>
      </section>
    </div>
  )
}
