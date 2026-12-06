/** 资料类型枚举 */
export type MaterialType = 'audio' | 'video' | 'markdown'

/** 资料关联的转写状态枚举 */
export type MaterialTranscriptionStatus = 'none' | 'queued' | 'running' | 'completed' | 'failed'

/** 转写任务状态枚举 */
export type TranscriptionTaskStatus = 'queued' | 'running' | 'completed' | 'failed'

/** 原子片段来源类型枚举 */
export type SegmentSourceType = 'transcript' | 'markdown'

/** 会议列表条目数据结构 */
export interface MeetingItem {
  id: number
  created_by: number
  title: string
  start_time: string | null
  end_time: string | null
  host: string
  participants: string
  agenda: string
  material_count: number
  created_at: string
  updated_at: string
}

/** 单场会议详情数据结构 */
export type MeetingDetail = MeetingItem

/** 新建会议请求体 */
export interface MeetingCreateInput {
  title: string
  start_time?: string | null
  end_time?: string | null
  host?: string
  participants?: string
  agenda?: string
}

/** 更新会议请求体 */
export interface MeetingUpdateInput {
  title?: string
  start_time?: string | null
  end_time?: string | null
  host?: string
  participants?: string
  agenda?: string
}

/** 会议资料条目数据结构 */
export interface MaterialItem {
  id: number
  meeting_id: number
  original_filename: string
  material_type: MaterialType
  mime_type: string
  file_size: number
  uploaded_by: number
  uploader_name: string
  transcription_status: MaterialTranscriptionStatus
  transcription_task_id: number | null
  segment_count: number
  created_at: string
}

/** 短效资料访问票据响应 */
export interface MaterialAccessTokenResponse {
  token: string
  expires_in: number
  content_url: string
}

/** 音视频转写任务数据结构 */
export interface TranscriptionTaskItem {
  id: number
  meeting_id: number
  material_id: number
  original_filename: string
  material_type: 'audio' | 'video'
  status: TranscriptionTaskStatus
  progress: number
  retry_count: number
  duration_ms: number | null
  external_task_id: string | null
  error_message: string | null
  created_by: number
  creator_name: string
  segment_count: number
  started_at: string | null
  completed_at: string | null
  created_at: string
  updated_at: string
}

/** 统一资料原子片段数据结构 */
export interface MaterialSegmentItem {
  id: number
  meeting_id: number
  material_id: number
  seq: number
  source_type: SegmentSourceType
  speaker: string | null
  start_ms: number | null
  end_ms: number | null
  heading: string | null
  text: string
  created_at: string
  updated_at: string
}

/** 逐字稿人工校对单条更新请求项 */
export interface SegmentPatchInput {
  id: number
  speaker: string | null
  text: string
}

/** 会议纪要状态枚举 */
export type MinutesStatus = 'generating' | 'draft' | 'archived' | 'failed'

/** 纪要总览数据结构 */
export interface MinutesOverview {
  summary: string
  key_decisions: string[]
}

/** 分块纪要单条数据结构 */
export interface MinutesSectionItem {
  id: string
  title: string
  overview: string
  detail: string
}

/** 纪要待办事项单条数据结构 */
export interface MinutesActionItem {
  id: string
  title: string
  assignee: string | null
  due_date: string | null
}

/** 会议纪要详情响应数据结构 */
export interface MeetingMinutesDetail {
  id: number
  meeting_id: number
  status: MinutesStatus
  source_material_ids: number[]
  overview: MinutesOverview
  sections: MinutesSectionItem[]
  action_items: MinutesActionItem[]
  error_message: string | null
  archived_at: string | null
  created_at: string
  updated_at: string
}

/** 发起初次或重新生成纪要请求体 */
export interface MinutesGenerateInput {
  material_ids?: number[] | null
}

/** 草稿编辑保存纪要请求体 */
export interface MinutesUpdateInput {
  overview: MinutesOverview
  sections: Array<{
    id?: string
    title: string
    overview: string
    detail: string
  }>
  action_items: Array<{
    id?: string
    title: string
    assignee: string | null
    due_date: string | null
  }>
}
