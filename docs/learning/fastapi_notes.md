# FastAPI 学习笔记

> 个人速查用，随学习进度持续补充。pytest 测试写法在 `pytest_notes.md`；配合 `server/` 沙箱与
> `docs/api_evolution/`（演进方案）使用。
> 原则：**声明式 API——你写类型标注，框架干活。**

---

## 1. 心智模型

**两层结构**：FastAPI 只是框架（路由/校验/文档），不干网络；网络由
ASGI 服务器（uvicorn）负责。ASGI = 服务器与框架之间的标准异步接口
（对比：aiohttp 是框架+服务器二合一，所以以前看不到这一层）。

```
客户端 ──HTTP──> uvicorn（监听端口、解析 HTTP）──ASGI──> FastAPI（路由、handler）
```

**声明式 API**：handler 的函数签名就是接口声明。FastAPI 启动时读类型标注，
按规则决定每个参数从请求哪部分取——你写标注，框架干活。

**启动方式**（等价三选一，项目用第三种）：

```python
uvicorn main:app --port 8000          # CLI，模块:变量
fastapi dev main.py                   # FastAPI CLI（读 pyproject 的 [tool.fastapi] entrypoint）
uvicorn.run(app, port=8000, proxy_headers=False)   # 代码内启动（项目选择：可控、入口统一）
```

## 2. 参数注入规则（看签名心算端点要什么）

| 参数形态 | 来源 |
|---|---|
| 名字在路径里（`/x/{session_id}`） | 路径参数 |
| 标量（`int`/`str`/`bool`）、无标注 | 查询参数 |
| `BaseModel` 子类（单个） | 请求体（整个 JSON 即模型） |
| `BaseModel` 子类（多个） | body 按键嵌套：`{"item": {...}, "user": {...}}` |
| `Query()` / `Path()` / `Body()` | 按标注强制（标量进 body 用 `Body()`） |
| `Depends(...)` | 依赖注入（不是请求数据） |

实践原则：**一个端点一个 body 模型**，字段全收进去（多模型按键嵌套会改变
body 形状 = 改契约，前端要跟着改）。

## 3. BaseModel 与 field_validator

`BaseModel`：声明式数据容器（形似 dataclass），多三样能力：
**解析**（JSON→对象，类型能转则转）、**校验**（失败抛 ValidationError）、
**导出 JSON Schema**（喂 OpenAPI）。声明字段即白捡 `__init__`/校验/序列化。

数据流（入站）：

```
JSON body → 类型检查（转不了 → ValidationError）
          → field_validator（业务规则，拿到的 v 已过类型检查；
            return 值写回字段；raise ValueError → 收集进 ValidationError）
          → handler 拿到干净对象
```

`field_validator` 放**语义规则**（strip、拒空白）；类型/必填放**字段声明**。
handler 里因此一行校验代码都没有。

**约束三层，能用下层就不用上层**：

1. 类型标注（`str`/`int`）——最粗的形状；
2. `Field(...)`——声明式约束（`max_length`/`ge`/`le`/`pattern`）+ 文档元数据
   （`description`/`examples` 进 OpenAPI，纯为 `/docs` 服务）；
3. `field_validator`——命令式，只有「要加工（strip 写回）、逻辑复杂」时才用；
   跨字段规则用 `@model_validator`（管整个模型）。

理由：声明式约束会翻译成 JSON Schema，文档与代码生成器都「看得见」；
validator 是黑盒代码，只有执行时才暴露。

**给字段加限制的思考过程**（以 `question` 加 `max_length` 为例）：

1. 先看现状：旧代码无限制 → 加限制 = 新增拒绝，属于「加固」，要论证；
2. 为什么限：问题文本原样进 LLM prompt，超长 = 单次烧 token + 挤占上下文，
   是真实的成本/滥用风险；
3. 定多少：取「正常用户碰不到、攻击者才撞上」的值（业务常识的 10 倍量级，
   攻略问题几百字顶天 → 2000）；太紧误伤（贴日志的用户），太松没意义；
4. 生效顺序：`Field(max_length)` 在类型校验阶段、**先于** field_validator——
   要知道自己的错误按什么顺序出现。

**嵌套模型**（给 `history` 建模的实例）：`list[dict]` 里的 dict 也换成模型，
pydantic 递归校验，错误精确定位到 `history.2.content`（裸 dict 时同样的错误
会在 agent 层深处 KeyError）。设计依据是**去下游查真实消费**：本项目
`graph.py:459` 只认 `role ∈ {user, assistant}` → 所以 `role` 用
`Literal["user", "assistant"]` 而不是 `str`（传 system 从「静默丢弃」变「边界
拒绝」）。pydantic 默认忽略未声明字段 → 前端多传键不会破，向后兼容安全。
边界上用 `[m.model_dump() for m in history]` 转回 list[dict] 再传给 agent 层，
agent 零改动。

`response_model=X` 双职责：出站校验 + **过滤**（多塞的内部字段被剥掉，
实现细节不漏出契约边界）。

## 4. 两条契约（别混）

```
前端 ──① HTTP 契约──> server ──② 函数契约──> rag_agent
     schemas.py              ask()/ask_stream() + meta 字典
```

- ① 对外公开，改动 = 违约 → **只增不改**（字段可加，名字/状态码/形状不改）。
- ② 内部接口，想改就改，两边同步改完即可（现在还是「字典约定」，将来可建模）。

**框架默认 vs 既有承诺，承诺赢**（两处实例）：
- FastAPI 校验失败默认 **422**；线上承诺是 **400 + {"error": ...}**
  （前端把 error 当回答渲染）→ 注册 `RequestValidationError` handler 翻译。
- 旧 `_int_query` 对 `?limit=abc` **静默回退默认值**；`Query(int)` 会直接报错。
  迁移时要么按承诺保留旧行为，要么确认前端不传非法值后采用新行为。

## 5. 教程章节阅读地图

必看（按序）：第一步 → 请求体 → 请求体-字段 → 请求体-嵌套模型 →
声明请求示例数据 → 响应模型-返回类型 → 响应状态码 → 处理错误 →
依赖注入-第一步 → 类作为依赖 → 子依赖 → 更大的应用-多文件 → 中间件 → 测试。

扫一眼：路径参数与数值校验、查询参数与字符串校验、查询参数模型、
额外模型、路径操作配置（tags/summary/deprecated）、yield 依赖、
JSON 兼容编码器、元数据和文档 URL、后台任务。

进阶指南挑：自定义响应（StreamingResponse，SSE 用）、直接返回响应 +
使用 Request（`is_disconnected()` 断连检测）、Lifespan 事件（后台 loop 起停）、
在代理后面（对照我们 `proxy_headers=False`）、设置和环境变量
（pydantic-settings）、异步测试（httpx + ASGITransport + LifespanManager）。

跳过：请求体-多个参数、请求体-更新、额外数据类型、Cookie/Header 参数
（XFF 走中间件直读）、表单/文件全系列、**Security 全章（无密码）**、
SQL 数据库（有自己的 SQLite 层）、静态文件/模板、WebSockets、子应用。

注意：教程示例是「单文件挂 app」最简形态；项目结构以「更大的应用」
（APIRouter + create_app 工厂 + Depends）为准。

## 6. 旧（aiohttp）→ 新（FastAPI）对照表

| aiohttp（api_server.py） | FastAPI |
|---|---|
| `app.router.add_post("/api/ask", handle_ask)` | `@router.post("/api/ask")` 装饰器（声明即注册） |
| 19 行集中注册 | 按业务拆 `APIRouter`，`include_router` 汇总 |
| `body = await request.json()` + `body.get` | `body: AskRequest` 入参注入 |
| `_int_query()` 手写夹取 | `Query(50, ge=1, le=200)`（行为差异见 §4） |
| `cors_middleware` 手写 | 中间件层（别叠 Starlette CORSMiddleware，会重复头） |
| `on_startup` / `on_cleanup` | `lifespan`（asynccontextmanager） |
| `web.run_app(app, ...)` | `uvicorn.run(app, proxy_headers=False)` |
| `request.remote` | `request.client.host`（**可能为 None**，要兜底） |
| 写入抛 ConnectionResetError 探断连 | 每轮 `await request.is_disconnected()` |
| `web.StreamResponse` + 手写 SSE | `StreamingResponse(async_gen)` |
| 手写校验 → 400 | 校验失败默认 422 → exception_handler 翻译成 400 |
| `/docs` 无 | 自带 `/docs` + `/openapi.json`（注意限回环访问） |

## 7. Python 导入机制（排障用）

**包的前提**：目录里有 `__init__.py`（可为空）才是包；相对导入
（`from .x import y`）只在「文件作为包的一部分被加载」时有效。

**两种启动方式决定 sys.path**（import 错误诊断的第一把钥匙）：

- `python 路径/文件.py` → 文件是无主脚本（`__main__`，不属于任何包），
  **脚本所在目录**进 sys.path；相对导入直接炸
  （"attempted relative import with no known parent package"）；
- `python -m 包.模块` → 以包为单位加载，**当前目录**进 sys.path，
  相对导入可用。项目内启动一律用这种：`python -m server.main`。

**连锁错误**：相对导入报错时，把 `.` 删掉只是「绕」——文件变成顶层模块加载
（模块名污染，如 `schemas` 这种通用名易撞车），且换启动方式就坏。
正确修法是补齐 `__init__.py` + 恢复相对导入 + `-m` 启动。

**终极解法**：`pip install -e .`（editable 安装，见 §7 pyproject）之后，
包在任何启动方式、任何 cwd 下都是同一个包——项目从 sys.path hack 走到
打包就是为了消掉「启动方式决定 import 成败」的脆弱性。

## 8. 自定义响应头

**是什么**：HTTP 响应里状态行之后、body 之前的键值对（元信息）。FastAPI 里
声明一个 `response: Response` 入参，框架把「即将发出的响应对象」递给你，
往 `response.headers["X-..."] = ...` 写即可，返回值照常是 body。
`X-` 开头是「非标准头」的命名惯例。

**企业典型用途**：

| 用途 | 例子 | 本项目对应 |
|---|---|---|
| 链路追踪 | `X-Request-ID` | 统一错误体里的 `request_id`——同一 id 进 body、日志、响应头，三处对账 |
| 限速/额度余量 | `X-RateLimit-Remaining` | GitHub 等企业 API 惯例；我们现在塞在 body 的 `quota` 字段 |
| 缓存策略 | `Cache-Control: no-store` | SSE 接口防中间层缓存 |
| 废弃警告 | `Deprecation` / `Sunset` | 旧接口下线前提醒调用方 |
| 分页 | `Link: <...>; rel="next"` | dashboard turns 游标分页 |

**落地方式的选择**：单个 handler 用 `response: Response` 入参；**所有响应都要带**
的头（如 `X-Request-ID`）放中间件里统一写——这是 B1 之后 request_id 中间件的
标准做法：中间件生成 id → 写 `request.state`（handler 用）→ 写响应头
（客户端/日志对账用），handler 零感知。

### `request_id` 设计原理深挖

