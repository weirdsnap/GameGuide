import asyncio
import time

from fastapi import APIRouter

from rag_agent.multi_agent import ask
from .schemas import AskRequest, AskResponse, ErrorResponse

router = APIRouter()          # 一组装ask相关的路由，一组api都可以挂到一个router上

@router.post(                
    "/api/ask",
    response_model=AskResponse,
    responses={
        400: {"model": ErrorResponse, "description": "请求不合法"},
        429: {"model": ErrorResponse, "description": "限速或额度用尽"},
    },
)
async def handle_ask(body: AskRequest) -> AskResponse:
    # 身份与历史：先解析 session，再由服务端装配（SERVER_HISTORY=1）或沿用请求体 history
    client_id, session_id = 1, 1 # resolve_session(body)
    # history = assemble_history(session_id, body.get("history", []))

    meta: dict = {}
    history = [m.model_dump() for m in body.history] if body.history else None
    t0 = time.time()
    answer = await asyncio.to_thread(
        ask, body.question, history=history, verbose=True, meta=meta,
    )

    res = AskResponse(
        answer=answer,
        elapsed=round(time.time() - t0, 1)
    )

    return res