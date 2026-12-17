import { AlertCircle, AlertTriangle, Check, Loader2, Sparkles, X } from 'lucide-react'
import { useMemo, type KeyboardEvent } from 'react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { computeMinutesDiff } from '@/features/meetings/minutes/diff'
import type {
  MeetingMinutesDetail,
  MinutesActiveRevision,
  MinutesRevisionStage,
} from '@/types/meeting'

/** 修订指令最大字符数上限 */
const MAX_INSTRUCTION_LENGTH = 2000

/** 局部修订实时阶段中文文案映射 */
const REVISION_STAGE_LABELS: Record<MinutesRevisionStage, string> = {
  PREPARING_REVISION: '整理草稿与原文',
  GENERATING_PATCH: '生成局部修订方案',
  DETERMINISTIC_CHECKING: '校验引用与结构',
  BUILDING_PREVIEW: '构建 Diff 预览',
  AWAITING_CONFIRMATION: '等待确认',
  APPLIED: '已应用',
  REJECTED: '已放弃',
  FAILED: '修订失败',
}

/** 右栏 Agent 局部修订面板属性 */
interface MinutesRevisionPanelProps {
  minutes: MeetingMinutesDetail
  activeRevision: MinutesActiveRevision | null
  instructionDraft: string
  isSubmitting: boolean
  isAccepting: boolean
  isRejecting: boolean
  onInstructionChange: (value: string) => void
  onSubmitRevision: (instruction: string) => Promise<void>
  onAcceptRevision: (revisionId: string) => Promise<void>
  onRejectRevision: (revisionId: string, originalInstruction: string) => Promise<void>
}