**1. 本质**：correlation ID（关联 ID / 请求级追踪单号），给一次 HTTP 请求发一个
唯一标识，让中间件 → 依赖 → handler → 异常处理器 → 访问日志/turn 日志/错误体
全程挂同一个号。出了错拿它 grep 日志，能把这一次请求的行从并发交错的几百行里精准捞出。

**2. 双写位置分工**：响应头 `X-Request-Id` 给机器/网关/curl/浏览器 Network 看，
**全响应类型通用**（含 404、静态文件、SSE）；`ErrorOut.request_id` 给前端代码/报错用户
读（前端把 error 当回答渲染，埋点上报可直接从 body 取）。

**3. `request.state` vs `app.state`**（关键区分）：
- `app.state` 是**进程级口袋**，全局所有并发请求共享（放 quota/config）——
  把 request_id 放这里会互相覆盖串号；
- `request.state` 是**单次请求私有口袋**（底层存 ASGI `scope["state"]`），随请求创建
  随请求销毁。中间件写进去，下游 handler/deps/异常处理器经 `request` 都能取到——
  因为中间件和 handler 之间隔着框架的路由/依赖调度层，自定义参数传不过去，
  只能挂在 `request` 信封上。

**4. 客户端传入的 `X-Request-Id` 不要盲信**：它是公网输入——畸形编码写回响应头可能抛错、
超长字符串会撑爆日志、特殊字符污染纯文本日志。工程做法：白名单 sanitize——符合
`^[A-Za-z0-9_-]{1,64}$` 才采纳回显，否则当作没传由服务端重新生成（正常值如
`trace-abc-001` 照样回显；乱码则重生成新 id）。
TDD 切法：分两刀——第一刀先按「非空原样回用 + 12 位 hex 生成」跑通转绿；第二刀再加
测试「传中文/超长 id → 不回显、响应 id 为 12 位新生成值」（先红 `assert 乱码 != rid`
失败，再加白名单正则过滤转绿）。避免第一刀把两种未实现行为混在一个测试里。

**5. 与 turn_id / trace_id 的区别**：
- `request_id` 是**观测/链路维度**（一次 HTTP 请求）——连参数校验 400 被拦在 handler 外的
  请求都有它，而那些请求根本没有 `turn_id`；
- `turn_id` 是**业务数据维度**（一轮问答，落库 turns 主键、反馈关联）。
  所以 `turn_record` 只增 `request_id` 字段而非替代 `turn_id`，两条轴交叉分析；
- 微服务里的 OpenTelemetry `trace_id/span_id` 是跨服务调用链概念，单体服务里
  `request_id` 就是够用的轻量 trace id，不用为上它引入 OTel。

**6. 为什么 `uuid4().hex[:12]`（12 位 = 48 bit 随机空间，约 281 万亿）**：
`uuid4` 纯随机不泄露 MAC/时间（优于 uuid1），hex 纯 ASCII 无需转义；按生日悖论
N²/(2·2⁴⁸)，一万条日志内碰撞概率 ≈ 0.000018%，即使极偶然撞上也只是多捞出两行，
看时间戳即可分辨（它是排障线索不是金融主键），12 位视觉简洁与项目 `turn_id` 一致。

**7. 中间件与异常链的位置关系**：用户 `app.middleware` 位于 `ExceptionMiddleware`
**外层**——handler 抛的 `QuotaExceeded`、框架抛的校验错都被内层异常处理器先翻译成
正常 `Response` 交回中间件，所以中间件 `call_next` 后总能给它们加上响应头。
唯一例外是**没人注册的兜底异常**：它以异常形式穿过中间件（`call_next` 直接 raise，
`return response` 走不到），被最外圈 `ServerErrorMiddleware` 接住返回默认纯文本 500
（默认不带 `X-Request-Id` 头）——这也是给 `Exception` 注册统一兜底处理器的收益之一。

## 9. 错误处理：三条通道收敛成一种形状

**目标**：无论错误从哪来，客户端只见 `ErrorOut`（`{"error", "code", "request_id"}`）。
handler 里只写成功路径，错误用 `raise`，形状在 `errors.py` 一处统一产出。

**三条通道**（`server/errors.py`，2026-12-25 B1 落地）：

| 通道 | 来源 | 处理器职责 |
|---|---|---|
| `RequestValidationError` | pydantic 校验失败（框架默认 422） | 翻译 422→**400**（旧契约），从 `exc.errors()[0]` 的 `loc`/`msg` 拼 `error` |
| `starlette.exceptions.HTTPException` | 业务代码 raise + 框架自带 404/405 | 状态码原样透传，`code = f"http_{status}"` |
| `AppError`（业务异常基类） | 业务错误（额度/限速/…） | 读异常自带 `status_code`/`code`/`error` |

**机制**：

- 注册：`app.add_exception_handler(异常类型, handler)`（装饰器形式
  `@app.exception_handler(类型)` 等价；注意 `exception_handler()` 只收类型一个参数）。
- handler 签名 `(request: Request, exc: 异常类型) -> Response`；**必须返回
  `JSONResponse`**（异常通道不走 `response_model` 流水线，`content=` 收
  `model_dump()` 后的原生 dict——`json.dumps` 不认识 pydantic 对象）。
- 查找走 **MRO**（异常继承链从具体到笼统，就近命中）：注册父类
  `starlette.HTTPException` 可同时接住它自己和子类 `fastapi.HTTPException`
  （业务代码 raise 的是子类，框架 404 抛的是父类——注册子类会漏掉 404）；
  同理给 `AppError` 注册一个 handler，全家族子类自动覆盖。
- **没人注册的异常** → 外层 `ServerErrorMiddleware` → 裸文本 500（形状失控），
  所以处理器自身必须极简（曾踩坑：`code` 塞 int 触发 ValidationError → 500）。

**`AppError` 家族设计**（处理器一个、异常一族）：

```python
class AppError(Exception):
    status_code: int = 500          # 类属性：状态码
    code: str = "internal_error"    # 类属性：机器读的稳定标识
    def __init__(self, error: str): # 实例属性：人读的消息
        self.error = error
        super().__init__(error)
```

子类只需声明两个类属性（`class QuotaExceeded(AppError): status_code=429; code=...`）。
**子类的特殊差异做成数据不做分支**：如 `RateLimited` 多带 `retry_after`，通用
handler 里 `getattr(exc, "retry_after", None)` 有就带上；只有响应形状根本不同
时才给子类注册专属 handler（MRO 就近命中，自动优先于家族 handler）。

**`code` 取值规则**：框架级错误含义 = 状态码本身 → `http_<status>` 机械映射；
业务错误含义 > 状态码（429 可能是额度也可能是限速）→ 语义码
（`quota_exceeded` / `rate_limited`），新增 code 在 `errors.py` 集中登记。
字段命名（`error`=消息 / `code`=标识）是设计债，见
`architecture_notes.md` §5（契约锁死，将来 v2 考虑 RFC 9457）。

**验证方式**：三条 curl——空白问题（400 统一体）、乱路径（404 统一体）、
桩触发 `QuotaExceeded`（429 统一体）。**改完必须重启进程验证**
（uvicorn 无 `--reload` 时跑的是旧代码，磁盘对 ≠ 行为对）。

**非法 JSON 的归属：不在 handler 里接 `JSONDecodeError`**

aiohttp 是手动 `await request.json()`，所以要在 handler 内
`except json.JSONDecodeError`。FastAPI 声明 `body: AskIn` 后，JSON 解析发生在
**handler 执行之前**：解析失败抛 `RequestValidationError`（内部包着
`JSONDecodeError`）→ 直接进 `field_exception_handler`，handler 一行都不跑——
因此**也不会扣额度**，不用退款。

要对齐线上文案 `"无效的 JSON 格式"`：在 `field_exception_handler` 里看
`exc.errors()` 的 `type`——JSON 解析失败专门标为 `"json_invalid"`（区别于
`"missing"`、`"string_too_short"` 等字段校验失败）。第一条 `type` 是
`json_invalid` 时直接返回 `error="无效的 JSON 格式"`（状态码 400），否则再拼
字段错误详情；这样顺带也能把「问题不能为空」等旧文案逐条对齐。

例外：handler **手动解析原始 body** 时才需要自己接 `JSONDecodeError`——
如 `POST /api/hit`（前端为避开 CORS 预检发 `text/plain`，handler 需
`json.loads(await request.body())` 后再用模型校验）。

**裸 raise 的三种抛法对比，及「抛给谁接」的前提**

```python
except Exception:
    quota_service.refund()
    raise                        # ① 裸 raise：只准在 except 内，抛原异常，保留原始堆栈
    # raise e                    # ② 抛变量 e：堆栈末尾多叠一行 raise 位置
    # raise AppError("...") from e  # ③ 换新异常但用 from e 链住原异常（__cause__ 可追溯）
```

**裸 raise 只负责「原样交出去」，最终输出什么形状取决于注册了哪些处理器**。
若 `errors.py` 只注册了 `StarletteHTTPException`、`RequestValidationError`、
`AppError` 三个 handler（沙箱现状），普通 `RuntimeError`/网络异常裸 raise 后
**不属于这三类任何一个 → 落到 FastAPI 默认纯文本 `Internal Server Error` 500**
（形状失控，前端拿它当回答渲染就是一行英文）。

两种解法：
- handler 内直接 `raise AppError("处理请求时出错") from e`——变 AppError，
  进 `custom_exception_handler` 输出 `ErrorOut`（文案与线上 `api_server.py:836` 一致）；
- 或在 `errors.py` 再注册一个 `Exception` 兜底处理器（返回 500 `ErrorOut` +
  `logger.exception` 记堆栈），handler 内就能放心裸 `raise`。后者一劳永逸：
  以后新路由漏掉的异常也自动是统一形状（MRO 保证 AppError/HTTPException 仍优先命中各自的处理器）。
- 改完**重启 uvicorn 再验证**（实测踩过：磁盘已改 `RateLimited`，未重启进程
  返回的 429 `code` 仍是旧的 `"quota_exceeded"`）。

#### §9-A 异常处理器里不能用 `Depends` 注入——要抽普通函数

异常处理器的调用由 Starlette 的 `ExceptionMiddleware` / `ServerErrorMiddleware` 在捕获异常后
**直接调用 `await handler(request, exc)`**——只传 `(request, exc)` 两个参数，**不经过 FastAPI 的
`solve_dependencies`（依赖注入容器只在路由 handler 的参数解析阶段运行）**。同理中间件
`(request, call_next)`、后台任务也不能靠 `Depends` 自动注入。

因此若在异常处理器签名写 `rid: str = Depends(get_x)`，FastAPI 不会替你解析，只会把默认值
`Depends(...)` **参数对象本身**塞进 `rid`（拿到的是一个 `Depends` 实例而不是字符串）。

正确做法：抽**普通辅助函数**显式调用（参数要什么自己传，不依赖注入框架）：

```python
def error_response(request: Request, status_code: int, error: str, code: str) -> JSONResponse:
    rid = getattr(request.state, "request_id", None)
    headers = {"X-Request-Id": rid} if rid else {}
    body = ErrorOut(error=error, code=code, request_id=rid)
    return JSONResponse(status_code=status_code, content=body.model_dump(), headers=headers)
# 四个异常处理器各自一行 return error_response(...) —— 统一后内层/外层都显式带 X-Request-Id，
# 内层即使与中间件重复写同一个 header 也是幂等无害（赋的是同一个值）。
```

