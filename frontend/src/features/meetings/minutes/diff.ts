import type {
  MinutesActionItem,
  MinutesCitation,
  MinutesKeyDecisionItem,
  MinutesOverview,
  MinutesRevisionPreview,
  MinutesSectionItem,
} from '@/types/meeting'

/** 单条目 Diff 状态枚举 */
export type DiffEntryKind = 'unchanged' | 'added' | 'updated' | 'deleted'

/** 总览摘要 Diff 结果 */
export interface SummaryDiff {
  changed: boolean
  before: string
  after: string
}

/** 关键结论单条 Diff 结构 */
export interface KeyDecisionDiffEntry {
  id: string
  kind: DiffEntryKind
  before: MinutesKeyDecisionItem | null
  after: MinutesKeyDecisionItem | null
  textChanged: boolean
  citationsChanged: boolean
}

/** 分块纪要单条 Diff 结构 */
export interface SectionDiffEntry {
  id: string
  kind: DiffEntryKind
  before: MinutesSectionItem | null
  after: MinutesSectionItem | null
  titleChanged: boolean
  overviewChanged: boolean
  detailChanged: boolean
  citationsChanged: boolean
}

/** 待办事项单条 Diff 结构 */
export interface ActionItemDiffEntry {
  id: string
  kind: DiffEntryKind
  before: MinutesActionItem | null
  after: MinutesActionItem | null
  titleChanged: boolean
  assigneeChanged: boolean
  dueDateChanged: boolean
  citationsChanged: boolean
}

/** 局部修订变更统计汇总 */
export interface MinutesDiffStats {
  summaryChanged: boolean
  added: number
  updated: number
  deleted: number
  total: number
}

/** 纪要完整原地 Diff 对比结果 */
export interface MinutesDiffResult {
  summary: SummaryDiff
  keyDecisions: KeyDecisionDiffEntry[]
  sections: SectionDiffEntry[]
  actionItems: ActionItemDiffEntry[]
  stats: MinutesDiffStats
}

/** 比较两组引用片段列表的 segment_id 序列是否一致 */
function areCitationsEqual(a: MinutesCitation[], b: MinutesCitation[]): boolean {
  if (a.length !== b.length) return false
  return a.every((item, idx) => item.segment_id === b[idx]?.segment_id)
}

/** 规整可选文本以便精确判等 */
function normalizeText(value: string | null | undefined): string {
  return (value ?? '').trim()
}