/** Tab 4 右栏顶部 Agent 自然语言局部修订面板（仅草稿非编辑态挂载） */
export function MinutesRevisionPanel({
  minutes,
  activeRevision,
  instructionDraft,
  isSubmitting,
  isAccepting,
  isRejecting,
  onInstructionChange,
  onSubmitRevision,
  onAcceptRevision,
  onRejectRevision,
}: MinutesRevisionPanelProps) {
  const diffStats = useMemo(() => {
    if (activeRevision?.status !== 'awaiting_confirmation' || !activeRevision.preview) {
      return null
    }
    return computeMinutesDiff(minutes, activeRevision.preview).stats
  }, [minutes, activeRevision])

  const trimmed = instructionDraft.trim()
  const isOverLimit = trimmed.length > MAX_INSTRUCTION_LENGTH
  const canSubmit = trimmed.length > 0 && !isOverLimit && !isSubmitting

  /** 发起自然语言局部修订 */
  const handleSubmit = () => {
    if (!canSubmit) return
    void onSubmitRevision(trimmed)
  }

  /** 支持 Ctrl/Cmd + Enter 快捷发起修订 */
  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
      event.preventDefault()
      handleSubmit()
    }
  }

  return (
    <div className="flex flex-col gap-3 border-b bg-muted/20 px-4 py-3.5">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-sm font-medium">
          <Sparkles className="h-3.5 w-3.5 text-primary" />
          <span>AI 局部修订</span>
        </div>
        {activeRevision?.status === 'running' && (
          <Badge variant="secondary" className="h-5 px-1.5 text-[11px]">
            修订中
          </Badge>
        )}
        {activeRevision?.status === 'awaiting_confirmation' && (
          <Badge
            variant="outline"
            className="h-5 border-amber-500/40 bg-amber-500/10 px-1.5 text-[11px] text-amber-700 dark:text-amber-400"
          >
            待确认
          </Badge>
        )}
      </div>

      {/* 1. 运行中态：展示阶段进度与当前指令 */}
      {activeRevision?.status === 'running' && (
        <div className="flex flex-col gap-2 rounded-md border bg-background px-3 py-2.5 text-xs">
          <div className="flex items-center gap-2 text-muted-foreground">
            <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-primary" />
            <span>{REVISION_STAGE_LABELS[activeRevision.stage] ?? '正在修订'}</span>
          </div>
          <p className="line-clamp-2 text-foreground/80">{activeRevision.instruction}</p>
        </div>
      )}

      {/* 2. 挂起待确认态：展示指令、变更摘要、统计与整批应用/放弃按钮 */}
      {activeRevision?.status === 'awaiting_confirmation' && (
        <div className="flex flex-col gap-2.5">
          <div className="flex flex-col gap-1.5 rounded-md border bg-background px-3 py-2.5 text-xs">
            <p className="line-clamp-2 text-muted-foreground">{activeRevision.instruction}</p>
            {activeRevision.change_summary && (
              <p className="leading-5 text-foreground">{activeRevision.change_summary}</p>
            )}
            {diffStats && (
              <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
                {diffStats.added > 0 && (
                  <Badge
                    variant="outline"
                    className="h-4 border-emerald-500/40 bg-emerald-500/10 px-1.5 text-[10px] text-emerald-700 dark:text-emerald-400"
                  >
                    +{diffStats.added} 新增
                  </Badge>
                )}
                {diffStats.updated > 0 && (
                  <Badge
                    variant="outline"
                    className="h-4 border-amber-500/40 bg-amber-500/10 px-1.5 text-[10px] text-amber-700 dark:text-amber-400"
                  >
                    ~{diffStats.updated} 修改
                  </Badge>
                )}
                {diffStats.deleted > 0 && (
                  <Badge
                    variant="outline"
                    className="h-4 border-destructive/40 bg-destructive/10 px-1.5 text-[10px] text-destructive"
                  >
                    -{diffStats.deleted} 删除
                  </Badge>
                )}
              </div>
            )}
          </div>

          {activeRevision.validation_warnings.length > 0 && (
            <div className="flex items-start gap-2 rounded-md border border-amber-500/35 bg-amber-500/10 px-2.5 py-2 text-xs text-amber-800 dark:text-amber-300">
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <div className="flex flex-col gap-0.5 leading-5">
                {activeRevision.validation_warnings.map((warn, idx) => (
                  <span key={idx}>{warn}</span>
                ))}
              </div>
            </div>
          )}

          <div className="flex items-center justify-end gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={isAccepting || isRejecting}
              onClick={() =>
                void onRejectRevision(activeRevision.revision_id, activeRevision.instruction)
              }
            >
              <X className="h-3.5 w-3.5" />
              {isRejecting ? '处理中...' : '放弃'}
            </Button>
            <Button
              type="button"
              size="sm"
              disabled={isAccepting || isRejecting}
              onClick={() => void onAcceptRevision(activeRevision.revision_id)}
            >
              <Check className="h-3.5 w-3.5" />
              {isAccepting ? '应用中...' : '应用变更'}
            </Button>
          </div>
        </div>
      )}

      {/* 3. 空闲态或失败态：输入框 + 发起按钮 */}
      {(!activeRevision || activeRevision.status === 'failed') && (
        <div className="flex flex-col gap-2">
          {activeRevision?.status === 'failed' && (
            <div className="flex items-start gap-2 rounded-md border border-destructive/30 bg-destructive/10 px-2.5 py-2 text-xs text-destructive">
              <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span className="leading-5">
                {activeRevision.error_message || '局部修订失败，请调整指令后重试'}
              </span>
            </div>
          )}

          <Textarea
            value={instructionDraft}
            onChange={(event) => onInstructionChange(event.target.value)}
            onKeyDown={handleKeyDown}
            rows={2}
            disabled={isSubmitting}
            placeholder="输入局部修订指令，如：精简第 1 节、补充一条待办、修改负责人..."
            className="min-h-[64px] resize-none bg-background text-xs leading-5"
          />

          <div className="flex items-center justify-between gap-2">
            <span
              className={`text-[11px] ${isOverLimit ? 'text-destructive' : 'text-muted-foreground'}`}
            >
              {isOverLimit ? `${trimmed.length}/${MAX_INSTRUCTION_LENGTH}` : 'Ctrl+Enter 提交'}
            </span>
            <Button type="button" size="sm" disabled={!canSubmit} onClick={handleSubmit}>
              <Sparkles className="h-3.5 w-3.5" />
              {isSubmitting ? '提交中...' : '发起修订'}
            </Button>
          </div>
        </div>
      )}
    </div>
  )
}
