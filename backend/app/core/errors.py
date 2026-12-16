import asyncio
import logging
from collections.abc import Sequence
from contextvars import ContextVar
from typing import Any, TypedDict
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

# 请求链路追踪 ID 上下文变量（便于日志与 SSE 生成器读取）
request_id_ctx: ContextVar[str] = ContextVar("request_id", default="")

# 标准 HTTP 状态码到统一错误码映射
STATUS_CODE_TO_ERROR_CODE: dict[int, str] = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    413: "PAYLOAD_TOO_LARGE",
    416: "RANGE_NOT_SATISFIABLE",
    422: "VALIDATION_ERROR",
    429: "TOO_MANY_REQUESTS",
    499: "CLIENT_CLOSED_REQUEST",
    500: "INTERNAL_ERROR",
    502: "BAD_GATEWAY",
    503: "SERVICE_UNAVAILABLE",
    504: "GATEWAY_TIMEOUT",
}

# 标准 HTTP 状态码默认中文兜底提示
STATUS_CODE_DEFAULT_MESSAGE: dict[int, str] = {
    400: "请求参数或格式无效",
    401: "请先登录或重新验证身份",
    403: "无权执行此操作",
    404: "请求的资源不存在",
    405: "不支持的请求方法",
    409: "操作冲突，请刷新后重试",
    413: "请求体超出允许的体积上限",
    416: "请求的数据范围无效",
    422: "提交的数据校验失败，请检查输入",
    429: "请求过于频繁，请稍后重试",
    499: "客户端已取消请求",
    500: "服务器内部错误，请稍后重试",
    502: "上游服务调用失败，请稍后重试",
    503: "服务暂不可用，请稍后重试",
    504: "上游服务响应超时，请稍后重试",
}

# Pydantic 内置校验错误类型到简洁中文提示映射
_PYDANTIC_TYPE_MESSAGES: dict[str, str] = {
    "missing": "该字段为必填项",
    "json_invalid": "请求体 JSON 格式无效",
    "string_type": "必须为文本内容",
    "string_too_short": "内容长度不足",
    "string_too_long": "内容长度超出限制",
    "int_parsing": "必须为有效整数",
    "int_type": "必须为整数",
    "float_parsing": "必须为有效数字",
    "bool_parsing": "必须为布尔值",
    "list_type": "必须为列表格式",
    "dict_type": "必须为对象格式",
    "literal_error": "取值不在允许范围内",
    "greater_than": "数值必须大于允许下限",
    "greater_than_equal": "数值不能小于允许下限",
    "less_than": "数值必须小于允许上限",
    "less_than_equal": "数值不能大于允许上限",
    "datetime_parsing": "日期时间格式无效",
    "datetime_from_date_parsing": "日期时间格式无效",
    "none_required": "该字段必须为空",
    "extra_forbidden": "包含不支持的多余字段",
}

# loc 首段位置前缀（归一化为面向前端的业务字段路径时剔除）
_LOC_PREFIXES = {"body", "query", "path", "header", "cookie"}


class FieldError(TypedDict):
    """结构化单字段校验错误项"""

    field: str
    message: str


class ErrorResponsePayload(TypedDict):
    """后端统一纯净错误响应信封"""

    code: str
    message: str
    fields: list[FieldError] | None
    request_id: str


class AppError(Exception):
    """统一业务与领域异常，直接映射为纯净 JSON 错误信封"""

    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        code: str | None = None,
        fields: list[FieldError] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        """初始化异常状态码、语义错误码、可读消息及可选字段错误与协议头"""
        super().__init__(message)
        self.status_code = status_code
        self.code = code or STATUS_CODE_TO_ERROR_CODE.get(status_code, "INTERNAL_ERROR")
        self.message = message
        self.fields = fields
        self.headers = dict(headers) if headers else None


def generate_request_id() -> str:
    """生成带前缀的短请求追踪标识"""
    return f"req_{uuid4().hex[:12]}"


def get_current_request_id(request: Request | None = None) -> str:
    """优先从请求状态读取追踪标识，其次读取上下文变量，缺失时兜底生成"""
    if request is not None:
        state_rid = getattr(request.state, "request_id", None)
        if isinstance(state_rid, str) and state_rid:
            return state_rid
    ctx_rid = request_id_ctx.get()
    if ctx_rid:
        return ctx_rid
    return generate_request_id()


def build_error_payload(
    *,
    code: str,
    message: str,
    request_id: str | None = None,
    fields: list[FieldError] | None = None,
) -> ErrorResponsePayload:
    """构造纯净统一错误信封字典"""
    return {
        "code": code,
        "message": message,
        "fields": fields,
        "request_id": request_id or get_current_request_id(),
    }


def build_error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    request_id: str | None = None,
    fields: list[FieldError] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """构造携带 X-Request-Id 与原始协议头的统一 JSON 错误响应"""
    rid = request_id or get_current_request_id()
    merged_headers: dict[str, str] = {}
    if headers:
        merged_headers.update(headers)
    merged_headers["X-Request-Id"] = rid
    return JSONResponse(
        status_code=status_code,
        content=build_error_payload(
            code=code,
            message=message,
            request_id=rid,
            fields=fields,
        ),
        headers=merged_headers,
    )


