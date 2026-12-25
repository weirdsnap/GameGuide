import asyncio
import time

from fastapi import APIRouter, Request

from ..errors import QuotaExceeded
from ..schemas import StatusOut, QuotaOut

router = APIRouter()          # 一组装ask相关的路由，一组api都可以挂到一个router上

@router.get("/api/status", response_model=StatusOut)
async def handle_status(request: Request) -> StatusOut:
    state = request.app.state
    return StatusOut(
        status="ok",
        version=state.version,
        uptime=round(time.time() - state.start_time, 1),
        quota=QuotaOut(
            **state.quota.status()
        )

    )
# async def handle_status(request):
#     """GET /api/status — 健康检查"""
#     return web.json_response({
#         "status": "ok",
#         "version": APP_VERSION,
#         "uptime": round(time.time() - start_time, 1),
#         "quota": quota.status(),
#     })