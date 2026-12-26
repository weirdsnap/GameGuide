from contextlib import asynccontextmanager
from pathlib import Path
import time

from dotenv import load_dotenv
from fastapi import FastAPI
import uvicorn

from .services.config import load_config
from .services.quota import DailyQuota
from .services.rate_limiter import RateLimiter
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

app.include_router(ask_router)   # 把 ask.py 里那组路由挂进应用
app.include_router(status_router)   # 把 status.py 里那组路由挂进应用

# @router.post("/api/ask", response_model=AskResponse)
# async def handle_ask(
#     body: AskRequest,                    # ① pydantic 自动校验，错了我看不到
#     ctx: RequestContext = Depends(...),  # ②③④ request_id/IP/限速在依赖里做完
# ):
#     async with quota_service.paid_turn(ctx) as turn:   # ⑤⑧ 扣费/退款进上下文管理器
#         result = await ask_service.run(body, turn)      # ⑦
#         return AskResponse.of(result)                   # ⑩ 响应模型兜底
# # 超时 → 中间件；500 → 全局异常处理器；观测 → 中间件统一记


# 由于路径操作是按顺序依次运行的，因此，一定要在 /users/{user_id} 之前声明 /users/me

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000, proxy_headers=False)