def _normalize_loc(loc: Sequence[Any]) -> str:
    """将 Pydantic loc 元组归一化为点号字段路径，根节点统一为 _root"""
    parts = [str(item) for item in loc]
    if parts and parts[0] in _LOC_PREFIXES:
        parts = parts[1:]
    if not parts:
        return "_root"
    return ".".join(parts)


def _contains_cjk(text: str) -> bool:
    """判断字符串是否包含中文字符，用于区分自定义中文校验提示与英文默认文案"""
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _format_single_pydantic_message(err: dict[str, Any]) -> str:
    """将单条 Pydantic 错误转换为简洁可读中文提示，不泄露 input 或 ctx 原文"""
    err_type = str(err.get("type", ""))
    raw_msg = str(err.get("msg", "")).strip()

    if raw_msg.startswith("Value error, "):
        candidate = raw_msg[len("Value error, ") :].strip()
        if candidate and _contains_cjk(candidate):
            return candidate
    if raw_msg and _contains_cjk(raw_msg):
        return raw_msg

    if err_type == "string_too_long":
        ctx = err.get("ctx")
        max_len = ctx.get("max_length") if isinstance(ctx, dict) else None
        if isinstance(max_len, int):
            return f"长度不能超过 {max_len} 个字符"
    if err_type == "string_too_short":
        ctx = err.get("ctx")
        min_len = ctx.get("min_length") if isinstance(ctx, dict) else None
        if isinstance(min_len, int):
            return f"长度不能少于 {min_len} 个字符"

    return _PYDANTIC_TYPE_MESSAGES.get(err_type, "参数格式或取值无效")


def format_validation_errors(errors: Sequence[Any]) -> tuple[str, list[FieldError]]:
    """将 FastAPI RequestValidationError 列表归一化为首条提示与结构化字段明细"""
    fields: list[FieldError] = []
    for item in errors:
        if not isinstance(item, dict):
            continue
        loc = item.get("loc")
        field = _normalize_loc(loc if isinstance(loc, (list, tuple)) else ())
        message = _format_single_pydantic_message(item)
        fields.append({"field": field, "message": message})

    if not fields:
        return STATUS_CODE_DEFAULT_MESSAGE[422], []
    return fields[0]["message"], fields


def sanitize_upstream_error(
    exc: Exception,
    *,
    fallback: str,
    timeout_message: str = "上游服务响应超时，请稍后重试",
) -> str:
    """将模型、ASR、Embedding 等上游异常脱敏为受控中文消息，禁止透传原始堆栈或 SDK 原文"""
    if isinstance(exc, AppError):
        return exc.message
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return timeout_message
    exc_name = type(exc).__name__.lower()
    raw = str(exc).lower()
    if "timeout" in exc_name or "timed out" in raw or "超时" in raw:
        return timeout_message
    return fallback


def _normalize_http_exception_message(status_code: int, detail: Any) -> str:
    """将 Starlette/FastAPI HTTPException.detail 规整为可读中文消息"""
    if isinstance(detail, str) and detail.strip():
        cleaned = detail.strip()
        if _contains_cjk(cleaned):
            return cleaned
        if status_code in STATUS_CODE_DEFAULT_MESSAGE:
            return STATUS_CODE_DEFAULT_MESSAGE[status_code]
        return cleaned
    return STATUS_CODE_DEFAULT_MESSAGE.get(status_code, "请求处理失败，请稍后重试")


def register_exception_handlers(fastapi_app: FastAPI) -> None:
    """向 FastAPI 实例注册全局统一异常处理器（覆盖 AppError/HTTPException/422/500）"""

    @fastapi_app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        """处理自定义业务异常并输出统一错误信封"""
        return build_error_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            request_id=get_current_request_id(request),
            fields=exc.fields,
            headers=exc.headers,
        )

    @fastapi_app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
        """处理 FastAPI/Starlette 内置 HTTPException 并保留协议头"""
        code = STATUS_CODE_TO_ERROR_CODE.get(exc.status_code, "HTTP_ERROR")
        message = _normalize_http_exception_message(exc.status_code, exc.detail)
        headers = dict(exc.headers) if exc.headers else None
        return build_error_response(
            status_code=exc.status_code,
            code=code,
            message=message,
            request_id=get_current_request_id(request),
            headers=headers,
        )

    @fastapi_app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        """处理 422 请求校验异常并返回归一化字段错误列表"""
        summary_message, fields = format_validation_errors(exc.errors())
        return build_error_response(
            status_code=422,
            code="VALIDATION_ERROR",
            message=summary_message,
            request_id=get_current_request_id(request),
            fields=fields or None,
        )

    @fastapi_app.exception_handler(Exception)
    async def handle_unhandled_exception(
        request: Request,
        exc: Exception,
    ) -> JSONResponse:
        """兜底拦截未捕获异常，记录含 request_id 日志并返回脱敏 500 JSON"""
        rid = get_current_request_id(request)
        logger.exception(
            "未捕获服务端异常 (request_id=%s, method=%s, path=%s)",
            rid,
            request.method,
            request.url.path,
            exc_info=exc,
        )
        return build_error_response(
            status_code=500,
            code="INTERNAL_ERROR",
            message=STATUS_CODE_DEFAULT_MESSAGE[500],
            request_id=rid,
        )