#### §9-B `response_model` vs `responses={...}` vs 手动返回 `JSONResponse`

三个东西分属两条完全独立的通道，不要混：

- **运行时的 `JSONResponse` 直通**：handler 或异常处理器一旦直接返回 `Response` 对象（含子类
  `JSONResponse`），FastAPI **原样发送，跳过 `response_model` 校验/过滤/序列化流水线**——
  所以 `response_model=AskOut` 只管成功路径的返回值，异常处理器手动 JSONResponse 不受它管。
- **`responses={500: {"model": ErrorOut}}` 是纯文档声明（OpenAPI）**：FastAPI 运行时**不会**拿它
  校验你返回的 `JSONResponse`；唯一「感知到」它的消费者是 **`/openapi.json` 和 `/docs`（Swagger UI）**
  （以及用 OpenAPI 生成 TS 类型/客户端代码的工具）——在文档里展示「500 响应体 schema 是 ErrorOut」。
- **为什么手动返回 JSONResponse 反而更需要写 `responses={}`**：正因为手动 JSONResponse 绕过了
  流水线，框架无法从返回值推断出「500 时返回什么结构」，只能靠你在 `responses={}` 里明确告诉文档。

#### §9-C 内层 `ExceptionMiddleware` vs 外层 `ServerErrorMiddleware`（两类异常处理器的完全图解）

以 A1 中「为什么前三个 handler 不写 headers 也带响应头，而 `unhandled_exception_handler` 必须自带 headers」为例，把底层机制一次讲透。

**1. Starlette 中间件栈的真实组装顺序**（本机源码 `starlette/applications.py:74-82`）：

```python
middleware = [
    Middleware(ServerErrorMiddleware, handler=error_handler, ...),   # 列表第 0 个 → 最外层！
    # (可选 body limit middleware)
    *self.user_middleware,                                           # 你的 @app.middleware("http") 在这
    Middleware(ExceptionMiddleware, handlers=exception_handlers, ...),# 列表最后 → 紧贴路由最内层！
]
app = self.router
for cls, ... in reversed(middleware):   # 从列表末尾往外包 → 越靠左越在外圈
    app = cls(app, ...)
```

得到洋葱由内到外方向：

```
客户端 → ServerErrorMiddleware → 用户中间件（request_id_middleware 在这）→ ExceptionMiddleware → 路由/pydantic/handler
```

**2. 异常如何被分到两层（靠注册时拆表 + 内层查不到 Exception）**

Starlette 注册表 `self.exception_handlers` 在打包时拆成两份（`applications.py:67-72`）：

| 注册项 | 放进哪张表 | 谁调用它 |
|---|---|---|
| **`Exception`（精确基类）或状态码 `500`**（`if key in (500, Exception)`） | `error_handler`（单槽位变量） | 外层 `ServerErrorMiddleware` |
| **其余一切**：`HTTPException`/`StarletteHTTPException`（含框架 404）、`RequestValidationError`（校验）、`AppError` 及子类 `QuotaExceeded`/`RateLimited`、`TimeoutError`（是子类但不等于 `Exception`） | `exception_handlers` dict | 内层 `ExceptionMiddleware` |

关键推论：**内层 `exception_handlers` 表里根本没有 `Exception` 键**——所以未捕获的 `RuntimeError` 在内层即使沿 MRO 往上找到顶也匹配不到处理器，内层只能放弃并向外 `raise`。

内层匹配规则（`_exception_handler.py`）：先精确匹配 `type(exc)`，再沿 MRO 找最近父类（所以注册 `AppError` 自动覆盖全部子类；注册 `StarletteHTTPException` 同时覆盖 `fastapi.HTTPException` 与框架 404）。

**3. 两条执行轨迹逐帧对比**

**路径 A：内层异常（如 `QuotaExceeded` 429 / 校验错 400 / 超时 `TimeoutError` 504）**

```
1. handler / 依赖 抛异常
2. 立刻被【内层 ExceptionMiddleware】接住——异常根本还没飞出内层！
3. 内层调用你的 xxx_handler(request, exc) → 返回一个 JSONResponse 对象
4. ExceptionMiddleware 像普通 handler 一样把这个 Response 对象「正常发出/返回」
   → 穿过用户中间件（request_id 中间件的 call_next 拿到 Response，后半段正常执行）
   → request_id 中间件执行 response.headers["X-Request-Id"] = rid 并 return
5. 客户端收到响应。全程没有任何未处理异常往外抛，中间件后半段一定跑得到。
```
⇒ 内层 handler **不写 headers 也会有 `X-Request-Id` 响应头**（由中间件补）；body 里的 `request_id` 由 `getattr(request.state, ...)` 读取（中间件前半段已写入）。

**路径 B：外层异常（未注册的 `RuntimeError` 等未捕获异常）**

```
1. handler / Depends 解析阶段抛 RuntimeError
2. 内层 ExceptionMiddleware 查表：没有精确类，MRO 链上也没有（表内无 Exception）→ 直接 raise！
3. 异常向上穿过 request_id 中间件：await call_next(request) 这一行【直接 raise 异常】
   → 中间件后半段（response.headers[...] = rid 与 return response）被整段跳过！
4. 落到最外层 ServerErrorMiddleware（它包在你的中间件外面）的 except Exception 里：
   ① 调用你的 Exception 兜底 handler(request, exc) → 拿到 JSONResponse
   ② 如果响应还没开始发送（if not response_started）→ 直接把这个 Response 发给客户端
      ——它是外壳，它发的响应直接往外递给客户端，【不会逆流回来穿一遍你的中间件】！
   ③ 然后【故意再次 raise exc】（源码注释："We always continue to raise the exception.
      This allows servers to log the error, or allows test clients to optionally raise..."）
      → 真实 HTTP 客户端在②里早已收完响应不受影响；uvicorn 接住③记服务器日志；
        TestClient 只在 raise_server_exceptions=False 时吞掉③把②的结果交给你。
```
⇒ 外层 handler 的 **body 里 `request_id` 照样有值**，因为 `request.state` 存在共享的 `scope["state"]` 里——中间件**前半段**写入的值不会因为后半段没跑而消失（`Request` 只是 `scope` 的包装）；但**响应头**如果外层 handler 自己不写 `headers`，就没人补了（中间件后半段已被跳过，而中间件又在它内层）。

**4. 为什么 A1 抽统一 `error_response` 函数后两边都对**

统一让 `error_response` 显式在 `JSONResponse(headers={"X-Request-Id": rid})` 里带响应头：

| | 路径 A（内层 handler） | 路径 B（外层 handler） |
|---|---|---|
| 自带 `X-Request-Id` 头的作用 | 与随后中间件再赋一次**同一个 `rid`**，幂等重复赋值，无副作用 | **救命的**：中间件后半段不会跑，就靠这行让响应有头 |
| `ErrorOut.request_id` 来源 | `request.state`（中间件前半段已写） | 同一个 `request.state`（仍在） |

所以统一抽取后，五个错误响应都满足「body 与响应头带同一个 `request_id`」且代码完全对称。

**5. 附：`response_started` 保护（对流式很重要，提前知情）**

内层 `_exception_handler.py` 和外层 `errors.py` 都有同一个保护：一旦响应头/流已经开始发给客户端（`response_started=True`，如 SSE 推到一半才出错），**不能再替换响应体重新发 JSON**（否则一个流里前半截是 SSE、后半截拼个 JSON 数据就毁了）——只能原样把异常抛出结束连接。这也是流式错误在连上之后必须走 `data: {"type":"error"}` 事件而不能靠异常处理器回 JSON 的底层原因。

## 10. Lifespan：应用的装配与拆解

```mermaid
timeline
    title lifespan 时间线：一个进程的一生
    启动阶段 yield 之前 : load_config : DailyQuota / 限速器 : app_version / start_time : create_task 后台任务
    yield : 监听端口 : 接收并处理请求
    关闭阶段 yield 之后 : 停止接新请求 : 等在途请求结束 : cancel 并 await 后台任务 : 落盘/关连接
```


**是什么**：FastAPI 的启动/关停钩子，一个 `asynccontextmanager`（从
`contextlib` import，别用 `fastapi.concurrency` 的内部垫片）挂给
`FastAPI(lifespan=...)`。`yield` 之前 = 启动（接请求前），`yield` 之后 =
关停（SIGTERM 后、进程退出前）。底层是 ASGI 的 lifespan 协议：uvicorn 等
启动阶段跑完才监听端口，退出时先停接新请求再跑清理。
（对应 aiohttp 的 `on_startup` / `on_cleanup`；旧的 `@app.on_event` 已废弃。）

**放哪：跟着组合根走，分两档**。

- 沙箱/小应用：就放 `main.py`，挨着 `FastAPI(lifespan=lifespan)`——
  装配了什么一眼可见。
- 要写 handler 测试 / app 长大：搬 `server/app.py` 并包 **`create_app()`
  工厂**，`main.py` 退成薄入口（`app = create_app()` + `uvicorn.run`）。
  工厂的必要性：测试每个用例要一个干净 app 实例（自己的 quota、tmp 目录），
  模块级 `app = FastAPI(...)` 是全局单例，用例间互相污染。阶段 0 方案的
  `gg_api/app.py: create_app()` 是同一个收敛点。

**本项目装配清单**（对照 `api_server.py`，顺序即依赖图）：

```
① config        load_config()                    一切配置的源头，最前
② quota         DailyQuota(path, limit)          依赖 ①
③ rate_limiter  RateLimiter(...)                 单 IP 限速
④ app_version   app_version(root, config.get("version"))
⑤ start_time    time.time()                      uptime 的基准
⑥ session store init_session_store(...)          SQLite 会话库
⑦ 后台任务      create_task(cleanup_loop / metrics_loop)
```

每个 `app.state.X` 在 `deps.py` 有一个对应的 `get_X` 叶子函数递出去——
**装配表和依赖表一一对应**（见 §13）。

**关闭阶段与 api.sh 优雅退出是同一根链条**：

```
api.sh 发 SIGTERM → uvicorn 停止接新请求 → 等在途请求跑完
→ 跑 lifespan yield 之后的清理 → 进程退出
```

`api.sh` 的 `wait_exit` 轮询（等在途 SSE 跑完再 kill -9）等的就是这条链。
清理阶段该做的：取消后台任务并 **await 它真正结束**（光 cancel 不等，
任务可能写到一半被进程带走）、状态落盘、关连接。清理要**容忍启动只跑了
一半**（装配中途抛异常时后面的资源不存在，getattr/try 防御）。

**启动阶段的两条性质**：

- **fail fast**：装配任一步抛异常 → uvicorn 不开始监听。配置错了宁可
  起不来；也是 `/readyz` 探针成立的前提（活着 = 装配全通过）。
- **启动别做无限等待**：重活（向量库预热）要么带超时要么挪后台 task，
  装配卡着部署健康检查会判失败。
- **重资源预热**：向量库 lru_cache 惰性加载会让首个请求白等，可在 lifespan
  主动触发，把冷启动挪到部署时刻。

