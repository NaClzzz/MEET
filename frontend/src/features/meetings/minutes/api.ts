import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError, isApiConflictError, isTerminalClientError } from '@/lib/apiError'
import { http } from '@/lib/http'
import { getCurrentSessionEpoch, isCurrentSessionEpoch } from '@/lib/session'
import type {
  MaterialItem,
  MeetingMinutesDetail,
  MinutesGenerateInput,
  MinutesRevisionCreateInput,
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

/** 发起单轮自然语言局部修订（202 异步受理） */
export function createMinutesRevision(
  meetingId: number,
  payload: MinutesRevisionCreateInput,
): Promise<MeetingMinutesDetail> {
  return http
    .post(`meetings/${meetingId}/minutes/revisions`, { json: payload })
    .json<MeetingMinutesDetail>()
}

/** 整批确认应用待确认的局部修订提案 */
export function acceptMinutesRevision(
  meetingId: number,
  revisionId: string,
): Promise<MeetingMinutesDetail> {
  return http
    .post(`meetings/${meetingId}/minutes/revisions/${revisionId}/accept`)
    .json<MeetingMinutesDetail>()
}

/** 放弃待确认的局部修订提案并保留原草稿 */
export function rejectMinutesRevision(
  meetingId: number,
  revisionId: string,
): Promise<MeetingMinutesDetail> {
  return http
    .post(`meetings/${meetingId}/minutes/revisions/${revisionId}/reject`)
    .json<MeetingMinutesDetail>()
}

/** 会议纪要 Query Hook（生成中或局部修订运行中每 2 秒自动轮询，遇终止性 4xx 停止轮询） */
export function useMinutesQuery(meetingId: number | null) {
  return useQuery({
    queryKey: ['minutes', meetingId],
    queryFn: () => fetchMeetingMinutes(meetingId!),
    enabled: meetingId !== null,
    refetchInterval: (query) => {
      if (query.state.status === 'error' && isTerminalClientError(query.state.error)) {
        return false
      }
      const current = query.state.data
      const isGenerating = current?.status === 'generating'
      const isRevising = current?.active_revision?.status === 'running'
      return isGenerating || isRevising ? 2000 : false
    },
  })
}

/** 生成/重新生成会议纪要 Mutation Hook */
export function useGenerateMinutesMutation(meetingId: number) {
  const queryClient = useQueryClient()
  const syncCrossResources = () => {
    void queryClient.invalidateQueries({ queryKey: ['minutes', meetingId] })
    void queryClient.invalidateQueries({ queryKey: ['action-items'] })
    void queryClient.invalidateQueries({ queryKey: ['chat-meetings'] })
  }

  return useMutation({
    mutationFn: (payload: MinutesGenerateInput) => generateMeetingMinutes(meetingId, payload),
    onMutate: async () => {
      await queryClient.cancelQueries({ queryKey: ['minutes', meetingId] })
      return { epoch: getCurrentSessionEpoch() }
    },
    onSuccess: (created, _payload, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      queryClient.setQueryData(['minutes', meetingId], created)
      void queryClient.invalidateQueries({ queryKey: ['action-items'] })
      void queryClient.invalidateQueries({ queryKey: ['chat-meetings'] })
    },
    onError: (error, _payload, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      if (isApiConflictError(error) || (error instanceof ApiError && error.status === 404)) {
        syncCrossResources()
      }
    },
  })
}

/** 保存纪要草稿 Mutation Hook（409 冲突时刷新权威纪要，前端编辑器保留未保存草稿） */
export function useUpdateMinutesMutation(meetingId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (payload: MinutesUpdateInput) => updateMeetingMinutes(meetingId, payload),
    onMutate: async () => {
      await queryClient.cancelQueries({ queryKey: ['minutes', meetingId] })
      return { epoch: getCurrentSessionEpoch() }
    },
    onSuccess: (updated, _payload, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      queryClient.setQueryData(['minutes', meetingId], updated)
    },
    onError: (error, _payload, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      if (isApiConflictError(error) || (error instanceof ApiError && error.status === 404)) {
        void queryClient.invalidateQueries({ queryKey: ['minutes', meetingId] })
      }
    },
  })
}

