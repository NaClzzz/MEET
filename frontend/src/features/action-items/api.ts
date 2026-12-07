import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { http } from '@/lib/http'
import type {
  ActionItemCreateInput,
  ActionItemDeleteInput,
  ActionItemEntry,
  ActionItemMeetingGroup,
  ActionItemStatusUpdateInput,
} from '@/types/actionItem'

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

/** 新增待办事项 Mutation Hook */
export function useCreateActionItemMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: createActionItem,
    onSuccess: (created) => {
      void queryClient.invalidateQueries({ queryKey: ['action-items'] })
      void queryClient.invalidateQueries({ queryKey: ['minutes', created.meeting_id] })
    },
  })
}

/** 切换待办完成状态 Mutation Hook（乐观更新并在失败时回滚） */
export function useUpdateActionItemStatusMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: updateActionItemStatus,
    onMutate: async ({ actionItemId, status }) => {
      await queryClient.cancelQueries({ queryKey: ['action-items'] })
      const previous = queryClient.getQueryData<ActionItemMeetingGroup[]>(['action-items'])
      if (previous) {
        queryClient.setQueryData<ActionItemMeetingGroup[]>(
          ['action-items'],
          previous.map((group) => ({
            ...group,
            items: group.items.map((item) =>
              item.id === actionItemId ? { ...item, status } : item,
            ),
          })),
        )
      }
      return { previous }
    },
    onError: (_error, _variables, context) => {
      if (context?.previous) {
        queryClient.setQueryData(['action-items'], context.previous)
      }
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ['action-items'] })
    },
  })
}

/** 删除待办事项 Mutation Hook（乐观移除并在失败时回滚） */
export function useDeleteActionItemMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ actionItemId }: ActionItemDeleteInput) => deleteActionItem(actionItemId),
    onMutate: async ({ actionItemId }) => {
      await queryClient.cancelQueries({ queryKey: ['action-items'] })
      const previous = queryClient.getQueryData<ActionItemMeetingGroup[]>(['action-items'])
      if (previous) {
        queryClient.setQueryData<ActionItemMeetingGroup[]>(
          ['action-items'],
          previous
            .map((group) => ({
              ...group,
              items: group.items.filter((item) => item.id !== actionItemId),
            }))
            .filter((group) => group.items.length > 0),
        )
      }
      return { previous }
    },
    onError: (_error, _variables, context) => {
      if (context?.previous) {
        queryClient.setQueryData(['action-items'], context.previous)
      }
    },
    onSettled: (_data, _error, variables) => {
      void queryClient.invalidateQueries({ queryKey: ['action-items'] })
      void queryClient.invalidateQueries({ queryKey: ['minutes', variables.meetingId] })
    },
  })
}
