import { CircleAlert, CircleCheck, Info, Loader2, TriangleAlert } from 'lucide-react'
import type { CSSProperties } from 'react'
import { Toaster as Sonner, type ToasterProps } from 'sonner'

/** 全局 Toast 通知容器（适配 Vite + Tailwind v4 CSS 变量，不依赖 next-themes） */
export function Toaster({ ...props }: ToasterProps) {
  return (
    <Sonner
      theme="light"
      className="toaster group"
      icons={{
        success: <CircleCheck className="h-4 w-4 text-emerald-600" />,
        info: <Info className="h-4 w-4 text-muted-foreground" />,
        warning: <TriangleAlert className="h-4 w-4 text-amber-600" />,
        error: <CircleAlert className="h-4 w-4 text-destructive" />,
        loading: <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />,
      }}
      style={
        {
          '--normal-bg': 'var(--popover)',
          '--normal-text': 'var(--popover-foreground)',
          '--normal-border': 'var(--border)',
          '--border-radius': 'var(--radius)',
        } as CSSProperties
      }
      {...props}
    />
  )
}