/** 一键归档纪要 Mutation Hook（异常与 409 时同步刷新跨资源状态） */
export function useArchiveMinutesMutation(meetingId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => archiveMeetingMinutes(meetingId),
    onMutate: async () => {
      await queryClient.cancelQueries({ queryKey: ['minutes', meetingId] })
      return { epoch: getCurrentSessionEpoch() }
    },
    onSuccess: (archived, _variables, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      queryClient.setQueryData(['minutes', meetingId], archived)
      void queryClient.invalidateQueries({ queryKey: ['action-items'] })
      void queryClient.invalidateQueries({ queryKey: ['chat-meetings'] })
    },
    onError: (_error, _variables, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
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
    onMutate: async () => {
      await queryClient.cancelQueries({ queryKey: ['minutes', meetingId] })
      return { epoch: getCurrentSessionEpoch() }
    },
    onSuccess: (draft, _variables, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      queryClient.setQueryData(['minutes', meetingId], draft)
      void queryClient.invalidateQueries({ queryKey: ['action-items'] })
      void queryClient.invalidateQueries({ queryKey: ['chat-meetings'] })
    },
    onError: (error, _variables, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      if (isApiConflictError(error) || (error instanceof ApiError && error.status === 404)) {
        void queryClient.invalidateQueries({ queryKey: ['minutes', meetingId] })
        void queryClient.invalidateQueries({ queryKey: ['action-items'] })
        void queryClient.invalidateQueries({ queryKey: ['chat-meetings'] })
      }
    },
  })
}

/** 删除纪要 Mutation Hook */
export function useDeleteMinutesMutation(meetingId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => deleteMeetingMinutes(meetingId),
    onMutate: async () => {
      await queryClient.cancelQueries({ queryKey: ['minutes', meetingId] })
      return { epoch: getCurrentSessionEpoch() }
    },
    onSuccess: (_data, _variables, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      queryClient.setQueryData(['minutes', meetingId], null)
      void queryClient.invalidateQueries({ queryKey: ['action-items'] })
      void queryClient.invalidateQueries({ queryKey: ['chat-meetings'] })
    },
    onError: (error, _variables, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      if (isApiConflictError(error) || (error instanceof ApiError && error.status === 404)) {
        void queryClient.invalidateQueries({ queryKey: ['minutes', meetingId] })
        void queryClient.invalidateQueries({ queryKey: ['action-items'] })
        void queryClient.invalidateQueries({ queryKey: ['chat-meetings'] })
      }
    },
  })
}

/** 发起自然语言局部修订 Mutation Hook */
export function useCreateMinutesRevisionMutation(meetingId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (payload: MinutesRevisionCreateInput) => createMinutesRevision(meetingId, payload),
    onMutate: async () => {
      await queryClient.cancelQueries({ queryKey: ['minutes', meetingId] })
      return { epoch: getCurrentSessionEpoch() }
    },
    onSuccess: (updated, _payload, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      queryClient.setQueryData(['minutes', meetingId], updated)
    },
    onError: (error, _payload, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      if (isApiConflictError(error) || (error instanceof ApiError && error.status === 404)) {
        void queryClient.invalidateQueries({ queryKey: ['minutes', meetingId] })
      }
    },
  })
}

/** 应用待确认局部修订提案 Mutation Hook */
export function useAcceptMinutesRevisionMutation(meetingId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (revisionId: string) => acceptMinutesRevision(meetingId, revisionId),
    onMutate: async () => {
      await queryClient.cancelQueries({ queryKey: ['minutes', meetingId] })
      return { epoch: getCurrentSessionEpoch() }
    },
    onSuccess: (updated, _revisionId, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      queryClient.setQueryData(['minutes', meetingId], updated)
    },
    onError: (error, _revisionId, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      if (isApiConflictError(error) || (error instanceof ApiError && error.status === 404)) {
        void queryClient.invalidateQueries({ queryKey: ['minutes', meetingId] })
      }
    },
  })
}

/** 放弃待确认局部修订提案 Mutation Hook */
export function useRejectMinutesRevisionMutation(meetingId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (revisionId: string) => rejectMinutesRevision(meetingId, revisionId),
    onMutate: async () => {
      await queryClient.cancelQueries({ queryKey: ['minutes', meetingId] })
      return { epoch: getCurrentSessionEpoch() }
    },
    onSuccess: (updated, _revisionId, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      queryClient.setQueryData(['minutes', meetingId], updated)
    },
    onError: (error, _revisionId, context) => {
      if (context && !isCurrentSessionEpoch(context.epoch)) return
      if (isApiConflictError(error) || (error instanceof ApiError && error.status === 404)) {
        void queryClient.invalidateQueries({ queryKey: ['minutes', meetingId] })
      }
    },
  })
}
