import { type QueryClient, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError } from '@/lib/apiError'
import { http } from '@/lib/http'
import { getCurrentSessionEpoch, isCurrentSessionEpoch } from '@/lib/session'
import type {
  ActionItemCreateInput,
  ActionItemDeleteInput,
  ActionItemEntry,
  ActionItemMeetingGroup,
  ActionItemStatus,
  ActionItemStatusUpdateInput,
} from '@/types/actionItem'

/** 待办总览同域 Mutation Key 前缀 */
const ACTION_ITEMS_MUTATION_DOMAIN = ['action-items'] as const

/** 删除待办精准回滚上下文（含分组元数据与原排序位置，支持最后一条删除失败恢复空分组） */
interface DeleteRollbackContext {
  epoch: number
  deletedItem: ActionItemEntry | null
  groupMeta: Omit<ActionItemMeetingGroup, 'items'> | null
  groupIndex: number
  itemIndex: number
}

/** 切换待办状态精准回滚上下文 */
interface ToggleRollbackContext {
  epoch: number
  previousStatus: ActionItemStatus | null
}

/** 在当前同域无其余在途变更时触发一次权威待办列表刷新（宏任务延后至 TanStack Query 完成终态切换后检查） */
function scheduleActionItemsRefresh(queryClient: QueryClient, epoch: number): void {
  setTimeout(() => {
    if (!isCurrentSessionEpoch(epoch)) return
    if (queryClient.isMutating({ mutationKey: ACTION_ITEMS_MUTATION_DOMAIN }) === 0) {
      void queryClient.invalidateQueries({ queryKey: ['action-items'] })
    }
  }, 0)
}

/** 判断错误是否意味着服务端已确认目标失效（404/409 不盲目回滚） */
function isResourceGoneOrConflict(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 404 || error.status === 409)
}

/** 查询当前用户按会议分组的全部已归档待办事项 */
export function fetchActionItemGroups(): Promise<ActionItemMeetingGroup[]> {
  return http.get('action-items').json<ActionItemMeetingGroup[]>()
}

/** 在指定已归档会议下新增一条待办事项 */
export function createActionItem(payload: ActionItemCreateInput): Promise<ActionItemEntry> {
  return http.post('action-items', { json: payload }).json<ActionItemEntry>()
}

/** 更新单条待办事项的完成状态 */
export function updateActionItemStatus({
  actionItemId,
  status,
}: ActionItemStatusUpdateInput): Promise<ActionItemEntry> {
  return http.patch(`action-items/${actionItemId}`, { json: { status } }).json<ActionItemEntry>()
}

/** 删除单条待办事项 */
export function deleteActionItem(actionItemId: number): Promise<void> {
  return http.delete(`action-items/${actionItemId}`).then(() => undefined)
}

/** 跨会议待办总览 Query Hook */
export function useActionItemGroupsQuery() {
  return useQuery({
    queryKey: ['action-items'],
    queryFn: fetchActionItemGroups,
  })
}

/** 新增待办事项 Mutation Hook（409/404 同步刷新待办与对应纪要） */
export function useCreateActionItemMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationKey: [...ACTION_ITEMS_MUTATION_DOMAIN, 'create'],
    mutationFn: createActionItem,
    onMutate: () => ({ epoch: getCurrentSessionEpoch() }),
    onSuccess: (created, _variables, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      void queryClient.invalidateQueries({ queryKey: ['minutes', created.meeting_id] })
    },
    onError: (error, variables, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      if (isResourceGoneOrConflict(error)) {
        void queryClient.invalidateQueries({ queryKey: ['minutes', variables.meeting_id] })
      }
    },
    onSettled: (_data, _error, _variables, context) => {
      if (!context || !isCurrentSessionEpoch(context.epoch)) return
      scheduleActionItemsRefresh(queryClient, context.epoch)
    },
  })
}

