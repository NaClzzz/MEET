import { Plus } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'

/** 会议工作台详情 Tab 列表 */
const MEETING_TABS = ['信息编辑', '资料管理', '转写任务', '会议纪要'] as const

/** 会议工作台一级视图骨架（左侧列表 + 右侧四 Tab） */
export function MeetingsPage() {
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

      <Tabs defaultValue="信息编辑" className="flex min-w-0 flex-1 flex-col gap-0">
        <div className="border-b px-5 pt-3.5">
          <div className="flex items-center gap-2">
            <h2 className="text-base font-semibold">未选择会议</h2>
            <Badge variant="secondary">阶段 0</Badge>
          </div>
          <TabsList variant="line" className="mt-2 h-9 px-0">
            {MEETING_TABS.map((tab) => (
              <TabsTrigger key={tab} value={tab} className="cursor-pointer px-3">
                {tab}
              </TabsTrigger>
            ))}
          </TabsList>
        </div>

        {MEETING_TABS.map((tab) => (
          <TabsContent
            key={tab}
            value={tab}
            className="flex flex-1 items-center justify-center p-6 text-sm text-muted-foreground"
          >
            {tab}
          </TabsContent>
        ))}
      </Tabs>
    </div>
  )
}
