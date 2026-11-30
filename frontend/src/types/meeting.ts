/** 资料类型枚举 */
export type MaterialType = 'audio' | 'video' | 'markdown'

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
  created_at: string
}

/** 短效资料访问票据响应 */
export interface MaterialAccessTokenResponse {
  token: string
  expires_in: number
  content_url: string
}
