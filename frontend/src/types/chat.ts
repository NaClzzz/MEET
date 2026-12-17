/** 知识切片来源类型 */
export type ChatSourceType = 'minutes' | 'transcript' | 'markdown'

/** 对话消息角色 */
export type ChatRole = 'user' | 'assistant'

/** 可供 AI 助手筛选的已归档会议条目 */
export interface ChatMeetingScopeItem {
  id: number
  title: string
  start_time: string | null
  end_time: string | null
  host: string
  chunk_count: number
  archived_at: string | null
}

/** SSE sources 事件返回的轻量参考来源切片元数据 */
export interface ChatSourceItem {
  chunk_id: number
  meeting_id: number
  meeting_title: string
  source_type: ChatSourceType
  heading: string | null
  speaker: string | null
  start_ms: number | null
  end_ms: number | null
  snippet: string
  score: number
}

/** 提交给后端的单条多轮历史消息 */
export interface ChatHistoryMessage {
  role: ChatRole
  content: string
}

/** 流式 RAG 问答请求体 */
export interface ChatStreamRequest {
  query: string
  meeting_ids?: number[] | null
  history?: ChatHistoryMessage[]
}

/** 前端展示与本地持久化的单条对话消息 */
export interface ChatMessage {
  id: string
  role: ChatRole
  content: string
  sources?: ChatSourceItem[]
  status?: 'streaming' | 'done' | 'error'
  error?: string
}