/** 按稳定 ID 计算当前草稿（base）与局部修订预览（preview）的原地 Diff 结构 */
export function computeMinutesDiff(
  base: {
    overview: MinutesOverview
    sections: MinutesSectionItem[]
    action_items: MinutesActionItem[]
  },
  preview: MinutesRevisionPreview,
): MinutesDiffResult {
  const beforeSummary = base.overview.summary.trim()
  const afterSummary = preview.overview.summary.trim()
  const summary: SummaryDiff = {
    changed: beforeSummary !== afterSummary,
    before: base.overview.summary,
    after: preview.overview.summary,
  }

  let added = 0
  let updated = summary.changed ? 1 : 0
  let deleted = 0

  // 1. 关键结论按 ID 对齐
  const previewDecisionsById = new Map(
    preview.overview.key_decisions.map((item) => [item.id, item]),
  )
  const baseDecisionIds = new Set(base.overview.key_decisions.map((item) => item.id))
  const keyDecisions: KeyDecisionDiffEntry[] = []

  for (const before of base.overview.key_decisions) {
    const after = previewDecisionsById.get(before.id) ?? null
    if (!after) {
      deleted += 1
      keyDecisions.push({
        id: before.id,
        kind: 'deleted',
        before,
        after: null,
        textChanged: true,
        citationsChanged: false,
      })
      continue
    }
    const textChanged = normalizeText(before.text) !== normalizeText(after.text)
    const citationsChanged = !areCitationsEqual(before.citations, after.citations)
    const kind: DiffEntryKind = textChanged || citationsChanged ? 'updated' : 'unchanged'
    if (kind === 'updated') updated += 1
    keyDecisions.push({
      id: before.id,
      kind,
      before,
      after,
      textChanged,
      citationsChanged,
    })
  }
  for (const after of preview.overview.key_decisions) {
    if (baseDecisionIds.has(after.id)) continue
    added += 1
    keyDecisions.push({
      id: after.id,
      kind: 'added',
      before: null,
      after,
      textChanged: true,
      citationsChanged: after.citations.length > 0,
    })
  }

  // 2. 分块纪要按 ID 对齐
  const previewSectionsById = new Map(preview.sections.map((sec) => [sec.id, sec]))
  const baseSectionIds = new Set(base.sections.map((sec) => sec.id))
  const sections: SectionDiffEntry[] = []

  for (const before of base.sections) {
    const after = previewSectionsById.get(before.id) ?? null
    if (!after) {
      deleted += 1
      sections.push({
        id: before.id,
        kind: 'deleted',
        before,
        after: null,
        titleChanged: true,
        overviewChanged: true,
        detailChanged: true,
        citationsChanged: false,
      })
      continue
    }
    const titleChanged = normalizeText(before.title) !== normalizeText(after.title)
    const overviewChanged = normalizeText(before.overview) !== normalizeText(after.overview)
    const detailChanged = normalizeText(before.detail) !== normalizeText(after.detail)
    const citationsChanged = !areCitationsEqual(before.citations, after.citations)
    const kind: DiffEntryKind =
      titleChanged || overviewChanged || detailChanged || citationsChanged ? 'updated' : 'unchanged'
    if (kind === 'updated') updated += 1
    sections.push({
      id: before.id,
      kind,
      before,
      after,
      titleChanged,
      overviewChanged,
      detailChanged,
      citationsChanged,
    })
  }
  for (const after of preview.sections) {
    if (baseSectionIds.has(after.id)) continue
    added += 1
    sections.push({
      id: after.id,
      kind: 'added',
      before: null,
      after,
      titleChanged: true,
      overviewChanged: Boolean(after.overview.trim()),
      detailChanged: true,
      citationsChanged: after.citations.length > 0,
    })
  }

  // 3. 待办事项按 ID 对齐
  const previewActionsById = new Map(preview.action_items.map((item) => [item.id, item]))
  const baseActionIds = new Set(base.action_items.map((item) => item.id))
  const actionItems: ActionItemDiffEntry[] = []

  for (const before of base.action_items) {
    const after = previewActionsById.get(before.id) ?? null
    if (!after) {
      deleted += 1
      actionItems.push({
        id: before.id,
        kind: 'deleted',
        before,
        after: null,
        titleChanged: true,
        assigneeChanged: false,
        dueDateChanged: false,
        citationsChanged: false,
      })
      continue
    }
    const titleChanged = normalizeText(before.title) !== normalizeText(after.title)
    const assigneeChanged = normalizeText(before.assignee) !== normalizeText(after.assignee)
    const dueDateChanged = normalizeText(before.due_date) !== normalizeText(after.due_date)
    const citationsChanged = !areCitationsEqual(before.citations, after.citations)
    const kind: DiffEntryKind =
      titleChanged || assigneeChanged || dueDateChanged || citationsChanged
        ? 'updated'
        : 'unchanged'
    if (kind === 'updated') updated += 1
    actionItems.push({
      id: before.id,
      kind,
      before,
      after,
      titleChanged,
      assigneeChanged,
      dueDateChanged,
      citationsChanged,
    })
  }
  for (const after of preview.action_items) {
    if (baseActionIds.has(after.id)) continue
    added += 1
    actionItems.push({
      id: after.id,
      kind: 'added',
      before: null,
      after,
      titleChanged: true,
      assigneeChanged: Boolean(after.assignee),
      dueDateChanged: Boolean(after.due_date),
      citationsChanged: after.citations.length > 0,
    })
  }

  return {
    summary,
    keyDecisions,
    sections,
    actionItems,
    stats: {
      summaryChanged: summary.changed,
      added,
      updated,
      deleted,
      total: added + updated + deleted,
    },
  }
}
