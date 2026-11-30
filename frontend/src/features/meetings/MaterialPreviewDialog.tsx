import { useQuery } from '@tanstack/react-query'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { requestMaterialAccessToken } from '@/features/meetings/api'
import type { MaterialItem } from '@/types/meeting'

/** 资料在线查看弹窗属性 */
interface MaterialPreviewDialogProps {
  material: MaterialItem | null
  onOpenChange: (open: boolean) => void
}

/** 资料在线预览弹窗（支持音视频 Range 播放与 Markdown 渲染） */
export function MaterialPreviewDialog({ material, onOpenChange }: MaterialPreviewDialogProps) {
  const previewQuery = useQuery({
    queryKey: ['material-preview', material?.id],
    enabled: material !== null,
    staleTime: 0,
    gcTime: 0,
    queryFn: async () => {
      const target = material!
      const tokenRes = await requestMaterialAccessToken(target.id)
      if (target.material_type === 'markdown') {
        const textRes = await fetch(tokenRes.content_url)
        if (!textRes.ok) {
          throw new Error('读取文档内容失败')
        }
        return { contentUrl: tokenRes.content_url, markdownText: await textRes.text() }
      }
      return { contentUrl: tokenRes.content_url, markdownText: '' }
    },
  })

  return (
    <Dialog open={material !== null} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 pr-8">
            <span className="truncate">{material?.original_filename}</span>
            {material && (
              <Badge variant="secondary">
                {material.material_type === 'audio'
                  ? '音频'
                  : material.material_type === 'video'
                    ? '视频'
                    : 'Markdown'}
              </Badge>
            )}
          </DialogTitle>
        </DialogHeader>

        {previewQuery.isLoading && (
          <div className="py-10 text-center text-sm text-muted-foreground">正在加载...</div>
        )}
        {previewQuery.isError && (
          <div className="py-6 text-center text-sm text-destructive">
            无法加载资料预览，请稍后重试
          </div>
        )}

        {previewQuery.data && material?.material_type === 'audio' && (
          <div className="py-4">
            <audio controls className="w-full" src={previewQuery.data.contentUrl} />
          </div>
        )}

        {previewQuery.data && material?.material_type === 'video' && (
          <video
            controls
            className="max-h-[70vh] w-full rounded-md bg-black"
            src={previewQuery.data.contentUrl}
          />
        )}

        {previewQuery.data && material?.material_type === 'markdown' && (
          <div className="markdown-body max-h-[70vh] overflow-y-auto rounded-md border p-4">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>
              {previewQuery.data.markdownText}
            </ReactMarkdown>
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}