/** 切换待办完成状态 Mutation Hook（按单条 ID 精准乐观更新与精准回滚，不覆写并发条目） */
export function useUpdateActionItemStatusMutation() {
  const queryClient = useQueryClient()
  return useMutation<ActionItemEntry, unknown, ActionItemStatusUpdateInput, ToggleRollbackContext>({
    mutationKey: [...ACTION_ITEMS_MUTATION_DOMAIN, 'toggle'],
    mutationFn: updateActionItemStatus,
    onMutate: async ({ actionItemId, status }) => {
      const epoch = getCurrentSessionEpoch()
      await queryClient.cancelQueries({ queryKey: ['action-items'] })
      const current = queryClient.getQueryData<ActionItemMeetingGroup[]>(['action-items'])
      let previousStatus: ActionItemStatus | null = null

      if (current) {
        for (const group of current) {
          const hit = group.items.find((item) => item.id === actionItemId)
          if (hit) {
            previousStatus = hit.status
            break
          }
        }
        queryClient.setQueryData<ActionItemMeetingGroup[]>(
          ['action-items'],
          current.map((group) => ({
            ...group,
            items: group.items.map((item) =>
              item.id === actionItemId ? { ...item, status } : item,
            ),
          })),
        )
      }
      return { epoch, previousStatus }
    },
    onError: (error, { actionItemId }, context) => {
      if (!context || !isCurrentSessionEpoch(context.epoch)) return
      if (context.previousStatus === null || isResourceGoneOrConflict(error)) return
      const rollbackStatus = context.previousStatus
      queryClient.setQueryData<ActionItemMeetingGroup[]>(['action-items'], (latest) =>
        latest?.map((group) => ({
          ...group,
          items: group.items.map((item) =>
            item.id === actionItemId ? { ...item, status: rollbackStatus } : item,
          ),
        })),
      )
    },
    onSettled: (_data, _error, _variables, context) => {
      if (!context || !isCurrentSessionEpoch(context.epoch)) return
      scheduleActionItemsRefresh(queryClient, context.epoch)
    },
  })
}

/** 删除待办事项 Mutation Hook（精准单条乐观移除与含空分组重建的精准回滚） */
export function useDeleteActionItemMutation() {
  const queryClient = useQueryClient()
  return useMutation<void, unknown, ActionItemDeleteInput, DeleteRollbackContext>({
    mutationKey: [...ACTION_ITEMS_MUTATION_DOMAIN, 'delete'],
    mutationFn: ({ actionItemId }: ActionItemDeleteInput) => deleteActionItem(actionItemId),
    onMutate: async ({ actionItemId }) => {
      const epoch = getCurrentSessionEpoch()
      await queryClient.cancelQueries({ queryKey: ['action-items'] })
      const current = queryClient.getQueryData<ActionItemMeetingGroup[]>(['action-items'])

      let deletedItem: ActionItemEntry | null = null
      let groupMeta: Omit<ActionItemMeetingGroup, 'items'> | null = null
      let groupIndex = -1
      let itemIndex = -1

      if (current) {
        for (let gi = 0; gi < current.length; gi += 1) {
          const group = current[gi]
          const ii = group.items.findIndex((item) => item.id === actionItemId)
          if (ii !== -1) {
            deletedItem = group.items[ii]
            groupMeta = {
              meeting_id: group.meeting_id,
              meeting_title: group.meeting_title,
              meeting_start_time: group.meeting_start_time,
              meeting_end_time: group.meeting_end_time,
              meeting_host: group.meeting_host,
            }
            groupIndex = gi
            itemIndex = ii
            break
          }
        }

        queryClient.setQueryData<ActionItemMeetingGroup[]>(
          ['action-items'],
          current
            .map((group) => ({
              ...group,
              items: group.items.filter((item) => item.id !== actionItemId),
            }))
            .filter((group) => group.items.length > 0),
        )
      }

      return { epoch, deletedItem, groupMeta, groupIndex, itemIndex }
    },
    onError: (error, _variables, context) => {
      if (!context || !isCurrentSessionEpoch(context.epoch)) return
      if (!context.deletedItem || !context.groupMeta || isResourceGoneOrConflict(error)) return

      const restoredItem = context.deletedItem
      const restoredMeta = context.groupMeta

      queryClient.setQueryData<ActionItemMeetingGroup[]>(['action-items'], (latest) => {
        const groups = latest ? [...latest] : []
        const existingGroupIdx = groups.findIndex((g) => g.meeting_id === restoredMeta.meeting_id)
        if (existingGroupIdx !== -1) {
          const targetGroup = groups[existingGroupIdx]
          if (targetGroup.items.some((item) => item.id === restoredItem.id)) {
            return groups
          }
          const nextItems = [...targetGroup.items]
          const insertAt = Math.min(Math.max(context.itemIndex, 0), nextItems.length)
          nextItems.splice(insertAt, 0, restoredItem)
          groups[existingGroupIdx] = { ...targetGroup, items: nextItems }
          return groups
        }
        const insertGroupAt = Math.min(Math.max(context.groupIndex, 0), groups.length)
        groups.splice(insertGroupAt, 0, {
          ...restoredMeta,
          items: [restoredItem],
        })
        return groups
      })
    },
    onSettled: (_data, _error, variables, context) => {
      if (!context || !isCurrentSessionEpoch(context.epoch)) return
      void queryClient.invalidateQueries({ queryKey: ['minutes', variables.meetingId] })
      scheduleActionItemsRefresh(queryClient, context.epoch)
    },
  })
}
