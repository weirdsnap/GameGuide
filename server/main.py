from contextlib import asynccontextmanager
from pathlib import Path
import time
import uuid

from dotenv import load_dotenv
from fastapi import FastAPI, Request
import uvicorn

from .services.config import load_config
from .services.quota import DailyQuota
from .services.rate import RateLimiter
from .services.version import app_version


load_dotenv()

from .routers.ask import router as ask_router
from .routers.status import router as status_router
from .errors import register_exception_handlers

@asynccontextmanager
async def lifespan(app: FastAPI):
    # ===== 启动阶段：yield 之前的代码 =====
    project_root = Path(__file__).resolve().parents[1]
    config = load_config(project_root)
    quota = DailyQuota(
        project_root / config["quota_file"],
        limit=config["daily_quota"]
    )
    rate_limiter = RateLimiter()
    app.state.rate_limiter = rate_limiter
    app.state.quota = quota
    app.state.start_time = time.time()
    app.state.version = app_version(project_root, config.get("version"))
    app.state.config = config
    yield  # 应用在此处开始接收请求
    # ===== 关闭阶段：yield 之后的代码 =====
    

app = FastAPI(lifespan=lifespan)
register_exception_handlers(app)

@app.get("/")
async def root():
    return {"message": "Hello World"}

@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
     # ── 前半段：请求进 handler 之前执行 ──
    incoming = (request.headers.get("X-Request-Id") or "").strip()
    rid = incoming or uuid.uuid4().hex[:12]
    request.state.request_id = rid

    # ── 分界点：把请求交给内层，并在这里「暂停等待」结果 ──
    response = await call_next(request)

    # ── 后半段：内层响应回来了，但还没发给客户端，在这里加工 ──
    response.headers["X-Request-Id"] = rid
    return response

app.include_router(ask_router)   # 把 ask.py 里那组路由挂进应用
app.include_router(status_router)   # 把 status.py 里那组路由挂进应用

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000, proxy_headers=False)