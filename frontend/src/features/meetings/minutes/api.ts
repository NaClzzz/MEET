import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { HTTPError, TimeoutError } from 'ky'
import { http } from '@/lib/http'
import type {
  MaterialItem,
  MeetingMinutesDetail,
  MinutesGenerateInput,
  MinutesUpdateInput,
} from '@/types/meeting'

/** 筛选可用于生成纪要的已就绪资料（已解析 Markdown 或已完成转写的音视频） */
export function getReadyMaterials(materials: MaterialItem[]): MaterialItem[] {
  return materials.filter((item) => {
    if (item.segment_count <= 0) return false
    if (item.material_type === 'markdown') return true
    return item.transcription_status === 'completed'
  })
}

/** 归档接口前端请求超时毫秒数（须严格大于后端 ARCHIVE_EMBEDDING_TIMEOUT_SECONDS=90s） */
const ARCHIVE_REQUEST_TIMEOUT_MS = 120_000

/** 从 ky HTTP 或超时错误中提取可读错误提示 */
export async function extractApiErrorMessage(error: unknown, fallback: string): Promise<string> {
  if (error instanceof TimeoutError) {
    return '请求超时，正在同步最新状态，请稍后确认'
  }
  if (error instanceof HTTPError) {
    try {
      const data = (await error.response.clone().json()) as { detail?: unknown }
      if (typeof data.detail === 'string' && data.detail.trim()) {
        return data.detail.trim()
      }
    } catch {
      return fallback
    }
  }
  return fallback
}

/** 查询指定会议的纪要详情（尚未生成时返回 null） */
export function fetchMeetingMinutes(meetingId: number): Promise<MeetingMinutesDetail | null> {
  return http.get(`meetings/${meetingId}/minutes`).json<MeetingMinutesDetail | null>()
}

/** 发起初次或覆盖重新生成会议纪要 */
export function generateMeetingMinutes(
  meetingId: number,
  payload: MinutesGenerateInput,
): Promise<MeetingMinutesDetail> {
  return http
    .post(`meetings/${meetingId}/minutes/generate`, { json: payload })
    .json<MeetingMinutesDetail>()
}

/** 保存草稿态编辑后的会议纪要 */
export function updateMeetingMinutes(
  meetingId: number,
  payload: MinutesUpdateInput,
): Promise<MeetingMinutesDetail> {
  return http.put(`meetings/${meetingId}/minutes`, { json: payload }).json<MeetingMinutesDetail>()
}

/** 同步一键归档会议纪要（120s 超时且禁用重试，严格大于后端 90s 向量化超时上限） */
export function archiveMeetingMinutes(meetingId: number): Promise<MeetingMinutesDetail> {
  return http
    .post(`meetings/${meetingId}/minutes/archive`, {
      timeout: ARCHIVE_REQUEST_TIMEOUT_MS,
      retry: 0,
    })
    .json<MeetingMinutesDetail>()
}

/** 解除已归档会议纪要并退回草稿态 */
export function unarchiveMeetingMinutes(meetingId: number): Promise<MeetingMinutesDetail> {
  return http.post(`meetings/${meetingId}/minutes/unarchive`).json<MeetingMinutesDetail>()
}

/** 删除会议纪要及其归档数据 */
export function deleteMeetingMinutes(meetingId: number): Promise<void> {
  return http.delete(`meetings/${meetingId}/minutes`).then(() => undefined)
}

/** 会议纪要 Query Hook（generating 状态下每 2 秒自动轮询） */
export function useMinutesQuery(meetingId: number | null) {
  return useQuery({
    queryKey: ['minutes', meetingId],
    queryFn: () => fetchMeetingMinutes(meetingId!),
    enabled: meetingId !== null,
    refetchInterval: (query) => {
      const current = query.state.data
      return current?.status === 'generating' ? 2000 : false
    },
  })
}

/** 生成/重新生成会议纪要 Mutation Hook */
export function useGenerateMinutesMutation(meetingId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (payload: MinutesGenerateInput) => generateMeetingMinutes(meetingId, payload),
    onSuccess: (created) => {
      queryClient.setQueryData(['minutes', meetingId], created)
      void queryClient.invalidateQueries({ queryKey: ['action-items'] })
      void queryClient.invalidateQueries({ queryKey: ['chat-meetings'] })
    },
  })
}

/** 保存纪要草稿 Mutation Hook */
export function useUpdateMinutesMutation(meetingId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (payload: MinutesUpdateInput) => updateMeetingMinutes(meetingId, payload),
    onSuccess: (updated) => {
      queryClient.setQueryData(['minutes', meetingId], updated)
    },
  })
}

/** 一键归档纪要 Mutation Hook（异常时同步刷新服务端状态，避免网络抖动后误重试 409） */
export function useArchiveMinutesMutation(meetingId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => archiveMeetingMinutes(meetingId),
    onSuccess: (archived) => {
      queryClient.setQueryData(['minutes', meetingId], archived)
      void queryClient.invalidateQueries({ queryKey: ['action-items'] })
      void queryClient.invalidateQueries({ queryKey: ['chat-meetings'] })
    },
    onError: () => {
      void queryClient.invalidateQueries({ queryKey: ['minutes', meetingId] })
      void queryClient.invalidateQueries({ queryKey: ['action-items'] })
      void queryClient.invalidateQueries({ queryKey: ['chat-meetings'] })
    },
  })
}

/** 解除归档纪要 Mutation Hook */
export function useUnarchiveMinutesMutation(meetingId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => unarchiveMeetingMinutes(meetingId),
    onSuccess: (draft) => {
      queryClient.setQueryData(['minutes', meetingId], draft)
      void queryClient.invalidateQueries({ queryKey: ['action-items'] })
      void queryClient.invalidateQueries({ queryKey: ['chat-meetings'] })
    },
  })
}

/** 删除纪要 Mutation Hook */
export function useDeleteMinutesMutation(meetingId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => deleteMeetingMinutes(meetingId),
    onSuccess: () => {
      queryClient.setQueryData(['minutes', meetingId], null)
      void queryClient.invalidateQueries({ queryKey: ['action-items'] })
      void queryClient.invalidateQueries({ queryKey: ['chat-meetings'] })
    },
  })
}
