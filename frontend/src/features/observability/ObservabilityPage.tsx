import { Card, CardContent } from '@/components/ui/card'

/** 阶段 0 观测 KPI 占位卡片列表 */
const KPI_ITEMS = ['总调用量', '成功率', '累计 Token', '平均耗时 / TTFT'] as const

/** 运行观测一级视图骨架（指标卡片 + 趋势与 Trace 占位） */
export function ObservabilityPage() {
  return (
    <div className="flex-1 overflow-auto p-5">
      <div className="grid grid-cols-4 gap-3">
        {KPI_ITEMS.map((label) => (
          <Card key={label}>
            <CardContent className="p-4">
              <div className="text-xs text-muted-foreground">{label}</div>
              <div className="mt-1 text-2xl font-semibold">--</div>
            </CardContent>
          </Card>
        ))}
      </div>
      <Card className="mt-4">
        <CardContent className="flex h-48 items-center justify-center p-4 text-sm text-muted-foreground">
          运行观测
        </CardContent>
      </Card>
    </div>
  )
}