**测试**：工厂化之后 `httpx.AsyncClient(transport=ASGITransport(
app=create_app()))` + `LifespanManager` 驱动 lifespan；换依赖用
`app.dependency_overrides[get_quota] = ...`——现在 `conftest.py` 那套
monkeypatch 目录隔离，届时变成工厂参数或 override，用例间天然隔离。

**注意点**：`yield` 恰好一次。

## 11. 响应模型照契约建模的三个判断（StatusOut 实例）

以 `GET /api/status`（`api_server.py:1032`）建模为例，三个反复用到的判断：

1. **嵌套对象就建嵌套模型，别用 `str`/`dict` 糊**。旧响应里
   `quota` 是 `{"date","used","limit","remaining"}` 的固定对象且恒出现
   → 建 `QuotaOut` 复用（`AskOut.quota` 也是它，schema 单一来源）。
   写 `quota: str` 是看错形状，写 `quota: dict` 是放弃校验和文档。
2. **`| None` 该不该加：看旧 handler 有没有「不返回它」的分支**。
   `StatusOut` 只有一条成功路径，`uptime`/`quota` 无条件出现 → 都不可选；
   `AskOut` 的 `turn_id` 等在 429/错误分支确实没有 → 可选。声明成可选 =
   告诉前端「可能不来」，契约无故变松。
3. **默认值在 import 时固化，且只算一次**。`version: str = APP_VERSION`
   的默认值在类定义时定型——这恰好与旧行为一致（旧代码也是模块加载时
   跑一次 `_app_version()` 缓存住，因为内部是 subprocess，不能每请求调）。
   要避开的只有：默认值留 `"V?"` 这类占位上线；以及 handler 里每请求
   重新调 `_app_version()`（每次 fork 一个 git 进程）。
   恒为固定值的字段（`status` 恒 `"ok"`）可用 `Literal["ok"] = "ok"`，
   更贴近事实还白捡文档。

## 12. 搬函数时的依赖检查（游离变量清单）+ 组合根

**问题**：把函数从 `api_server.py` 抠进 `server/services/`，原来同文件的
模块级全局（`config`）变成悬空引用——Python 不在 import 时报错，要等
运行到那一行（往往是兜底分支，平时走不到）才 `NameError`。
「能 import 成功」≠「依赖齐了」。

**检查动作**（搬任何函数前）：扫函数体，列出所有「没在里面定义、也不是
import 进来」的名字（游离变量），每个只有三条路：

1. 变成**参数**——值来自运行期、测试要替换的选这条（`_app_version` 的
   `config` → `fallback: str | None` 参数；顺带 `project_root` 也参数化，
   否则 `Path(__file__).parent` 随文件搬家算错位置）；
2. 变成**常量**跟着函数走（文案模板这类）；
3. 极少数才保留为新模块自己的全局。

**这就是依赖注入最朴素的样子**：函数需要什么从参数收，依赖关系写在签名上
一眼可见，测试不用 mock 全局。配合 §10 的组合根模式——lifespan 统一
装配（load config → 建 DailyQuota → 算 app_version → 挂 `app.state`），
下层模块（schemas/services）全是纯声明 + 纯函数，import 零副作用。

**什么进 `app.state`，什么是纯常量**（判断标准：是不是应用实例拥有的、
活的、测试要换的东西）：

| | 进 lifespan / `app.state` | 模块级常量即可 |
|---|---|---|
| 例子 | `DailyQuota`（有锁有状态）、`start_time`、`app_version`（避免 import 时跑 subprocess + 测试可盖） | 文案模板、路由前缀这类永不替换、无获取成本的值 |

## 13. Depends 与 deps.py：框架级的依赖注入

§12 讲的是函数级 DI（参数化）；FastAPI 还有框架级的一套：`Depends`。

**`request.app`：应用实例是随请求流过来的数据，不是 import 来的**。
ASGI 的 `scope` 字典里 Starlette 塞了 `scope["app"]`，`request.app` 只是
快捷方式。所以 `request.app.state.quota` 这条链路（lifespan 造 → app.state
存 → request 带着 app → handler 取）每一环都是参数/属性传递，没有一环靠
「import 某模块的全局」——耦合从模块引用关系变成数据流。这正是旧 aiohttp
代码里 `monkeypatch.setattr(api_server, "quota", ...)` 那套可以被
`app.dependency_overrides` 取代的原因。（Flask 的 `current_app` 同思想。）

**`deps.py`：FastAPI 与 services 之间的翻译官**。依赖函数集中放
`server/deps.py`（社区惯例，与 schemas/errors 平级），import 方向
`main → routers → deps → services` 单向无环。它是唯一「既懂 Request 又懂
DailyQuota」的层；也因为 `app.state` 是动态属性袋、IDE 跳转到这里就断，
deps.py 同时充当**依赖关系的登记处**（查「谁在用 quota」= 搜 `get_quota`）。

**两层依赖**：

```python
# 叶子：一件事一个函数，是 lifespan(app.state) 与 Depends 之间的桥
def get_quota(request: Request) -> DailyQuota:
    return request.app.state.quota

# 组合：Depends 套 Depends（子依赖），FastAPI 解树且同请求内缓存——
# 多处依赖 get_quota 也只跑一次
def get_ctx(request: Request,
            quota: DailyQuota = Depends(get_quota),
            ip: str = Depends(get_client_ip)) -> RequestContext: ...
```

买的东西：测试可换（`dependency_overrides`，不用 monkeypatch 模块全局）、
签名即文档、19 个端点复用。闸门逻辑（限速 check 不过 `raise RateLimited`）
放依赖层，错误直接进 §9 的错误通道，handler 只剩成功路径。

**lifespan 与 Depends 是上下游不是二选一**：lifespan 负责「造」，
Depends 负责「递」；叶子依赖不去 app.state 捞，就没有第二处知道
app.state 的存在，以后改装配方式只动叶子函数。

### 实例：/api/status 的过渡形态 vs 最终形态

过渡形态（迁移中途可接受）：handler 声明 `request: Request`，自己掏
`app.state`——FastAPI 见到 `Request` 标注会直接注入请求对象
（§2 注入表的隐藏一行：`Request`/`Response`/`WebSocket` 是框架对象，
不是请求数据）。

```python
# 过渡：handler 自己知道 app.state
async def handle_status(request: Request) -> StatusOut:
    state = request.app.state
    return StatusOut(status="ok", version=state.version,
                     uptime=round(time.time() - state.start_time, 1),
                     quota=QuotaOut(**state.quota.status()))
```

最终形态：handler 完全不碰 `app.state`，签名即**完整依赖清单**——
读者不进函数体就知道它需要额度、版本号、启动时间：

```python
# deps.py：补齐三个叶子
def get_app_version(request: Request) -> str: return request.app.state.version
def get_start_time(request: Request) -> float: return request.app.state.start_time

# routers/status.py
async def handle_status(
    quota: DailyQuota = Depends(get_quota),
    version: str = Depends(get_app_version),
    start_time: float = Depends(get_start_time),
) -> StatusOut:
    return StatusOut(status="ok", version=version,
                     uptime=round(time.time() - start_time, 1),
                     quota=QuotaOut(**quota.status()))
```

两种形态的能力对比（deps 的价值一目了然）：

| | handler 里掏 `request.app.state` | `Depends(get_X)` |
|---|---|---|
| 知道 `app.state` 的地方 | 每个 handler 各知道一次 | 只有 deps.py |
| 测试换依赖 | 得构造整个 app.state | `dependency_overrides[get_quota] = lambda: fake` 一行 |
| handler 签名 | 看不出它要什么 | 依赖清单写在签名上 |
| 装配方式变了（如 quota 换 Redis） | 改所有 handler | 只改 `get_quota` 一行 |

**验收标准**：迁移收尾时全仓库搜 `app.state`，命中应只在
`deps.py`（取）和 `main.py`/`app.py`（装）里。

附构造惯用法：`QuotaOut(**quota.status())`——status() 的 dict 键与模型字段
一一对应，`**` 解包直接当关键字参数；等价写法 `QuotaOut.model_validate(...)`，
pydantic 默认忽略多余键。

### 图示：关系与依赖注入的变化

**① 用 Depends 之前：模块全局耦合（旧 aiohttp 形态）**

handler 直接够到模块全局，测试只能改模块属性本身——谁 import 了这个全局、
谁改了这个全局，全靠记。

```mermaid
flowchart LR
    G["api_server 模块全局 quota"] -->|"直接引用"| H1["handle_ask"]
    G -->|"直接引用"| H2["handle_status"]
    G -->|"直接引用"| H3["handle_quota"]
    T["测试 monkeypatch"] -.->|"强行改写全局变量"| G
```

**② 用 Depends 之后：装与取分离，数据沿链流动**

不再有人 import 全局。`app.state` 只有两头碰：lifespan 往里装，deps.py
往里取。中间全靠参数与 `Depends` 传递，测试从「改全局」换成「换函数」。

```mermaid
flowchart LR
    subgraph L["组合根（main.py / lifespan）"]
        LS["load_config"] --> Q["new DailyQuota"]
        LS --> V["app_version / start_time"]
    end
    subgraph S["app.state（属性袋）"]
        SQ["app.state.quota"]
        SV["app.state.version"]
        SS["app.state.start_time"]
    end
    subgraph D["deps.py（唯一取用层）"]
        GQ["get_quota()"]
        GV["get_version()"]
        GS["get_start_time()"]
    end
    subgraph R["routers/（纯业务）"]
        H["handle_status(quota, version, start_time)"]
    end
    Q --> SQ
    V --> SV
    V --> SS
    SQ --> GQ
    SV --> GV
    SS --> GS
    GQ -->|"Depends 注入"| H
    GV -->|"Depends 注入"| H
    GS -->|"Depends 注入"| H
    T["测试 dependency_overrides"] -.->|"替换叶子函数"| GQ
```

**③ 子依赖与缓存：FastAPI 解一棵树**

组合依赖（如 `get_ctx`）再依赖叶子依赖时，FastAPI 按图求解；同一请求内
被依赖多次也只跑一次，并且某分支抛异常时 handler 根本不执行。

```mermaid
flowchart TD
    H["handle_ask"] --> C["Depends(get_ctx)"]
    H --> B["body: AskIn（请求体）"]
    C --> GQ["Depends(get_quota)"]
    C --> IP["Depends(get_client_ip)"]
    C --> RL{"限速检查通过？"}
    RL -->|"否 → raise RateLimited"| E["errors.py 统一 429"]
    RL -->|"是"| OK["返回 RequestContext"]
    GQ --> S1["request.app.state.quota"]
    IP --> S2["request.client.host / XFF"]
```

**④ 文件与 import 方向：单向无环**

```mermaid
flowchart LR
    M["main.py（装）"] --> R["routers/（用）"]
    R --> D["deps.py（递）"]
    D --> SV["services/（实现）"]
    R --> SC["schemas.py（契约）"]
    R --> ER["errors.py（异常）"]
    D --> ER
```

### 迁移清洁度清单（沙箱复盘，2026-12-25）

- 建了新模型记得回头换旧字段：`QuotaOut` 建成后 `AskOut.quota: dict` 要换成它，
  schema 单一来源才闭环；
