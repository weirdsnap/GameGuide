import uuid

from fastapi import Depends, Request

from .services.rate import RateLimiter
from .services.quota import DailyQuota


def get_quota(request: Request) -> DailyQuota:
    # lifespan 装配的在这里取
    return request.app.state.quota

def get_rate_limiter(request: Request) -> RateLimiter:
    return request.app.state.rate_limiter

def get_start_time(request: Request) -> float:
    # TODO: 更严谨的时钟是 time.monotonic()
    # 当前与线上契约一致使用 time.time()（monotonic 更准但会与 uptime 旧口径差异）
    return request.app.state.start_time

def get_version(request: Request) -> str:
    return request.app.state.version

def get_config(request: Request) -> dict:
    return request.app.state.config

def get_client_ip(
        request: Request,
        config: dict = Depends(get_config)
    ) -> str:
    # trusted_prox XFF 逻辑从 api_server.py 搬来
    """只在已知反向代理之后采信 X-Forwarded-For 的第一个地址。"""
    remote = (request.client.host if request.client else None) or "unknown"
    if remote not in config["trusted_proxies"]:
        return remote
    forwarded = request.headers.get("X-Forwarded-For", "")
    client = forwarded.split(",", 1)[0].strip()
    return client or remote

# ===== 下一阶段 store 接入时的参考草稿 =====
# def resolve_session(body: dict) -> tuple[str | None, str | None]:
#     """解析本轮身份，返回 (client_id, session_id)。

#     规则 docs/SESSION_STORE_IMPL.md §4.1 
#       1. session_id 存在且 client 对得上 → 直接用（刷新续聊）
#       2. session_id 过期/对不上 → 新建，响应里回传新 id（前端无感）
#       3. 没有 session_id → 新建并挂在这个 client 下
#       4. 两个都没有 → 服务端生成 client_id
#       5. 存储不可用 → (None, None)，调用方回退到旧行为
#     """
#     raw_cid = str(body.get("client_id") or "").strip()
#     raw_sid = str(body.get("session_id") or "").strip()
#     cid, sid = raw_cid or None, raw_sid or None
#     try:
#         if not cid:
#             cid = uuid.uuid4().hex
#         if sid:
#             row = store.get_session(sid)
#             if row is not None and (not raw_cid or row["client_id"] == cid):
#                 store.touch_session(sid)
#                 return cid, sid
#             if row is not None:
#                 logger.warning("session %s 属于另一个 client，拒绝复用", sid[:8])
#         sid = uuid.uuid4().hex
#         store.ensure_session(session_id=sid, client_id=cid)
#         return cid, sid
#     except store.StoreError:
#         logger.warning("会话存储不可用，本轮走 legacy", exc_info=True)
#         return None, None