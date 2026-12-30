import asyncio
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException

from rag_agent.multi_agent import ask  # TODO(后续阶段): 统一接 ask/ask_stream 的正式调用封装

from ..errors import AppError, QuotaExceeded, RateLimited
from ..schemas import AskIn, AskOut, ErrorOut
from ..deps import get_client_ip, get_config, get_rate_limiter, get_quota
from ..services.rate import RateLimiter
from ..services.quota import DailyQuota
from ..services.quota_billing import quota_billing 


router = APIRouter()          # 一组装ask相关的路由，一组api都可以挂到一个router上

@router.post(                
    "/api/ask",
    response_model=AskOut,
    responses={
        400: {"model": ErrorOut, "description": "请求不合法"},
        429: {"model": ErrorOut, "description": "限速或额度用尽"},
        500: {"model": ErrorOut, "description": "处理请求时出错"},
        504: {"model": ErrorOut, "description": "请求处理超时，请稍后重试"},
    },
)
async def handle_ask(
    body: AskIn,
    ip: str = Depends(get_client_ip),
    config: dict = Depends(get_config),
    limiter: RateLimiter = Depends(get_rate_limiter),
    quota_service: DailyQuota = Depends(get_quota),
) -> AskOut:
    # TODO： 涉及store 的部分
    # 身份与历史：先解析 session，再由服务端装配（SERVER_HISTORY=1）或沿用请求体 history
    # client_id, session_id = 1, 1 # resolve_session(body)
    # history = assemble_history(session_id, body.get("history", []))

    client_id, session_id = body.client_id, body.session_id
    turn_id = uuid.uuid4().hex[:12]

    ok, msg = limiter.check(ip, config)
    if not ok:
        raise RateLimited(msg)

    history = [m.model_dump() for m in body.history] if body.history else None
    t0 = time.time()

    meta: dict = {}
    async with quota_billing(quota_service, meta) as bill:
        limiter.record(ip)                      # 注意：能进这一行，说明 consume 已经成功了！
        answer = await asyncio.wait_for(
            asyncio.to_thread(
                ask, body.question, history=history, verbose=True, meta=meta,
            ),
            timeout=config["request_timeout"]
        )

    quota_status = bill.quota_status # async with 退出时已完成退款结算，此处取最终快照

    res = AskOut(
        answer=answer,
        elapsed=round(time.time() - t0, 1),
        quota=quota_status,
        turn_id=turn_id,
        client_id=client_id,
        session_id=session_id
    )

    return res