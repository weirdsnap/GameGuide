from fastapi import Request

from .services.quota import DailyQuota


def get_quota(request: Request) -> DailyQuota:
    return request.app.state.quota          # lifespan 装配的在这里取

def get_start_time(request: Request) -> float:
    # TODO: 更严谨的时钟是 time.monotonic()
    return request.app.state.start_time

def get_version(request: Request) -> str:
    return request.app.state.version

def get_client_ip(request: Request) -> str:
    ...                                      # trusted_prox XFF 逻辑从 api_server.py 搬来