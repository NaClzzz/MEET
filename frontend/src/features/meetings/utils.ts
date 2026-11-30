/** 将 ISO 时间字符串拆分为本地日期对象与 HH:mm 时间字符串 */
export function splitIsoDateTime(
  isoValue: string | null | undefined,
  fallbackTime: string,
): { date: Date | undefined; time: string } {
  if (!isoValue) {
    return { date: undefined, time: fallbackTime }
  }
  const parsed = new Date(isoValue)
  if (Number.isNaN(parsed.getTime())) {
    return { date: undefined, time: fallbackTime }
  }
  const pad = (n: number) => String(n).padStart(2, '0')
  return {
    date: new Date(parsed.getFullYear(), parsed.getMonth(), parsed.getDate()),
    time: `${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`,
  }
}

/** 将本地日期与 HH:mm 时间合并为 ISO 8601 字符串 */
export function combineDateAndTime(date: Date | undefined, time: string): string | null {
  if (!date) return null
  const [hourStr = '00', minuteStr = '00'] = time.split(':')
  const hours = Number(hourStr) || 0
  const minutes = Number(minuteStr) || 0
  const combined = new Date(date.getFullYear(), date.getMonth(), date.getDate(), hours, minutes)
  return combined.toISOString()
}

/** 格式化会议起止时间摘要 */
export function formatMeetingRange(
  startTime: string | null | undefined,
  endTime: string | null | undefined,
): string {
  if (!startTime && !endTime) return '时间未设置'
  const fmtDate = (value: string) => {
    const d = new Date(value)
    if (Number.isNaN(d.getTime())) return value
    const pad = (n: number) => String(n).padStart(2, '0')
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
  }
  if (startTime && endTime) {
    const end = new Date(endTime)
    const start = new Date(startTime)
    const pad = (n: number) => String(n).padStart(2, '0')
    if (
      start.getFullYear() === end.getFullYear() &&
      start.getMonth() === end.getMonth() &&
      start.getDate() === end.getDate()
    ) {
      return `${fmtDate(startTime)} ~ ${pad(end.getHours())}:${pad(end.getMinutes())}`
    }
    return `${fmtDate(startTime)} ~ ${fmtDate(endTime)}`
  }
  return startTime ? `${fmtDate(startTime)} 开始` : `${fmtDate(endTime!)} 结束`
}

/** 格式化文件字节大小为可读文本 */
export function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  const kb = bytes / 1024
  if (kb < 1024) return `${kb.toFixed(1)} KB`
  const mb = kb / 1024
  return `${mb.toFixed(1)} MB`
}

/** 格式化日期时间为本地简洁显示 */
export function formatDateTime(isoValue: string): string {
  const date = new Date(isoValue)
  if (Number.isNaN(date.getTime())) return isoValue
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

/** 将毫秒时间戳格式化为 mm:ss 或 hh:mm:ss */
export function formatDurationMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || ms < 0) return '00:00'
  const totalSeconds = Math.floor(ms / 1000)
  const hours = Math.floor(totalSeconds / 3600)
  const minutes = Math.floor((totalSeconds % 3600) / 60)
  const seconds = totalSeconds % 60
  const pad = (n: number) => String(n).padStart(2, '0')
  return hours > 0
    ? `${pad(hours)}:${pad(minutes)}:${pad(seconds)}`
    : `${pad(minutes)}:${pad(seconds)}`
}
