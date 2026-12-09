import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { http } from '@/lib/http'
import type {
  MaterialAccessTokenResponse,
  MaterialItem,
  MaterialSegmentItem,
  MeetingCreateInput,
  MeetingDetail,
  MeetingItem,
  MeetingUpdateInput,
  SegmentPatchInput,
  TranscriptionTaskItem,
} from '@/types/meeting'

/** 查询当前用户的会议列表 */
export function fetchMeetings(q?: string): Promise<MeetingItem[]> {
  const keyword = q?.trim()
  return http
    .get('meetings', {
      searchParams: keyword ? { q: keyword } : undefined,
    })
    .json<MeetingItem[]>()
}

/** 查询单场会议详情 */
export function fetchMeetingDetail(meetingId: number): Promise<MeetingDetail> {
  return http.get(`meetings/${meetingId}`).json<MeetingDetail>()
}

/** 新建会议 */
export function createMeeting(payload: MeetingCreateInput): Promise<MeetingDetail> {
  return http.post('meetings', { json: payload }).json<MeetingDetail>()
}

/** 更新会议信息 */
export function updateMeeting(
  meetingId: number,
  payload: MeetingUpdateInput,
): Promise<MeetingDetail> {
  return http.patch(`meetings/${meetingId}`, { json: payload }).json<MeetingDetail>()
}

/** 删除会议 */
export function deleteMeeting(meetingId: number): Promise<void> {
  return http.delete(`meetings/${meetingId}`).then(() => undefined)
}

/** 查询指定会议下的资料列表 */
export function fetchMaterials(meetingId: number): Promise<MaterialItem[]> {
  return http.get(`meetings/${meetingId}/materials`).json<MaterialItem[]>()
}

/** 上传会议资料（音视频或 Markdown） */
export function uploadMaterial(meetingId: number, file: File): Promise<MaterialItem> {
  const formData = new FormData()
  formData.append('file', file)
  return http.post(`meetings/${meetingId}/materials`, { body: formData }).json<MaterialItem>()
}

/** 删除指定会议资料 */
export function deleteMaterial(meetingId: number, materialId: number): Promise<void> {
  return http.delete(`meetings/${meetingId}/materials/${materialId}`).then(() => undefined)
}

/** 申请短效资料访问票据 */
export function requestMaterialAccessToken(
  materialId: number,
): Promise<MaterialAccessTokenResponse> {
  return http.post(`materials/${materialId}/access-token`).json<MaterialAccessTokenResponse>()
}

/** 查询指定会议下的音视频转写任务列表 */
export function fetchTranscriptions(meetingId: number): Promise<TranscriptionTaskItem[]> {
  return http.get(`meetings/${meetingId}/transcriptions`).json<TranscriptionTaskItem[]>()
}

/** 为音视频资料发起转写任务 */
export function startTranscription(
  meetingId: number,
  materialId: number,
): Promise<TranscriptionTaskItem> {
  return http
    .post(`meetings/${meetingId}/materials/${materialId}/transcribe`)
    .json<TranscriptionTaskItem>()
}

/** 重试失败状态的转写任务 */
export function retryTranscription(
  meetingId: number,
  taskId: number,
): Promise<TranscriptionTaskItem> {
  return http
    .post(`meetings/${meetingId}/transcriptions/${taskId}/retry`)
    .json<TranscriptionTaskItem>()
}

/** 查询指定资料的原子片段列表 */
export function fetchMaterialSegments(
  meetingId: number,
  materialId: number,
): Promise<MaterialSegmentItem[]> {
  return http
    .get(`meetings/${meetingId}/materials/${materialId}/segments`)
    .json<MaterialSegmentItem[]>()
}

/** 批量保存逐字稿人工校对内容 */
export function updateMaterialSegments(
  meetingId: number,
  materialId: number,
  segments: SegmentPatchInput[],
): Promise<MaterialSegmentItem[]> {
  return http
    .patch(`meetings/${meetingId}/materials/${materialId}/segments`, {
      json: { segments },
    })
    .json<MaterialSegmentItem[]>()
}

/** 会议列表 Query Hook */
export function useMeetingsQuery(q: string) {
  return useQuery({
    queryKey: ['meetings', q.trim()],
    queryFn: () => fetchMeetings(q),
  })
}

/** 会议详情 Query Hook */
export function useMeetingDetailQuery(meetingId: number | null) {
  return useQuery({
    queryKey: ['meeting', meetingId],
    queryFn: () => fetchMeetingDetail(meetingId!),
    enabled: meetingId !== null,
  })
}

