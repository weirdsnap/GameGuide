import time

from fastapi import APIRouter, Depends, Request

from ..services.quota import DailyQuota

from ..deps import get_quota, get_version, get_start_time

from ..schemas import StatusOut, QuotaOut

router = APIRouter()          # 一组装status相关的路由，一组api都可以挂到一个router上

@router.get("/api/status", response_model=StatusOut)
async def handle_status(
    quota: DailyQuota = Depends(get_quota),
    version: str = Depends(get_version),
    start_time: float = Depends(get_start_time),
) -> StatusOut:
    return StatusOut(
        status="ok",
        version=version,
        uptime=round(time.time() - start_time, 1),
        quota=QuotaOut(
            **quota.status()
        )
    )

@router.get("/api/quota", response_model=QuotaOut)
async def handle_quota(
    quota_service: DailyQuota = Depends(get_quota)
) -> QuotaOut:
    return quota_service.status()
