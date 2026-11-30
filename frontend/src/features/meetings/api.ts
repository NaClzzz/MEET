import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { http } from '@/lib/http'
import type {
  MaterialAccessTokenResponse,
  MaterialItem,
  MeetingCreateInput,
  MeetingDetail,
  MeetingItem,
  MeetingUpdateInput,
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
      void queryClient.invalidateQueries({ queryKey: ['meetings'] })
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
      void queryClient.invalidateQueries({ queryKey: ['meeting', meetingId] })
      void queryClient.invalidateQueries({ queryKey: ['meetings'] })
    },
  })
}
