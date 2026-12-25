from dotenv import load_dotenv
import uvicorn
from fastapi import FastAPI

load_dotenv()

from .ask import router as ask_router
from .errors import register_exception_handlers

app = FastAPI()
register_exception_handlers(app)

@app.get("/")
async def root():
    return {"message": "Hello World"}

app.include_router(ask_router)   # 把 ask.py 里那组路由挂进应用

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