- 临时持久化路径（`project_root / "./quota_file"`）注意别落在未 gitignore 的
  位置，否则 `git status` 长期挂着一个运行产物文件——线上 `data/quota.json`
  已被忽略，沙箱指到 `data/` 或 `/tmp`；
- `git describe --dirty` 的 `-dirty` 后缀 = 工作区有未提交改动，可用来直观
  验证「代码还没提交」；
- 搬文件后清理未使用的 import 和抄来的注释（如 status.py 里的
  「一组装ask相关的路由」）。

### FastAPI 里的上下文管理器：`yield` 依赖、`AsyncExitStack` 与 `scope`

**FastAPI 用上下文管理器的三个位置**：① `lifespan`（包住整个应用生命周期，`async with` 一次）；
② **`yield` 依赖**（业务层最主要形态）；③ 框架内部的路由/响应流封装（用 `AsyncExitStack` 自动管理）。

#### `yield` 依赖：裸函数带 yield 直接给 `Depends`

```python
async def get_resource(...):
    res = await open_resource()      # yield 前：建立资源
    try:
        yield res                    # 交给 handler 参数的值（不用手动加 @asynccontextmanager）
    finally:
        await res.close()            # 收尾清理
# handler 中：res = Depends(get_resource)
```

- **不需要手动加装饰器**：源码 `dependencies/utils.py:_solve_generator` 检查返回值，若已是
  context manager 直接用，否则自动包 `asynccontextmanager()`（异步生成器）或
  `contextmanager()`（同步生成器）；同步 yield 依赖还会用 `contextmanager_in_threadpool`
  放到线程池跑，防阻塞事件循环。
- **驱动底层是 `AsyncExitStack`**：本请求所有 `yield` 依赖按进入顺序压栈，退出时逆序依次 `__aexit__`。

#### `scope` 与清理时机的精确事实（本机 FastAPI 0.168.4 源码核实）

`Depends` 签名支持 `scope: Literal["function", "request", "lifespan"] | None = None`。
`fastapi/routing.py:161-165` 骨架：

```python
async with AsyncExitStack() as request_stack:
    async with AsyncExitStack() as function_stack:
        response = await f(request)                 # 解析依赖 + handler
    # 出 function_stack：scope="function" 的清理在这里（handler 后、发响应前）
    await response(scope, receive, send)            # 真正向客户端发送响应体（含 SSE 流推完）
# 出 request_stack：默认（scope=None/request）的清理在这里（响应发送完之后）
```

| scope | `yield` 后清理时机 | 对 SSE 流式响应的含义 |
|---|---|---|
| `request`（默认，utils.py:839-841） | 响应发送完后 | **SSE 流推完后才清理** |
| `function` | handler 返回后、发响应前 | **handler 刚返回 StreamingResponse 对象就清理——流还没开始推！** |

约束（utils.py:436-443）：**长命（request）不能依赖短命先退（function）**——先退栈里的资源
在外层依赖收尾时已被关闭。

#### `yield` 依赖三条铁规矩（源码实证）

1. **校验 400 时依赖照样跑**：`solve_dependencies` 同时解析依赖与 body 参数，错误收进 `errors`
   最后统一判——所以 `Depends` 入口已执行，**不能用 yield 依赖直接做扣费 `consume()`**
   （400 请求也会先扣，得识别状态码再退款，别扭易漏）。
2. **依赖里 `except` 不能静默吞异常**：handler 异常被 throw 回 `yield` 行后，若 `except Exception: pass`
   不 re-raise，FastAPI 会专门抛 `FastAPIError("Response not awaited...")`（routing.py:170-175）。
   官方合法写法只有 `try/finally` 或在 `except` 处理后再 `raise`。
3. **默认 request 清理在响应发出后**：适合「慢慢关连接」，但**不适合计费结算**——前端先拿到
   旧快照响应、后端才退款结算。handler 内 `async with` 在 return 前结算，能保证响应里
   `AskOut.quota` 就是结算后的最终数字。

#### 计费上下文管理器（最终定名 `quota_billing`）为何选 handler/生成器内部的 `async with`

> 命名记录：草稿名 `paid_turn` 弃用——① `paid`（已付款）是完成态，与实际「先预扣、退出才结算」
> 不符；② `turn` 与业务已有的 `turn_id` / `turns` 表（落库问答记录）撞概念，易让人以为包含写库。
> 定名 **`quota_billing`**（额度计费，只管钱不管落库），yield 句柄变量名 `bill`（含最终
> `bill.quota_status` 快照）；`NON_LLM_ROUTES` 定义在 `server/services/quota_billing.py` 单源维护。
> 结算用 `try: yield bill` + 紧邻 `completed = True` + `finally`（不写 except）——
> 异常/CancelledError 从 yield 抛出会跳过 `completed = True` 直接进 `finally`，`not completed`
> 即捕获一切非正常退出（含 BaseException 取消），原异常自然继续抛出不需手动重抛。
> consume/超额 raise 放在 `try` 之前，保证超限拒绝时不进 `finally`、不多调 `refund()`。

**yield 句柄 `bill` 的载体怎么选**（三选一，要求 `bill.quota_status` 可被 finally 重新赋值）：

| | `types.SimpleNamespace` | `namedtuple` | `@dataclass` |
|---|---|---|---|
| 本质 | 普通对象，属性存 `__dict__`（类似 `self.__dict__.update(**kw)`） | 元组 `tuple` 子类 | 装饰器自动产 `__init__`/`__repr__` 的普通类 |
| 属性访问 / 下标 / 解包 | 仅 `obj.a` | `obj.a`、`obj[0]`、`a, b = obj` 都可 | `obj.a` |
| **属性事后可改** | 可 | **不可**（元组不可变，`obj.a=...` 抛 AttributeError） | 默认可改（`frozen=True` 则不可改） |
| 字段声明/类型提示 | 无，任意塞键（拼错属性名不报错会新建） | 固定字段 | 显式类型标注，IDE 补全/静态检查最友好 |

结论：**需要后面重新赋值 `bill.quota_status = ...` 时不能用 `namedtuple`**；
`SimpleNamespace` 适合临时内部句柄，`@dataclass class QuotaBill: quota_status: dict`
适合想长期演进（加方法/字段）时。另外 `async with ... as bill` 后变量在函数作用域仍有效
（PEP 343 / 语言参考 §8.5 等价于 `try` 内普通赋值，不建块级作用域），出块后直接用
`bill.quota_status` 即最终快照（完整依据见 `concurrency_notes.md` §2-E）。

#### `quota_billing` 落地结构与 handler 重构复盘（2026-12-30，30 passed 基线）

最终实现落在 `server/services/quota_billing.py`，`test_quota_billing.py` 7 条纯单测全绿；
接入 `handle_ask` 后全目录 **30 passed** 且原有 `test_ask.py` 断言未改——达成「重构不改旧契约测试」。

**重构分三层职责**：

| 层 | 管什么 | 具体代码 |
|---|---|---|
| `quota_billing` | 只入扣、按结果结算退（异常/取消也退） | `try/yield` 前 `consume` + 超额 raise；`finally` 里 `if not completed or route in NON_LLM_ROUTES: bill.quota_status = quota_service.refund()` |
| handler（方案 A，当前采用） | 只把底层异常换成 HTTP 类型，**不写 refund** | `try: await wait_for(...)` `except TimeoutError: raise HTTPException(504, ...)` `except Exception as e: raise AppError("处理请求时出错") from e` |
| `errors.py` 处理器 | 接住 HTTPException / AppError 输出 ErrorOut JSON | `http_exception_handler` / `custom_exception_handler` |

接力时序：`TimeoutError` → handler 换成 `HTTPException(504)` 再抛 → 飞出 `async with` 触发
`finally`（`completed=False`）退款 → 继续飞到 `ExceptionMiddleware` 输出 504 JSON。
后续可迁**方案 B（handler 零 try/except，已于同日落地验证 HTTP 行为正确）**：删两处 except
让异常直接飞——配 `errors.py` 注册 `TimeoutError` 处理器（返回 504、`code="http_504"`）+
已有的 `Exception` 兜底（返回 500、`error="处理请求时出错"`、`code="internal_error"`，
与旧 except AppError 输出逐字一致），handler 只剩纯成功路径。`errors.py` 的
`time_out_exception_handler` 里可顺带用 `logger.exception`/`logger.warning` 记超时日志。
注意分流差异：`starlette/applications.py:68` 用 `if key in (500, Exception):` 精确分流——
`TimeoutError`（子类不等于 `Exception`）进**内层 `ExceptionMiddleware`**（不二次 raise），
`Exception` 本体才进**外层 `ServerErrorMiddleware`**（发完响应二次 raise，见 pytest_notes §13）。
因此 handler 零 try/except 后 HTTP 层输出完全正确，pytest 里只有 `client` fixture 需要
`TestClient(app, raise_server_exceptions=False)` 才能按客户端视角断言那条 `Exception` 兜底 500。

**排查时的 `curl` 纪律：用 `curl -sS` 不用 `curl -s`**。`-s` 会把连接拒绝错误也静默吞掉——
进程没启动（未监听 8000 端口）时屏幕完全空白，极易误判成「接口返回奇怪」。`-sS` 关掉进度条
但保留 `curl: (7) Failed to connect...` 错误提示，一眼区分「服务没起」和「业务返回不对」。
排查顺序先 `ps aux | grep server.main` / `curl 127.0.0.1:8000/api/status` 确认进程活着。

**三个踩坑教训（都很典型）**：

1. **替换重构忘删旧路径 → 双扣费**：接入 `quota_billing` 时漏删 handler 里旧的
   `quota_service.consume()`（和重复的第二处 `limiter.record`），curl 实测 `used` 每次 +2。
   铁律：新组件接管旧职责时，**先确认旧代码路径彻底移除**。
2. **`except: pass` 吞异常的连锁灾难**：`quota_billing` 内写裸 `except: pass` 后——
   ① 连 `CancelledError` 都被截留；② 块内异常被吞 → 生成器正常结束 → `__aexit__` 判为
   「异常已抑制」返回 True → handler 误以为成功继续走 `return AskOut(answer=answer)`，
   而 `answer` 未赋值 → **`UnboundLocalError`**。
   正确结构永远用 `try/finally` 不写 `except`（让异常自然穿透，`finally` 自动结算）。
3. **`finally` 条件写反（只退成功菜单轮、异常不退）**：条件必须是
   `not completed or route in NON_LLM_ROUTES`，不是 `if completed:` 里再判 route。

**重构工作流纪律**：本次「组件自身测试还没绿 + 同时换进 handler」导致 12 条测试一起红，
责任难分。安全网真正生效的节奏是：① 先把新组件单测改绿 → ② 再把 handler 换进去跑旧测试
保持全绿——**每一步只让一个小范围变红、再亲手转绿**。另对照 Fowler《重构》术语：
霰弹式修改（Shotgun Surgery：一个规则改多处 → 往内聚抽组件治，如 `quota_billing`）vs
发散式变化（Divergent Change：一个文件被多种理由改 → 按职责拆模块治，如拆 routers/services）。

