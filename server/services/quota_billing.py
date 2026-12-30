from contextlib import asynccontextmanager
from types import SimpleNamespace

from ..errors import QuotaExceeded
from .quota import DailyQuota

NON_LLM_ROUTES = {"menu", "unknown", "error"}

# @dataclass
# class Bill:
#     quota_status: dict

@asynccontextmanager
async def quota_billing(quota_service: DailyQuota, meta: dict):
    # 使用方法：
    # meta: dict = {}
    # async with quota_billing(quota_service, meta) as bill:
    #     limiter.record(ip)                      # 注意：能进这一行，说明 consume 已经成功了！
    #     answer = await asyncio.wait_for(...)
    #     # （异常退款完全不用在这里写，出错让它自然抛出去，quota_billing 自己会退！）
    # # async with 一结束，bill.quota_status 就是最终（可能退过款的）快照
    # return AskOut(..., quota=bill.quota_status)
    allowed, quota_status = quota_service.consume()
    if not allowed:
        raise QuotaExceeded(
            f"今天的 {quota_status['limit']} 个问题额度已经用完了，明天再来吧"
        )
    completed = False
    try:
        b = SimpleNamespace(quota_status=quota_status)
        yield b
        completed = True
    # finally 兜底结算：块内抛异常时跳过 completed=True
    # 这里以 completed==False 判定退款
    finally:
        route = meta.get("route") or ""
        if not completed or route in NON_LLM_ROUTES:
            b.quota_status = quota_service.refund()  
