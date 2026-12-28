import asyncio
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException

from rag_agent.multi_agent import ask  # TODO: 

from ..errors import AppError, QuotaExceeded, RateLimited
from ..schemas import AskIn, AskOut, ErrorOut
from ..deps import get_client_ip, get_config, get_rate_limiter, get_quota
from ..services.rate import RateLimiter
from ..services.quota import DailyQuota


NON_LLM_ROUTES = {"menu", "unknown", "error"}   # 已从 api_server.py:268 核对，原样抄来当模块常量


router = APIRouter()          # 一组装ask相关的路由，一组api都可以挂到一个router上

@router.post(                
    "/api/ask",
    response_model=AskOut,
    responses={
        400: {"model": ErrorOut, "description": "请求不合法"},
        429: {"model": ErrorOut, "description": "限速或额度用尽"},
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

    allowed, quota_status = quota_service.consume()
    if not allowed:
        raise QuotaExceeded(
            f"今天的 {quota_status['limit']} 个问题额度已经用完了，明天再来吧"
        )
    limiter.record(ip)

    meta: dict = {}
    history = [m.model_dump() for m in body.history] if body.history else None
    t0 = time.time()
    try:
        answer = await asyncio.wait_for(
            asyncio.to_thread(
                ask, body.question, history=history, verbose=True, meta=meta,
            ),
            timeout=config["request_timeout"]
        )
    except TimeoutError:
        quota_service.refund()
        raise HTTPException(status_code=504, detail="请求处理超时，请稍后重试")
    except Exception as e:
        quota_service.refund()
        raise AppError("处理请求时出错") from e

    route = meta.get("route") or ""
    if route in NON_LLM_ROUTES:
        quota_status = quota_service.refund()        # 重新赋值成退款后的快照

    res = AskOut(
        answer=answer,
        elapsed=round(time.time() - t0, 1),
        quota=quota_status,
        turn_id=turn_id,
        client_id=client_id,
        session_id=session_id
    )

    return res