- **入口计费时机**：进 handler 后才进 `async with`——pydantic 校验 400 根本不进块，零扣零退；
- **非流式结算时机**：return 前结算完，响应里的额度快照就是最终值；
- **流式结算时机**：**必须写在 SSE 生成器函数内部包住真正的 `async for` 循环**（若只写在创建
  `StreamingResponse` 的外层 handler 函数体里，handler return 即结算、流还没推！）；
- **解耦**：纯 Python 语法块，不依赖 FastAPI 注入容器，普通单测/脚本直接 `async with` 可用；
- 补充对比中间件做 paid_turn 的三错位（路由/校验外先扣、看不到业务 meta 只能猜响应字符串、
  SSE `call_next` 返回时流尚未推）——结论：**包「业务执行块」用上下文管理器，包「HTTP 请求」用中间件**。

## 14. 反代后的客户端 IP：`_client_ip` 的信任模型

### 为什么这 5 行看着简单实则关键

`ip` 喂给 `RateLimiter`（单 IP 20 次/分、600 次/天）。摆在面前的两难：

- **全用 TCP 对端 IP（`request.remote`）**：服务架在 Caddy 后面
  （`reverse_proxy localhost:8765`），所有请求的 `remote` 都是 `127.0.0.1`——
  全站用户共用一个限速名额，一人刷 20 次全网 429；
- **无条件信 `X-Forwarded-For`（XFF）头**：XFF 只是普通 HTTP 头，任何人 curl
  都能伪造，每换一个假 IP 换一份限速额度，限速形同虚设。

折中：**信任起点是 TCP 连接（对端是谁），不是 HTTP 头**——只对白名单内的
代理采信它传来的 XFF。

### 逐行拆解

```python
def _client_ip(request) -> str:                      # api_server.py:178
    remote = request.remote or "unknown"             # ① TCP 对端 IP（三次握手决定，伪造不了）
    if remote not in config["trusted_proxies"]:       # ② 白名单 = ["127.0.0.1", "::1"]
        return remote                                #    非可信对端：无视它带的 XFF
    forwarded = request.headers.get("X-Forwarded-For", "")  # ③
    client = forwarded.split(",", 1)[0].strip()       # ④ 只切一刀取最左段 + 去空格
    return client or remote                          # ⑤ 没 XFF 时退回 remote
```

- ① `or "unknown"`：防 None/空串，宁可归到一个 `"unknown"` 限速桶也不报错；
- ② 灵魂所在：请求绕过 Caddy 直连服务器时，对端 IP 不在白名单，自带 XFF 一律丢弃；
- ④ XFF 格式为 `"客户端IP, 代理1, 代理2"`（左客户端、右靠近本机）；`split(",", 1)`
  的 `1` 是 `maxsplit=1`（最多切一刀，长链不建无用列表）；
- ⑤ 本地脚本直连 127.0.0.1 测试（在白名单但没发 XFF）时兜底返回 `127.0.0.1`。

| 场景 | remote | 请求自带 XFF | 返回值 |
|---|---|---|---|
| 公网绕过 Caddy 直连 | `203.0.113.5`（非白名单） | 假 `1.1.1.1` | `203.0.113.5` |
| 正常经 Caddy | `127.0.0.1`（白名单） | 真实用户 IP | 真实用户 IP |
| 本机 curl 127.0.0.1 | `127.0.0.1`（白名单） | 空 | `127.0.0.1` |

### 移植到 FastAPI 的对应关系与 `proxy_headers=False`

- `request.remote` → `(request.client.host if request.client else None) or "unknown"`
  （Starlette 的 `request.client` 可能是 None，多一层判断）；`headers.get` 不变。
- **`uvicorn.run(..., proxy_headers=False)` 是这套逻辑成立的前提**：若为 True，
  uvicorn 会抢先按自己的规则解析 XFF 并改写 `request.client.host`，第②行的白名单
  检查就被架空了。设 False = 「对端 IP 原样给我，XFF 我自己验」。

### 待验证疑点（暂不改行为，2026-12-27 记录）

`[0]` 取最左的前提是「XFF 第一格一定干净」。但若 Caddy `reverse_proxy` 默认行为是
把客户端 IP **追加到 XFF 末尾**，而攻击者自己预先发了 `X-Forwarded-For: 1.1.1.1`，
到达应用的头可能是 `"1.1.1.1, 真实IP"`——取 `[0]` 会拿到伪造值。更稳的通用算法是
**从右往左跳过可信代理**，但改之前必须先实测线上 Caddy 的真实行为。
已转 `docs/SERVER_SIDE_TASKS.md` 核实（只验证不改配置）。

### 直连模式 vs 反代模式：怎么配、谁来解析（暂缓选择，候选记录）

这段逻辑只在「躲在反向代理后」才需要；裸跑直连时 XFF 与客户端无关。

- **开关不用新加**：现有 `trusted_proxies` 本身就是模式切换——
  `[]`（空列表）= 直连模式（永远返回 `remote`，不看 XFF）；
  `["127.0.0.1", "::1"]` = 反代模式（只信本机代理）。
  优于再加 `mode` 布尔字段（避免 `mode="proxy"` 但 `trusted_proxies=[]`
  两个开关打架）。
- **不要「自动选择」**：按请求里有没有 XFF 自动判断 = 伪造者最想要的放行；
  按环境探测（本机有无 Caddy）则让 Mac / 服务器 / 沙箱行为不一致。
  通用原则：**信任必须来自显式配置，永远不能来自流量本身**。

**解析职责的两种归属**：

| | 自实现 `get_client_ip`（现状，`proxy_headers=False`） | 移交 uvicorn（`proxy_headers=True, forwarded_allow_ips=["127.0.0.1"]`） |
|---|---|---|
| `get_client_ip` | 5 行白名单 + XFF 解析 | 一行 `request.client.host if request.client else "unknown"` |
| 可信名单在哪读 | 应用内 `config["trusted_proxies"]` | `uvicorn.run` / 启动脚本参数 |
| 优点 | 依赖关系在 Python 代码里可读、不依赖启动脚本 | 零自维护解析代码，框架标准能力 |
| 代价 | 自维护解析逻辑（含上面的 `[0]` 疑点） | 「IP 怎么来的」在代码里看不到，排障要同时查启动参数 |

结论状态：候选方案，**暂不做选择**；等服务器侧 XFF 拼接实测回来后再定。

## 15. `/api/ask` 闸门顺序与扣退款（先做非流式，流式后置）

### 为什么流式后置

流式不是给现有 handler 加个参数，而是换了一套生命周期：

| | 非流式 `/api/ask` | 流式 `/api/ask/stream` |
|---|---|---|
| handler 返回 | 一次性 `AskOut`，`response_model` 校验过滤 | `StreamingResponse(async_gen)`，`response_model` 退场，自拼 SSE 帧 |
| 扣费时机 | 进 handler 扣 | **必须在创建 StreamingResponse 之前扣**：HTTP 200 头发出后改不了状态码 |
| 退款时机 | `try` 包住 `await ask()` | 包住**异步生成器整个消费过程**：中途报错、客户端断连、取消上游任务（防后台白烧 token） |
| 错误传递 | HTTP 状态码 + JSON | 已连上后出错只能发 `data: {"type": "error"}` 事件 |

先做非流式把扣退款验对，之后流式复用同一个扣退款核心、外面只套 SSE 壳，不浪费。

### 闸门顺序（顺序错了行为就变）

```
1. limiter.check(ip, config)      不过 → 429 限速（没扣额度，也不计入限速计数）
2. quota.consume()                不过 → 429 额度文案（不计数）
3. limiter.record(ip)             只有前两关都过才记录本次限速
4. asyncio.wait_for(asyncio.to_thread(ask, ...), timeout=config["request_timeout"])
   分支 A 正常但 route ∈ NON_LLM_ROUTES → quota.refund()（返回值赋回 quota_status！）
   分支 B 正常真实问答                 → 不退
   分支 C 超时 TimeoutError            → refund() + 504（3.11+ asyncio.TimeoutError 即内置 TimeoutError）
   分支 D 意外异常                    → refund() 后裸 raise 交给全局异常通道
```

三个易漏细节：① 限速 `record` 在 `consume` 之后（额度耗尽被拒的轮次连限速计数都不加）；
② `refund()` 返回退款后的最新状态，菜单退款分支要 `quota_status = quota.refund()`
重新赋值再塞进响应；③ `except Exception: ...; raise` 用**裸 raise** 保留堆栈，
不在 handler 里手搓 500 响应。

### 复杂度收敛：一张「出口—退款」表 + 三刀切法

钱扣出去后，除「成功且真调了 LLM」这一个出口，其余出口都要退：

| 出口 | 真调了 LLM | 动作 | 返回 |
|---|---|---|---|
| 限速没过 | 否（未扣费） | — | 429 限速文案 |
| 额度耗尽 consume=False | 否（未计数） | — | 429 额度文案（用线上模板拼） |
| 菜单/未识别 | 否（白扣） | refund 并更新 quota_status | 200 + 退款后 quota |
| 正常问答 | 是 | 不退 | 200 + 扣费后 quota |
| 超时 | 否 | refund | 504 |
| 意外异常 | 否 | refund + 裸 raise | 500（全局通道） |

分三刀各自 curl 验收：**4a** 只做扣费 + 正常返回（约 5 行，验 `used` +1）→
**4b** 补 try/except 退款与菜单退款（验菜单轮 `used` 不变）→ **4c** 最前面插限速
闸门（验 21 次/分第 21 条 429，且 `/api/quota` 显示未扣额度）。

辅助要点：构造 `AskOut(quota=quota_status)` 直接传 dict，pydantic 自动转成
`QuotaOut`；`Depends` 同请求缓存——handler 依赖 `get_config` 且 `get_client_ip`
也依赖 `get_config` 时，`get_config` 只跑一次。测真实额度 429 用
`dependency_overrides[get_quota]` 换一个 `limit=0` 的 fake `DailyQuota`（用完
`clear()`），不要用 `__quota_test__` 特判字符串当测试手段。

命名约定：契约字段 `AskOut.quota` 名字锁死（装的是状态字典）；handler 内部的
`DailyQuota` 对象参数改名 `quota_service`（`Depends` 参数名不影响注入），快照
dict 叫 `quota_status`。完整歧义分析与 v2 展望记在设计债里，见
`architecture_notes.md` §6。

### 三个 id 与 store 旁路的拆分（现阶段 store 推迟）

`id` 不是一个东西，旧代码里三个 id 各管一层，**生成本身都不需要 store**（都是
`uuid`）：

| id | 含义 | 谁生成 | 用途 |
|---|---|---|---|
| `client_id` | 哪个浏览器（匿名身份） | 前端传，无则后端 `uuid4().hex` | 查「我的会话列表」、校验会话归属 |
| `session_id` | 哪一段对话 | 前端传旧值复用或后端新建 | 装配多轮历史（多个 turn 共用一个） |
| `turn_id` | 这一轮问答 | **后端每次生成** `uuid.uuid4().hex[:12]`（`AskIn` 没有它） | 前端反馈 `/api/feedback` 指回该轮、占位行配对、日志对账 |

