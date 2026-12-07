/** 跨会议待办事项状态 */
export type ActionItemStatus = 'pending' | 'completed'

/** 单条跨会议待办事项 */
export interface ActionItemEntry {
  id: number
  meeting_id: number
  minutes_id: number
  client_item_id: string | null
  title: string
  assignee: string | null
  due_date: string | null
  status: ActionItemStatus
  created_at: string
  updated_at: string
}

/** 按会议分组的待办总览项 */
export interface ActionItemMeetingGroup {
  meeting_id: number
  meeting_title: string
  meeting_start_time: string | null
  meeting_end_time: string | null
  meeting_host: string
  items: ActionItemEntry[]
}

/** 新增待办事项入参 */
export interface ActionItemCreateInput {
  meeting_id: number
  title: string
  assignee?: string | null
  due_date?: string | null
}

/** 更新待办完成状态入参 */
export interface ActionItemStatusUpdateInput {
  actionItemId: number
  status: ActionItemStatus
}

/** 删除待办事项入参 */
export interface ActionItemDeleteInput {
  actionItemId: number
  meetingId: number
}
