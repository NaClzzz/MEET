import { Download, Eye, Play, Trash2, Upload } from 'lucide-react'
import { useRef, useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { MaterialPreviewDialog } from '@/features/meetings/MaterialPreviewDialog'
import {
  requestMaterialAccessToken,
  useDeleteMaterialMutation,
  useMaterialsQuery,
  useStartTranscriptionMutation,
  useUploadMaterialMutation,
} from '@/features/meetings/api'
import { formatDateTime, formatFileSize } from '@/features/meetings/utils'
import type { MaterialItem, MaterialTranscriptionStatus, MaterialType } from '@/types/meeting'

/** 允许上传的资料扩展名 */
const ACCEPTED_MATERIAL_EXTENSIONS = '.mp3,.wav,.m4a,.ogg,.flac,.mp4,.mov,.mkv,.webm,.md,.markdown'

/** 资料类型标签映射 */
const MATERIAL_TYPE_LABEL: Record<MaterialType, string> = {
  audio: '音频',
  video: '视频',
  markdown: 'Markdown',
}

/** 音视频转写状态标签映射 */
const TRANSCRIPTION_STATUS_LABEL: Record<MaterialTranscriptionStatus, string> = {
  none: '未转写',
  queued: '排队中',
  running: '转写中',
  completed: '已转写',
  failed: '失败',
}

/** 资料管理 Tab 属性 */
interface MaterialsTabProps {
  meetingId: number
  onOpenTranscriptions: () => void
}

/** 会议资料上传、列表、预览、下载、转写跳转与删除 Tab */
export function MaterialsTab({ meetingId, onOpenTranscriptions }: MaterialsTabProps) {
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const materialsQuery = useMaterialsQuery(meetingId)
  const uploadMutation = useUploadMaterialMutation(meetingId)
  const deleteMutation = useDeleteMaterialMutation(meetingId)
  const startTranscriptionMutation = useStartTranscriptionMutation(meetingId)

  const [uploadError, setUploadError] = useState<string | null>(null)
  const [previewTarget, setPreviewTarget] = useState<MaterialItem | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<MaterialItem | null>(null)

  /** 触发文件选择并上传资料 */
  const handleFileChange = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return

    setUploadError(null)
    try {
      await uploadMutation.mutateAsync(file)
    } catch {
      setUploadError('上传失败，请确认文件格式（音视频/Markdown）与大小符合限制')
    }
  }

  /** 通过短效访问票据触发附件下载 */
  const handleDownload = async (material: MaterialItem) => {
    const res = await requestMaterialAccessToken(material.id)
    const link = document.createElement('a')
    link.href = `${res.content_url}&download=true`
    link.download = material.original_filename
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
  }

  /** 确认删除资料 */
  const handleConfirmDelete = async () => {
    if (!deleteTarget) return
    await deleteMutation.mutateAsync(deleteTarget.id)
    setDeleteTarget(null)
  }

  /** 为音视频资料发起转写并跳转到转写任务 Tab */
  const handleStartTranscription = async (materialId: number) => {
    setUploadError(null)
    try {
      await startTranscriptionMutation.mutateAsync(materialId)
      onOpenTranscriptions()
    } catch {
      setUploadError('发起转写失败，请稍后重试')
    }
  }

  const materials = materialsQuery.data ?? []

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <input
            ref={fileInputRef}
            type="file"
            accept={ACCEPTED_MATERIAL_EXTENSIONS}
            className="hidden"
            onChange={handleFileChange}
          />
          <Button
            type="button"
            size="sm"
            disabled={uploadMutation.isPending}
            onClick={() => fileInputRef.current?.click()}
          >
            <Upload className="h-3.5 w-3.5" />
            {uploadMutation.isPending ? '上传中...' : '上传资料'}
          </Button>
          {uploadError && <span className="text-xs text-destructive">{uploadError}</span>}
        </div>
      </div>

      {materialsQuery.isLoading ? (
        <div className="py-12 text-center text-sm text-muted-foreground">正在加载资料...</div>
      ) : materials.length === 0 ? (
        <div className="rounded-lg border border-dashed py-12 text-center text-sm text-muted-foreground">
          暂无资料
        </div>
      ) : (
        <div className="overflow-x-auto rounded-lg border">
          <table className="w-full text-left text-sm">
            <thead className="border-b bg-muted/40 text-xs text-muted-foreground">
              <tr>
                <th className="px-3.5 py-2.5 font-medium">文件名</th>
                <th className="px-3.5 py-2.5 font-medium">类型</th>
                <th className="px-3.5 py-2.5 font-medium">状态</th>
                <th className="px-3.5 py-2.5 font-medium">大小</th>
                <th className="px-3.5 py-2.5 font-medium">上传人</th>
                <th className="px-3.5 py-2.5 font-medium">上传时间</th>
                <th className="px-3.5 py-2.5 text-right font-medium">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {materials.map((item) => {
                const isMedia = item.material_type === 'audio' || item.material_type === 'video'
                return (
                  <tr key={item.id} className="hover:bg-muted/30">
                    <td className="max-w-[240px] truncate px-3.5 py-2.5 font-medium">
                      {item.original_filename}
                    </td>
                    <td className="px-3.5 py-2.5">
                      <Badge variant="secondary">{MATERIAL_TYPE_LABEL[item.material_type]}</Badge>
                    </td>
                    <td className="px-3.5 py-2.5">
                      {isMedia ? (
                        <Badge
                          variant={
                            item.transcription_status === 'completed'
                              ? 'default'
                              : item.transcription_status === 'failed'
                                ? 'destructive'
                                : 'outline'
                          }
                        >
                          {TRANSCRIPTION_STATUS_LABEL[item.transcription_status]}
                        </Badge>
                      ) : (
                        <Badge variant={item.segment_count > 0 ? 'default' : 'outline'}>
                          {item.segment_count > 0 ? '已解析' : '未解析'}
                        </Badge>
                      )}
                    </td>
                    <td className="px-3.5 py-2.5 text-muted-foreground">
                      {formatFileSize(item.file_size)}
                    </td>
                    <td className="px-3.5 py-2.5 text-muted-foreground">{item.uploader_name}</td>
                    <td className="px-3.5 py-2.5 text-muted-foreground">
                      {formatDateTime(item.created_at)}
                    </td>
                    <td className="px-3.5 py-2.5 text-right">
                      <div className="inline-flex items-center gap-1">
                        {isMedia &&
                          (item.transcription_status === 'none' ? (
                            <Button
                              type="button"
                              variant="outline"
                              size="sm"
                              disabled={startTranscriptionMutation.isPending}
                              onClick={() => void handleStartTranscription(item.id)}
                            >
                              <Play className="h-3.5 w-3.5" />
                              发起转写
                            </Button>
                          ) : (
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              onClick={onOpenTranscriptions}
                            >
                              查看任务
                            </Button>
                          ))}
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          onClick={() => setPreviewTarget(item)}
                        >
                          <Eye className="h-3.5 w-3.5" />
                          查看
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          onClick={() => void handleDownload(item)}
                        >
                          <Download className="h-3.5 w-3.5" />
                          下载
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          className="text-destructive hover:text-destructive"
                          onClick={() => setDeleteTarget(item)}
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                          删除
                        </Button>
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}

      <MaterialPreviewDialog
        material={previewTarget}
        onOpenChange={(open) => {
          if (!open) setPreviewTarget(null)
        }}
      />

      <Dialog
        open={deleteTarget !== null}
        onOpenChange={(open) => {
          if (!open) setDeleteTarget(null)
        }}
      >
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle>删除资料</DialogTitle>
          </DialogHeader>
          <p className="text-sm text-muted-foreground">
            确认删除「{deleteTarget?.original_filename}」？删除后不可恢复。
          </p>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setDeleteTarget(null)}>
              取消
            </Button>
            <Button
              type="button"
              variant="destructive"
              disabled={deleteMutation.isPending}
              onClick={handleConfirmDelete}
            >
              {deleteMutation.isPending ? '删除中...' : '确认删除'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