旧 `api_server.py` 那坨 session/store glue（`resolve_session`/`assemble_history`/
`begin_turn_safe`/`finish_turn_safe`/`discard_turn_safe`）看着 90 行，实质是
「几条 uuid/归属规则 + 每次写库包一层 `try StoreError` 容错壳（存储挂了问答照答）」：

- `resolve_session`：核心只是生成 `cid` + 一次 `store.get_session` 归属判断 +
  `store.ensure_session`；
- `assemble_history`：**线上默认 `GAMEGUIDE_SERVER_HISTORY=0`，就是直接用请求体
  `body.history`**（`assemble_history` 里第一行就 `return fallback`）——
  沙箱现有的 `[m.model_dump() for m in body.history]` 已经是线上默认行为；
- `begin/finish/discard_turn`：分别一次 `begin_turn`（调 LLM 前占位，防刷新丢「问过什么」）/
  `finish_turn`（补答案与 meta 字段）/ `discard_turn`（菜单轮不留占位）。

**排期策略**：第 4 刀（4a–4c 扣费/限速）完全不碰 store——`turn_id` 用 uuid 生成、
`client_id`/`session_id` 透传（或 None 时补 uuid）、`history` 用请求体，并把
`turn_id/client_id/session_id` **传进 `AskOut`**（算出来没传会让响应里它们是 null）。
下一阶段接 store 时再用小类封装 `db_path`（`store.py` 函数都支持 `db_path=` 参数，
避免 `set_db_path` 改模块全局），把容错壳收进类方法里，再挂 `app.state.store` →
`get_store` → `resolve_session` 依赖 → begin/finish/discard（与退款分支同一生命周期）。

### store 第一刀：`SessionStore` 组件契约与知识要点（测试先行）

分两刀接入 store：**第一刀（当前）先做纯 Python 组件 `SessionStore`（`server/services/session_store.py`）
+ 纯单测 7 条（全绿后再做第二刀）**；第二刀再把实例挂进 lifespan → `app.state.store` → `deps.py` →
`handle_ask`（旧测试保持全绿）。骨架与测试已由 2026-12-30 会话备好，实现由用户完成。

#### store.py 底层机制（读 `src/rag_agent/store.py` 核实）

- **每次调用新开连接、用完即关**（`_connect`）：配 `journal_mode=WAL`、`busy_timeout=5000`、
  `synchronous=NORMAL`。优点：Python `sqlite3` 默认 `check_same_thread=True` 禁止跨线程共用连接，
  每次现开连接天然避开跨线程共享错误；单进程低 QPS 下开销足够小。
- **多语句原子操作显式开事务**：`begin_turn` 用 `BEGIN IMMEDIATE` 包住「查 `COALESCE(MAX(seq),0)+1`
  分配轮次序号 → 插入 `answer=NULL` 占位行 → 更新会话 `last_active` → `COMMIT`」，失败 `ROLLBACK`；
  任何失败统一抛 `store.StoreError`。
- **显式 `db_path=` 参数**：store 所有公开函数都带 `db_path=None` 参数——封装层每次传 `self.db_path`，
  **不要调 `store.set_db_path()` 改模块全局**（避免测试/多实例互相污染）。
- **软删与读时过期（不物理删数据）**：
  - `discard_turn` 只是 `UPDATE turns SET discarded=1`，行还在库里；`session_rows` 与 `session_turns`
    查询都带 `discarded=0` 过滤；
  - `session_rows` 的 `answer_missing` 字段：库里 `answer IS NULL`（还没答完/断连）为 `True`；
    `answer` 超过可见窗口（默认 3 天 `VISIBLE_ANSWER_DAYS`）也会被置 `None` 但 `answer_missing=False`
    （前端对「没答完」与「已过期」显示不同文案；库里原文保留）；
  - `session_turns`（给模型上下文用）只取 `answer IS NOT NULL AND discarded=0` 最近 `limit_turns` 轮，
    展开为 `[{"role":"user",...},{"role":"assistant",...}]`（正序），超字符预算从旧往新丢整轮。
- **完成轮数只在 `finish_turn` 计**：`begin_turn` 占位不动 `n_turns`/`title`/`game`；`finish_turn`
  才把 `n_turns + 1`、`title=COALESCE(title, question[:40])`、game 等写入；**已被 discard 的行再调
  `finish_turn` 会直接空操作**（源码有保护）。`n_turns` 因此不会含菜单轮。
- **两个集合别混**：`NON_LLM_ROUTES = {"menu", "unknown", "error"}`（**退款**用）vs
  `DISCARD_ROUTES = {"menu", "unknown"}`（**不进用户历史**用）。**`error` 轮退钱但保留在会话历史里**
  （用户刷新后看得到自己问过与系统提示）——第二刀接 handler 时遵循：先判 `NON_LLM`（已由 quota_billing
  管钱）+ 判 `DISCARD`（菜单/unknown 调 `discard_turn`，其余含 error 调 `finish_turn`）。

#### 容错降级哲学（与 quota_billing 正好对照）

存储是「增强便利功能」，**存储坏了绝不能变成 5xx**（`store.py` 模块 docstring 约定）。所以本层捕
`store.StoreError` 后**不向外抛**：身份解析退回 `(None, None)`（handler 走前端 history）、历史装配
退回 `fallback`、写轮次只记 `logger.warning`。这与 `quota_billing`（超额 429、异常退款）分工相反相成。
为了测试能 monkeypatch 或真实故障注入底层 store 函数，实现里建议 `from rag_agent import store` 后写
`store.xxx(...)` 调用（而非 `from rag_agent.store import xxx` 固定局部引用）。

#### `SessionStore` 接口契约表

| 方法 | 契约 |
|---|---|
| `init() -> bool` | `store.init_db(self.db_path)` 成功返回 True；捕 `StoreError` 记 warning 返回 False |
| `resolve_session(client_id, session_id) -> (cid, sid)` | `raw_cid/raw_sid` 先 strip；有 `raw_sid` 且 `store.get_session` 存在且（`raw_cid` 为空 或 `row['client_id']==raw_cid`）→ `touch_session` 并返回 **`(row['client_id'], raw_sid)`**（未带 cid 时返回会话归属的原 cid，避免每次生成新 cid 导致下轮对不上）；否则 `cid = raw_cid or uuid.uuid4().hex`、`new_sid = uuid4().hex` 调 `store.ensure_session` 后返回；捕 `StoreError` 返回 `(None, None)` |
| `history(session_id, fallback) -> list[dict]` | `not self.history_enabled` 或 `not session_id` → `fallback or []`；否则 `store.session_turns(session_id, limit_turns=self.max_turns, max_chars=self.max_chars, db_path=...)`，捕 `StoreError` 返回 `fallback or []` |
| `begin_turn(session_id, turn_id, question) -> None` | `not session_id` 直接 return；调 `store.begin_turn(..., db_path=...)`，捕 `StoreError` 记 warning |
| `finish_turn(turn_id, answer, meta, elapsed_ms) -> None` | `not turn_id` 直接 return；调 `store.finish_turn(turn_id=..., answer=..., route=meta.get("route"), game=meta.get("game"), progress_level=meta.get("progress_level"), progress_source=meta.get("progress_source"), tokens_in=int(meta.get("tokens_in") or 0), tokens_out=int(meta.get("tokens_out") or 0), tool_calls=int(meta.get("tool_calls") or 0), elapsed_ms=elapsed_ms, db_path=...)`，捕 `StoreError` 记 warning |
| `discard_turn(turn_id) -> None` | `not turn_id` 直接 return；调 `store.discard_turn(turn_id=..., db_path=...)`，捕 `StoreError` 记 warning |

**故障注入测试技巧（零 mock）**：往 tmp 路径写一个内容为普通垃圾字节的 `.db` 文件，`sqlite3.connect`
连上后在 PRAGMA / SQL 阶段会抛 `sqlite3.DatabaseError: file is not a database`，被 store 包成 `StoreError`——
真实触发底层所有错误分支，无需 mock 任何函数。同时测试里直接用 `sqlite3.connect` 查物理行总数验证软删未物理删。

### 超时相关：await / to_thread / wait_for 的分工

`wait_for` 和 `await` **不是二选一**：`asyncio.wait_for(coro, timeout=...)` 返回的
本身也是协程，必须照样 `await` 它——`await` 管「怎么等（让出事件循环）」，
`wait_for` 管「最多等多久」。

- 裸 `await asyncio.to_thread(ask, ...)` **没有超时源**：卡住就无限等，
  `except TimeoutError` 永远不会因超时被触发；
- `wait_for` 内部：把协程包成 `Task` → `call_later` 挂闹钟 → 正常完成就撤闹钟返回；
  超时则取消 Task，把内部 `CancelledError` 转成 **`TimeoutError`** 抛出。
  `timeout` 单位是秒，支持 float（测试传 `0.1` 即可立刻触发，不用真等两分钟）。

**重要边界（`to_thread` 的取消≠线程停了）**：Python 强杀不了正在跑的线程。
`wait_for` 超时取消的只是 asyncio 的 `Task` 外壳——主协程准时醒来退款并返回 504，
但**后台线程里的 `ask()` 很可能还在跑直到结束**，token 成本可能照烧（线上
`api_server.py:795` 同此行为，契约一致）。要让上游 LLM 调用也真中断，得靠 LLM
HTTP 客户端自身的 timeout 掐断 TCP 连接，不靠 `wait_for`。所以 `wait_for` 保证的是
「HTTP 层按时给用户交代」，不是「上游工作立刻消失」。

#### 非流式 ask 验收实测记录（2026-12-28，沙箱 127.0.0.1:8000）

全部通过：① 菜单 3 连发全 200，`quota.json` count 不动、响应 `used` 同步回落；
② 真实问答 200，`count` 净 +1；③ 每分钟第 21 条 429 且 `code="rate_limited"`
（此时菜单请求也不再加 count）；④ 限速满时空白问题与非法 JSON 仍返回 400
（验证 pydantic 在 handler 前跑，不受限速影响）。
当时遗留三处：`turn_id` 硬编码 `None` 未传变量；`to_thread` 未包 `wait_for`；
非法 JSON 文案待按 `json_invalid` 对齐（见 §9）。

后续收口（同日）：turn_id 与 `wait_for` 已补，手写 `FakeAsk`（spy+stub）在
`tests/fastapi_server/test_ask.py` 落地 **7 条离线门控测试全绿（0.67s，零 LLM 调用）**——
覆盖正常扣 1 / 菜单退款 / 额度耗尽 429 / 超时 504 退款 / 异常 500 退款（无 Traceback）/
限速先于扣费 / 参数非法 400 不扣费。剩余打磨仅非法 JSON 文案对齐 `json_invalid`。

## 16. 中间件（Middleware）：洋葱模型、执行顺序与陷阱

### 心智模型：双向洋葱，不是单向流水线

中间件套在所有 handler 外圈：**请求从外往里穿，响应从内往外穿**。
`call_next` 就是「内层那一层」——`await call_next(request)` 把请求往内推并挂起等待，
内层返回 Response 后再继续跑本中间件的后半段。

两个中间件 A 在外、B 在 inner 时，执行日志顺序：
```
① A 前半段 → ② B 前半段 → ③ handler → ④ B 后半段 → ⑤ A 后半段
```
进门与出门顺序相反（后进先出，栈结构），与嵌套 `with` / 嵌套 `try/finally` 同理。

