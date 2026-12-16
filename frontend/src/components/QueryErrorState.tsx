import { RefreshCw } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { toApiError } from '@/lib/apiError'
import { cn } from '@/lib/utils'

/** 通用查询失败态组件属性 */
interface QueryErrorStateProps {
  error?: unknown
  fallbackMessage?: string
  onRetry?: () => void
  compact?: boolean
  bordered?: boolean
  className?: string
}

/** 统一列表/详情查询失败展示组件（展示可读错误原因与重试按钮，避免把失败伪装为空态） */
export function QueryErrorState({
  error,
  fallbackMessage = '加载失败，请稍后重试',
  onRetry,
  compact = false,
  bordered = false,
  className,
}: QueryErrorStateProps) {
  const message = error ? toApiError(error, fallbackMessage).message : fallbackMessage

  return (
    <div
      className={cn(
        'flex flex-col items-center justify-center text-center',
        compact ? 'gap-2 px-3 py-6' : 'gap-3 px-6 py-12',
        bordered && 'rounded-lg border border-dashed',
        className,
      )}
    >
      <p className={cn('max-w-md text-destructive', compact ? 'text-xs' : 'text-sm')}>{message}</p>
      {onRetry && (
        <Button type="button" variant="outline" size={compact ? 'xs' : 'sm'} onClick={onRetry}>
          <RefreshCw className="h-3.5 w-3.5" />
          重试
        </Button>
      )}
    </div>
  )
}