/** 新建会议 Mutation Hook */
export function useCreateMeetingMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: createMeeting,
    onSuccess: (created) => {
      queryClient.setQueryData(['meeting', created.id], created)
      void queryClient.invalidateQueries({ queryKey: ['meetings'] })
    },
  })
}

/** 更新会议 Mutation Hook */
export function useUpdateMeetingMutation(meetingId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (payload: MeetingUpdateInput) => updateMeeting(meetingId, payload),
    onSuccess: (updated) => {
      queryClient.setQueryData(['meeting', updated.id], updated)
      void queryClient.invalidateQueries({ queryKey: ['meetings'] })
      void queryClient.invalidateQueries({ queryKey: ['action-items'] })
      void queryClient.invalidateQueries({ queryKey: ['chat-meetings'] })
    },
  })
}

/** 删除会议 Mutation Hook */
export function useDeleteMeetingMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: deleteMeeting,
    onSuccess: (_data, meetingId) => {
      queryClient.removeQueries({ queryKey: ['meeting', meetingId] })
      queryClient.removeQueries({ queryKey: ['materials', meetingId] })
      queryClient.removeQueries({ queryKey: ['transcriptions', meetingId] })
      queryClient.removeQueries({ queryKey: ['minutes', meetingId] })
      void queryClient.invalidateQueries({ queryKey: ['meetings'] })
      void queryClient.invalidateQueries({ queryKey: ['action-items'] })
      void queryClient.invalidateQueries({ queryKey: ['chat-meetings'] })
    },
  })
}

/** 会议资料列表 Query Hook */
export function useMaterialsQuery(meetingId: number | null) {
  return useQuery({
    queryKey: ['materials', meetingId],
    queryFn: () => fetchMaterials(meetingId!),
    enabled: meetingId !== null,
  })
}

/** 上传会议资料 Mutation Hook */
export function useUploadMaterialMutation(meetingId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (file: File) => uploadMaterial(meetingId, file),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['materials', meetingId] })
      void queryClient.invalidateQueries({ queryKey: ['meeting', meetingId] })
      void queryClient.invalidateQueries({ queryKey: ['meetings'] })
    },
  })
}

/** 删除会议资料 Mutation Hook */
export function useDeleteMaterialMutation(meetingId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (materialId: number) => deleteMaterial(meetingId, materialId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['materials', meetingId] })
      void queryClient.invalidateQueries({ queryKey: ['transcriptions', meetingId] })
      void queryClient.invalidateQueries({ queryKey: ['meeting', meetingId] })
      void queryClient.invalidateQueries({ queryKey: ['meetings'] })
    },
  })
}

/** 转写任务列表 Query Hook（存在排队或转写中任务时每 2 秒自动轮询） */
export function useTranscriptionsQuery(meetingId: number | null) {
  return useQuery({
    queryKey: ['transcriptions', meetingId],
    queryFn: () => fetchTranscriptions(meetingId!),
    enabled: meetingId !== null,
    refetchInterval: (query) => {
      const list = query.state.data
      if (!list) return false
      return list.some((t) => t.status === 'queued' || t.status === 'running') ? 2000 : false
    },
  })
}

/** 发起转写 Mutation Hook */
export function useStartTranscriptionMutation(meetingId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (materialId: number) => startTranscription(meetingId, materialId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['transcriptions', meetingId] })
      void queryClient.invalidateQueries({ queryKey: ['materials', meetingId] })
    },
  })
}

/** 重试转写 Mutation Hook */
export function useRetryTranscriptionMutation(meetingId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (taskId: number) => retryTranscription(meetingId, taskId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['transcriptions', meetingId] })
      void queryClient.invalidateQueries({ queryKey: ['materials', meetingId] })
    },
  })
}

/** 资料片段列表 Query Hook */
export function useMaterialSegmentsQuery(meetingId: number | null, materialId: number | null) {
  return useQuery({
    queryKey: ['material-segments', meetingId, materialId],
    queryFn: () => fetchMaterialSegments(meetingId!, materialId!),
    enabled: meetingId !== null && materialId !== null,
  })
}

/** 批量保存逐字稿人工校对 Mutation Hook */
export function useUpdateMaterialSegmentsMutation(meetingId: number, materialId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (segments: SegmentPatchInput[]) =>
      updateMaterialSegments(meetingId, materialId, segments),
    onSuccess: (updated) => {
      queryClient.setQueryData(['material-segments', meetingId, materialId], updated)
      void queryClient.invalidateQueries({ queryKey: ['transcriptions', meetingId] })
      void queryClient.invalidateQueries({ queryKey: ['materials', meetingId] })
    },
  })
}