**旧记忆索引（Koa 用户秒懂）**：几乎等价于 Koa 的
`app.use(async (ctx, next) => { /*前半段*/; await next(); /*后半段*/ })`——
`call_next` 就是 `next`，差别只在 Koa 把响应挂在 `ctx` 上最后统一发，
而 FastAPI 显式 `return response` 把 `Response` 对象交回上一层；
外层 `try { await next() } catch` 接内层异常的写法也完全通用。

**生态小注（2026-12-29 查证）：Koa 现在没人用了吗？**
不是没人用，而是「仍在维护，但新项目不再首选」：
- Koa 仍在维护：Koa 3.0 于 2025-04-28 发布，后续已到 3.3.1（安全维护版本）；
- 新项目首选转向 Hono / Fastify / NestJS：① Express 5 落地并原生支持 Promise 异常，
  消解了 Koa 当年最大的差异化优势；② TS 时代 Koa 把属性挂在 `ctx` 上、类型合并繁琐，
  Hono 支持端到端类型推导（`hc` 客户端）且用 Web 标准 Fetch `Request/Response`，
  可跨 Node/Bun/Deno/Workers 运行，Koa 则围绕 Node `req/res` 且核心极简需自拼第三方件；
- 真正保值的是**模型本身**：Koa 推广了 async 洋葱中间件范式，后来扩散到 Starlette/FastAPI、
  aiohttp 等 Python 框架——学的模型跨语言跨框架通用，特定库的排名变化不重要。
  （参考：[koajs/koa Releases](https://github.com/koajs/koa/releases)、
  [PkgPulse 2026 框架迁移观察](https://www.pkgpulse.com/guides/decline-of-express-what-developers-switching-to-2026)）

### 标准写法逐行拆解（以 request_id 为例）

```python
import uuid
from fastapi import FastAPI, Request

@app.middleware("http")                          # 等价于 app.add_middleware(BaseHTTPMiddleware, dispatch=...) 的糖
async def request_id_middleware(request: Request, call_next):
    incoming = (request.headers.get("X-Request-Id") or "").strip()  # None/未传→""，strip 防空格
    rid = incoming or uuid.uuid4().hex[:12]       # Python or：左值为假（含空串）取右值
    request.state.request_id = rid               # 写请求级私有口袋，下游 deps/handler/errors 均可读

    response = await call_next(request)          # 必须 await！返回的是内层 Response 对象

    response.headers["X-Request-Id"] = rid       # .headers 是普通可变字典，直接加键不改 body
    return response                              # 必须 return！
```

要点：
- 必须 `async def`；漏 `await` 拿到的是协程对象、handler 根本没跑；
- **漏 `return response` → `RuntimeError: No response returned.`**；
- `request` 参数与 `Depends` 注入的 `Request` 是同一个请求对象；`call_next` 类型是
  `async (request: Request) -> Response` 的可调用对象，直接调用不要自己造参数。

### 中间件的四类用途

| 类型 | 位置 | 例子 |
|---|---|---|
| ① 请求前准备/记账 | `call_next` 之前 | 生成 request_id、记 `t0 = time.time()`、初筛身份 |
| ② 响应后加工/对账 | `call_next` 之后 | 贴 `X-Request-Id` 响应头、结构化访问日志记耗时、Prometheus 指标 |
| ③ 短路拦截 | **不调 `call_next`**，直接 `return Response` | 鉴权失败返回 403 JSON、维护期返回 503（看板 `dashboard_denied` 同类） |
| ④ 异常兜底/转换 | `try: await call_next(...)` 包住 | 捕获未处理异常记堆栈/转响应（与 `errors.py` 处理器分工注意外层关系） |

短路联动坑：若外层有「短路直接 return」的中间件，内层 request_id 中间件的后半段跑不到，
短路响应就没有 `X-Request-Id`——所以 request_id 应放尽量外层（或短路响应自己带头）。

### 多个中间件顺序与异常处理器的关系

Starlette 注册是 `insert(0)` 进 `user_middleware`：**后注册的中间件在更外层、进门先跑**
（装饰器写在上面的先注册更靠内；记不住就写两行 `print` 跑一次实测顺序）。

```mermaid
flowchart TD
    subgraph OUT["Starlette 中间件洋葱（从外到内）"]
        SM["ServerErrorMiddleware（最外圈：接无人处理的崩溃，返回裸文本 500）"]
        MW1["其他外层中间件（如 CORS 应在足够外层，确保错误响应也带 CORS 头）"]
        MW2["request_id 中间件"]
        subgraph EM["ExceptionMiddleware（内层：跑 errors.py 注册的异常处理器）"]
            RT["路由匹配 → pydantic 校验 → handler"]
        end
    end
    RT -->|"QuotaExceeded / HTTPException / ValidationError"| EM
    EM -->|"已转成正常 Response（正常 return 出来）"| MW2
    MW2 -->|"后半段照常贴头"| SM
```

- 业务异常/校验错/404 都在 `ExceptionMiddleware` **内层被翻译为正常 Response**，
  穿过 `call_next` 时是正常返回值 → `request_id` 后半段一定能贴头；
- 裸未捕获异常穿过 `call_next` 时是 **raise 抛异常** → 中间件后半段（`return response`）跑不到，
  被外层 `ServerErrorMiddleware` 接住。
- **关键细节（`Exception` 处理器的位置与二次抛出）**：`add_exception_handler(Exception, fn)`
  会被 Starlette 特殊安排到 `ServerErrorMiddleware`（最外层），而**不在**内层 `ExceptionMiddleware`。
  后果：① 未捕获异常冲出来时，`request_id` 中间件的后半段不会执行 → 兜底 handler 若想返回
  `X-Request-Id` 响应头，**必须自己在 JSONResponse 里加**（body 里的 `request_id` 不受影响，
  因为中间件前半段已写进 `request.state`）；② `ServerErrorMiddleware` 发完响应后还会二次
  `raise exc`（让服务器层记日志），不影响线上客户端收到的响应（已发送完毕）。

### 中间件特有的陷阱（区别于 handler）

1. **在中间件里直接 `raise HTTPException(403)` 没人接**：`HTTPException` 处理器在内层
   `ExceptionMiddleware` 里，你的中间件在它外层——抛出去会绕过处理器直达最外层
   变成 500。**中间件里要拒绝请求，一律直接 `return JSONResponse(...)`**；
2. **别在异步中间件里写同步阻塞**：`time.sleep`、同步 requests 调用会卡死整个事件循环，
   所有并发用户一起卡住；等待用 `await asyncio.sleep(...)`；
3. **别随便在中间件里读 `await request.body()`**：请求流读取容易影响后续消费——
   参数解析交给 `body: AskIn` 声明式校验；
4. 高级写法备注：星型中间件还有纯 ASGI 类写法（`__init__(self, app)` + `async def __call__(scope, receive, send)`），
   没有 BaseHTTPMiddleware 的流包装层开销、可处理更底层场景；常规接口中间件用
   `@app.middleware("http")` 足够，先精通这一种。

## 17. 沙箱代码与注释体检待办清单（2026-12-30 记录）

基线：沙箱 `30 passed`、主套件 `615 passed / 24 skipped / 1 xfailed`。
架构评估结论：方案 B（`quota_billing` 管退钱、handler 零 try/except、`errors.py` 管错误 JSON）
方向合理，复用性和分层好。需知情的三个权衡：① 错误响应形状对读 handler 的人变隐式（去 errors.py
看注册表），需靠 `responses={}` 补文档；② 真代码 bug 也会被 `Exception` 兜底包成友好文案，
必须看服务端 `logger` 日志排查，不能只看前端文案猜；③ 超时 `to_thread` 后台线程仍在跑（同线上契约）。

### 已完成（同日核对：沙箱 30 passed，主套件 615 passed 保持全绿）

- [x] A1 抽 `error_response` 公共函数，五个异常处理器统一调用（内外层都显式带 `X-Request-Id` 头，幂等）；
- [x] A2 注解对齐（`exc: AppError` / `exc: TimeoutError`）；
- [x] A3 超时改 `logger.warning`；A4 `responses=` 补齐 500/504；A5 删 `ask.py` 的重复 `NON_LLM_ROUTES`；
- [x] 注释清理：errors.py 过时注释、ask.py 旧 TODO/空注释/快照注释、main.py 删临时 `root()`（`/` 恢复 404 符合契约）、
  quota_billing finally 注释、deps.py 顶部孤悬注释与 store 草稿标注；
- [x] `client` fixture 使用 `TestClient(app, raise_server_exceptions=False)`。

### 剩余小尾巴（下次顺手清这几处即可提交）

- [ ] **死 import 清理**（当前未使用）：
  - `ask.py`：`from fastapi import ... HTTPException`（HTTPException 已不用）与
    `from ..errors import AppError, QuotaExceeded, RateLimited` 里的 `AppError, QuotaExceeded`（只留 `RateLimited`）；
  - `status.py`：`Request`；`deps.py`：顶部 `import uuid`（仅注释草稿里出现）；
  - `tests/fastapi_server/conftest.py`：`get_config`。
- [ ] `errors.py` `error_response` 补返回注解 `-> JSONResponse`；
- [ ] `deps.py` `get_start_time` 上方旧 `# TODO: 更严谨的时钟是 time.monotonic()` 与新说明行重复，合并成一行；
- [ ] `quota_billing.py` 顶部仍注释着的 `# @dataclass # class Bill` 3 行草稿删掉（可顺手补正式 docstring）；
- [ ] `tests/fastapi_server/conftest.py` 文件末尾补换行符（当前无 EOF 换行）。
- [ ] **`pyproject.toml` 归属拍板**（一直未跟踪挂在工作区）：提交并同步 AGENTS.md「无 pyproject」
  旧描述，或明确不入库。

## 18. 概念速查
- **ASGI**：异步服务器网关接口，服务器与框架间的调用契约；基于 asyncio，
  单进程可挂大量长连接（SSE/WebSocket 友好）。前身 WSGI 是同步的。
- **uvicorn**：ASGI 服务器（pip 包），FastAPI 的事实标准搭档。
  `proxy_headers=False` = 不让它改写客户端 IP（我们自己的 trusted_proxies 逻辑做）。
- **OpenAPI**：描述 HTTP API 的机器可读标准（YAML/JSON）；FastAPI 从模型
  自动生成 `/openapi.json` 和 `/docs`（Swagger UI，可在线试调）。
- **uv**（Astral）：新一代 Python 包管理器（`uv add/sync/lock`），与 uvicorn 无关。
- **pyproject.toml**：Python 项目标准配置（`[project]` 依赖元数据 /
  `[build-system]` 打包 / `[tool.*]` 各工具配置）。本项目已建（src 布局，
  `pip install -e .` 后 `rag_agent` 全局可 import，sys.path hack 退役）。
- **entrypoint**：程序/容器从哪开始执行。Docker 里 `ENTRYPOINT`（主程序）+
  `CMD`（默认参数，可被 docker run 参数覆盖）；我们只设 CMD，方便
  `docker run img bash` 进容器排障。
