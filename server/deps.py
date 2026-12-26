from fastapi import Depends, Request

from .services.rate_limiter import RateLimiter
from .services.quota import DailyQuota

 # lifespan 装配的在这里取

def get_quota(request: Request) -> DailyQuota:
    return request.app.state.quota

def get_rate_limiter(request: Request) -> RateLimiter:
    return request.app.state.rate_limiter

def get_start_time(request: Request) -> float:
    # TODO: 更严谨的时钟是 time.monotonic()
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

