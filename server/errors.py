import logging
logger = logging.getLogger("gameguide.api")

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from starlette.exceptions import HTTPException as StarletteHTTPException


from .schemas import ErrorOut


class AppError(Exception):
    """业务异常基类：子类只需声明状态码与 code。"""
    status_code: int = 500
    code: str = "internal_error"

    def __init__(self, error: str):
        self.error = error          # 给人看的消息
        super().__init__(error)

class QuotaExceeded(AppError):
    status_code = 429
    code = "quota_exceeded"

class RateLimited(AppError):
    status_code = 429
    code = "rate_limited"


def error_response(
        request: Request,
        status_code: int,
        error: str,
        code: str
    ) -> JSONResponse:
    rid = getattr(request.state, "request_id", None)  # request.state 可能还没有request_id属性
    headers = {"X-Request-Id": rid} if rid else {}  # 注意：headers 的值不能为 None，所以没 rid 就不传
    # 使用ErrorOut保证契约格式
    response_body = ErrorOut(
        error=error,
        code=code,
        request_id=rid,
    )
    # 异常处理器显式返回 JSONResponse，序列化用 model_dump()
    return JSONResponse(
        status_code=status_code,
        content=response_body.model_dump(),
        headers=headers
    )

async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    
    return error_response(
        request, 
        exc.status_code, 
        str(exc.detail), # detail 可能是任意类型，统一成 str
        f"http_{exc.status_code}"  # 先机械映射，后面需要再细分
    )


async def field_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    
    message = "Validation errors:"
    for error in exc.errors():
        message += f"\nField: {error['loc']}, Error: {error['msg']}"
    return error_response(request, 400, message, "http_400")
    
async def custom_exception_handler(request: Request, exc: AppError) -> JSONResponse:
    logger.warning("请求处理异常，%s", request.url.path)
    # TODO(B4): code 与 phase1 语义码表对齐（如 quota_exhausted / bad_request）
    return error_response(request, exc.status_code, exc.error, exc.code)
    
async def time_out_exception_handler(request: Request, exc: TimeoutError) -> JSONResponse:
    logger.warning("请求处理超时，%s", request.url.path)
    return error_response(request, 504, "请求处理超时，请稍后重试", "http_504")

async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("未捕获异常: %s", exc)
    return error_response(request, 500, "处理请求时出错", "internal_error")

def register_exception_handlers(app):
    """注册异常处理函数"""

    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, field_exception_handler)
    app.add_exception_handler(AppError, custom_exception_handler)
    
    app.add_exception_handler(TimeoutError, time_out_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)

