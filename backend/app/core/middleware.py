import re

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import settings
from app.core.errors import (
    build_error_response,
    generate_request_id,
    get_current_request_id,
    request_id_ctx,
)

# 会议资料上传路由正则（允许大文件体积上限 + multipart 封装开销）
_MATERIAL_UPLOAD_PATH_RE = re.compile(r"^/api/v1/meetings/\d+/materials/?$")

# 允许透传的入站 X-Request-Id 安全字符集与长度限制
_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class _RequestBodyTooLargeError(BaseException):
    """流式接收请求体超过入口上限时抛出的中断信号（继承 BaseException 以穿过 FastAPI JSON 解析拦截）"""


def _resolve_request_body_limit(method: str, path: str) -> int:
    """根据请求方法与路径动态解析入口允许的最大请求体字节数"""
    if method.upper() == "POST" and _MATERIAL_UPLOAD_PATH_RE.match(path):
        return settings.max_media_upload_bytes + settings.max_upload_request_overhead_bytes
    return settings.max_request_body_bytes


def _parse_content_length(scope: Scope) -> int | None:
    """安全解析请求头中的 Content-Length，非法或缺失时返回 None"""
    raw = Headers(scope=scope).get("content-length")
    if raw is None:
        return None
    try:
        value = int(raw.strip())
        return value if value >= 0 else None
    except ValueError:
        return None


def _resolve_inbound_request_id(scope: Scope) -> str:
    """解析或生成当前请求追踪 ID（校验合法字符与长度，不合法时重新生成）"""
    raw = Headers(scope=scope).get("x-request-id")
    if raw:
        candidate = raw.strip()
        if _SAFE_REQUEST_ID_RE.match(candidate):
            return candidate
    return generate_request_id()


class RequestIdMiddleware:
    """最外层纯 ASGI 请求追踪中间件：写入 scope.state、ContextVar 与响应 X-Request-Id 头"""

    def __init__(self, app: ASGIApp) -> None:
        """初始化包装下游 ASGI 应用的请求追踪中间件"""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """为每个 HTTP 请求绑定唯一 X-Request-Id 并覆盖 413/500/预检响应头"""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        rid = _resolve_inbound_request_id(scope)
        state = scope.setdefault("state", {})
        state["request_id"] = rid
        token = request_id_ctx.set(rid)

        async def send_with_request_id(message: Message) -> None:
            """在响应头发送前统一注入 X-Request-Id"""
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Request-Id"] = rid
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            request_id_ctx.reset(token)


class RequestBodySizeLimitMiddleware:
    """入口级请求体大小限制中间件：先校验 Content-Length，再对流式接收字节做硬上限拦截"""

    def __init__(self, app: ASGIApp) -> None:
        """初始化包装下游 ASGI 应用的请求体限流中间件"""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """拦截超限 HTTP 请求并返回统一纯净 JSON 413 错误信封"""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = scope.get("method", "GET")
        path = scope.get("path", "")
        max_bytes = _resolve_request_body_limit(method, path)
        content_length = _parse_content_length(scope)
        rid = (
            scope.get("state", {}).get("request_id")
            if isinstance(scope.get("state"), dict)
            else None
        ) or get_current_request_id()

        if content_length is not None and content_length > max_bytes:
            response = build_error_response(
                status_code=413,
                code="PAYLOAD_TOO_LARGE",
                message="请求体超出允许的体积上限",
                request_id=rid,
            )
            await response(scope, receive, send)
            return

        received_bytes = 0
        response_started = False

        async def limited_receive() -> Message:
            """对 chunked 或未如实声明 Content-Length 的请求体做实时字节计数拦截"""
            nonlocal received_bytes
            message = await receive()
            if message["type"] == "http.request":
                body = message.get("body", b"")
                received_bytes += len(body)
                if received_bytes > max_bytes:
                    raise _RequestBodyTooLargeError()
            return message

        async def tracked_send(message: Message) -> None:
            """追踪响应头是否已发出，避免重复发送响应"""
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except _RequestBodyTooLargeError:
            if response_started:
                raise
            response = build_error_response(
                status_code=413,
                code="PAYLOAD_TOO_LARGE",
                message="请求体超出允许的体积上限",
                request_id=rid,
            )
            await response(scope, receive, send)
