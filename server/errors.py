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

async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    response_body = ErrorOut(
        code=f"http_{exc.status_code}",  # 先机械映射，后面需要再细分
        error=str(exc.detail), # detail 可能是任意类型，统一成 str
        request_id=getattr(request.state, "request_id", None),  # 中间件还没上，先留位
    )
    # 此处不能返回 Model
    return JSONResponse(
        status_code=exc.status_code,
        content=response_body.model_dump()
    )

async def field_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    
    message = "Validation errors:"
    for error in exc.errors():
        message += f"\nField: {error['loc']}, Error: {error['msg']}"
    response_body = ErrorOut(
        code="http_400",
        error=message,
        request_id=getattr(request.state, "request_id", None),  # 中间件还没上，先留位
    )
    # 此处不能返回 Model
    return JSONResponse(
        status_code=400,
        content=response_body.model_dump()
    )

async def custom_exception_handler(request: Request, exc: QuotaExceeded) -> JSONResponse:
    response_body = ErrorOut(
        code=exc.code,  # 我觉得还是有必要再设计一下code体系的， B4 阶段实现
        error=exc.error,  # error 内容
        request_id=getattr(request.state, "request_id", None),  # 中间件还没上，先留位
    )
    # 此处不能返回 Model
    return JSONResponse(
        status_code=exc.status_code,
        content=response_body.model_dump()
    )

async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("未捕获异常: %s", exc)
    rid = getattr(request.state, "request_id", None)  # request.state 可能还没有request_id属性
    headers = {"X-Request-Id": rid} if rid else {}  # 注意：headers 的值不能为 None，所以没 rid 就不传
    response_body = ErrorOut(
        error="处理请求时出错",
        code="internal_error",
        request_id=rid,
    )
    return JSONResponse(
        status_code=500,
        content=response_body.model_dump(),
        headers=headers,
    )


def register_exception_handlers(app):
    """注册异常处理函数"""

    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, field_exception_handler)
    app.add_exception_handler(AppError, custom_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)

