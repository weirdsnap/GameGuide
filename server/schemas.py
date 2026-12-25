"""请求/响应模型。FastAPI 的地基：先定契约，再写逻辑。"""
from typing import Literal

from pydantic import BaseModel, Field, field_validator

class ErrorOut(BaseModel):
    """错误响应类，统一错误返回字段格式"""
    error: str
    code: str
    request_id: str | None = None

# # handler 里只有成功路径，错误用抛的
# if quota_exhausted:
#     raise QuotaExhausted()        # 自定义异常
# return AskResponse(...)

# # 形状在一个地方统一产出（这就是「处理错误」那章的内容）
# @app.exception_handler(QuotaExhausted)
# async def _(request, exc):
#     return JSONResponse(status_code=429, content=ErrorResponse(
#         error="额度已用完", code="quota_exhausted",
#         request_id=request.state.request_id).model_dump())

class ChatMessage(BaseModel):
    """多轮历史里的一条消息。形状由 agent 层的消费方式决定graph.py:459。"""
    role: Literal["user", "assistant"]
    content: str

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "role": "user",
                    "content": "BG3,怎么偷巴尔的妈？"
                }
            ]
        }
    }

class AskIn(BaseModel):
    """用户提问请求"""
    question: str = Field(max_length=2000, description="user question")
    history: list[ChatMessage] | None = None
    session_id: str | None = None
    client_id: str | None = None

    @field_validator("question")
    @classmethod
    def question_not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Empty question!")
            # 抛 ValueError 会被 pydantic 收集进 ValidationError
            # FastAPI 再把它翻译成统一格式的错误响应
        return v

class AskOut(BaseModel):
    """用户提问响应"""
    answer: str
    elapsed: float # round(elapsed, 1)
    quota: dict | None = None
    turn_id: str | None = None
    session_id: str | None = None
    client_id: str | None = None


class QuotaOut(BaseModel):
    """全局每日额度状态（DailyQuota.status() 的形状，各端点复用）"""
    date: str
    used: int
    limit: int
    remaining: int

class StatusOut(BaseModel):
    """状态响应"""
    status: str
    version: str
    uptime: float
    quota: QuotaOut