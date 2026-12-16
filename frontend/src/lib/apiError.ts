/** 后端结构化单字段校验错误 */
export interface ApiFieldError {
  field: string
  message: string
}

/** 前端统一异常分类 */
export type ApiErrorKind = 'http' | 'timeout' | 'network' | 'abort' | 'stream'

/** 构造 ApiError 所需的参数 */
export interface ApiErrorOptions {
  status?: number | null
  code?: string
  message: string
  fields?: ApiFieldError[] | null
  requestId?: string | null
  kind: ApiErrorKind
}

/** 后端纯净错误响应信封原始结构 */
interface RawErrorEnvelope {
  code?: unknown
  message?: unknown
  fields?: unknown
  request_id?: unknown
}

/** 常见 HTTP 状态码中文兜底提示 */
const DEFAULT_STATUS_MESSAGES: Record<number, string> = {
  400: '请求参数或格式无效',
  401: '登录状态已失效，请重新登录',
  403: '无权执行此操作',
  404: '请求的资源不存在',
  405: '不支持的请求方式',
  409: '操作冲突，已刷新最新状态',
  413: '上传文件超出允许的体积上限',
  422: '提交的数据校验失败，请检查输入',
  499: '请求已取消',
  500: '服务器内部错误，请稍后重试',
  502: '上游服务调用失败，请稍后重试',
  503: '服务暂不可用，请稍后重试',
  504: '请求处理超时，请稍后重试',
}

/** 全站统一 API 与流式请求异常类 */
export class ApiError extends Error {
  status: number | null
  code: string
  fields: ApiFieldError[] | null
  requestId: string | null
  kind: ApiErrorKind

  constructor(options: ApiErrorOptions) {
    super(options.message)
    this.name = 'ApiError'
    this.status = options.status ?? null
    this.code = options.code ?? 'UNKNOWN_ERROR'
    this.fields = options.fields ?? null
    this.requestId = options.requestId ?? null
    this.kind = options.kind
  }
}

/** 安全解析并规范化结构化字段错误数组 */
function normalizeFields(raw: unknown): ApiFieldError[] | null {
  if (!Array.isArray(raw)) return null
  const normalized: ApiFieldError[] = []
  for (const item of raw) {
    if (typeof item !== 'object' || item === null) continue
    const record = item as { field?: unknown; message?: unknown }
    if (typeof record.field === 'string' && typeof record.message === 'string') {
      const field = record.field.trim()
      const message = record.message.trim()
      if (field && message) {
        normalized.push({ field, message })
      }
    }
  }
  return normalized.length > 0 ? normalized : null
}

/** 从已解析的 JSON 错误体或响应元数据构造 ApiError（供 ky error.data 与原生 fetch 共用） */
export function parseErrorEnvelopeData(
  data: unknown,
  status: number,
  fallbackMessage?: string,
  headerRequestId?: string | null,
): ApiError {
  const defaultMsg = fallbackMessage || DEFAULT_STATUS_MESSAGES[status] || `请求失败（${status}）`

  if (typeof data === 'object' && data !== null) {
    const envelope = data as RawErrorEnvelope
    const code =
      typeof envelope.code === 'string' && envelope.code.trim()
        ? envelope.code.trim()
        : `HTTP_${status}`
    const message =
      typeof envelope.message === 'string' && envelope.message.trim()
        ? envelope.message.trim()
        : defaultMsg
    const requestId =
      typeof envelope.request_id === 'string' && envelope.request_id.trim()
        ? envelope.request_id.trim()
        : (headerRequestId ?? null)
    const fields = normalizeFields(envelope.fields)
    return new ApiError({
      status,
      code,
      message,
      fields,
      requestId,
      kind: 'http',
    })
  }

  return new ApiError({
    status,
    code: `HTTP_${status}`,
    message: defaultMsg,
    fields: null,
    requestId: headerRequestId ?? null,
    kind: 'http',
  })
}

/** 从原生 fetch Response 读取统一错误信封并构造 ApiError */
export async function parseApiErrorFromResponse(
  response: Response,
  fallbackMessage?: string,
): Promise<ApiError> {
  const headerRequestId = response.headers.get('X-Request-Id')
  try {
    const contentType = response.headers.get('content-type') ?? ''
    if (contentType.includes('application/json')) {
      const data: unknown = await response.json()
      return parseErrorEnvelopeData(data, response.status, fallbackMessage, headerRequestId)
    }
  } catch {
    // 忽略非 JSON 或无法读取响应体的解析错误，回退状态码默认文案
  }
  return parseErrorEnvelopeData(null, response.status, fallbackMessage, headerRequestId)
}

/** 判断异常是否为主动取消请求（支持原生 AbortError 与归一化 ApiError） */
export function isAbortApiError(error: unknown): boolean {
  if (error instanceof ApiError) {
    return error.kind === 'abort'
  }
  return error instanceof DOMException && error.name === 'AbortError'
}

/** 判断异常是否为 409 并发冲突 */
export function isApiConflictError(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409
}

/** 判断异常是否为客户端终止性 4xx 错误（不自动重试、停止轮询） */
export function isTerminalClientError(error: unknown): boolean {
  return (
    error instanceof ApiError && error.status !== null && error.status >= 400 && error.status < 500
  )
}

/** 将任意捕获到的异常归一化为 ApiError（已是 ApiError 时原样返回） */
export function toApiError(error: unknown, fallbackMessage = '请求失败，请稍后重试'): ApiError {
  if (error instanceof ApiError) {
    return error
  }
  if (error instanceof DOMException && error.name === 'AbortError') {
    return new ApiError({
      status: null,
      code: 'ABORTED',
      message: '请求已取消',
      kind: 'abort',
    })
  }
  if (error instanceof Error && error.name === 'TimeoutError') {
    return new ApiError({
      status: null,
      code: 'TIMEOUT',
      message: '请求超时，请稍后确认最新状态或重试',
      kind: 'timeout',
    })
  }
  if (error instanceof TypeError) {
    return new ApiError({
      status: null,
      code: 'NETWORK_ERROR',
      message: '网络连接异常，请检查网络或后端服务状态',
      kind: 'network',
    })
  }
  if (error instanceof Error && error.message.trim()) {
    return new ApiError({
      status: null,
      code: 'UNKNOWN_ERROR',
      message: error.message.trim(),
      kind: 'network',
    })
  }
  return new ApiError({
    status: null,
    code: 'UNKNOWN_ERROR',
    message: fallbackMessage,
    kind: 'network',
  })
}
