# pytest 学习笔记（fixture / conftest / 目录组织）

> 个人速查用。FastAPI 笔记在 `fastapi_notes.md`，并发与 RAII 基础在 `concurrency_notes.md`。
> 原则：**fixture 就是测试世界的依赖注入——和 FastAPI 的 `Depends` 是同一个思想，只是参数名就是钥匙。**

---

## 1. 心智模型：fixture ≈ 测试版的 Depends

写普通函数时，依赖靠参数传进来（`_client_ip(request)`）；
写 pytest 测试时，你不手动调用准备函数，只在测试函数签名里**写出依赖的名字**，
pytest 运行前帮你按名字找到同名 fixture 函数、先把它跑好，把返回值填进参数。

```python
# FastAPI 路由：按类型标注 / Depends 函数找依赖
async def handle_ask(body: AskIn, quota: DailyQuota = Depends(get_quota)): ...

# pytest 测试：按「参数名 = fixture 函数名」找依赖
def test_menu_refund(client, tmp_path): ...
```

| | FastAPI `Depends` | pytest fixture |
|---|---|---|
| 查找钥匙 | `Depends(get_quota)` 显式给函数引用 | 参数名（字符串匹配，不用 import） |
| 参数名作用 | 局部变量名，随便起 | **钥匙本身**——参数名写错就报找不到 fixture |
| 自动清理 | yield 依赖在请求结束时收尾 | yield 后的代码在测试结束（含失败）后收尾 |

## 2. 一个 fixture 的解剖

```python
import pytest
from fastapi.testclient import TestClient
from server.main import app
from server.deps import get_quota, get_config
from server.services.quota import DailyQuota

@pytest.fixture                       # ① 用装饰器把普通函数标记为 fixture
def client(tmp_path):                 # ② fixture 自己也能依赖别的 fixture（参数自动注入）
    # ---- setup（测试跑之前执行）----
    fake_quota = DailyQuota(tmp_path / "quota.json", limit=100)
    app.dependency_overrides[get_quota] = lambda: fake_quota
    with TestClient(app) as c:        # ③ with 进出驱动 lifespan 起停（app.state 装配好）
        yield c                       # ④ yield 交出的值 = 测试函数的参数值；测试在此运行
    # ---- teardown（测试结束后执行）----
    app.dependency_overrides.clear()  # 完整隔离 config/限速器见 §7 写法
```

真实可用的 `conftest.py` 骨架见 §7。

## 3. return vs yield：teardown 的时机与 RAII

- `return value`：只给东西，没有清理钩子。适合纯构造不弄脏外部资源的值（比如一个 `dict`）；
- `yield value`：**函数执行到 yield 就暂停**，pytest 把 value 交给测试去跑；测试一结束
  （**无论通过还是断言失败**），pytest 都恢复这个生成器、继续跑 `yield` 后面的清理代码。
  这和 §with/RAII（`concurrency_notes.md` §2）完全同构——yield 就是 `__enter__` 交还资源的那一刻；
- 更稳的写法是在 `yield` 外裹 `try/finally`：`try: yield ... finally: app.dependency_overrides.clear()`，
  即使清理中途出意外，清理动作本身一定执行到；
- 对比 `monkeypatch` 内置 fixture：它不用你手写清理——你在 fixture 里用它改的模块属性，
  **测试结束时 pytest 自动全部还原**。所以 root `tests/conftest.py` 那个 fixture 直接 `return`
  （甚至 `return` 提前退出）也没留下残留——清理外包给了 `monkeypatch`。
- **`yield` 恰好一次**：fixture 函数只允许 yield 一次，第二个 yield 会报错。

## 4. 作用域 scope：一份准备跑多少次测试

`@pytest.fixture(scope="...")`：

| scope | 生命周期 | 适合什么 | 坑 |
|---|---|---|---|
| `"function"`（默认） | 每个测试函数新建一次 | 一切会被修改的状态：fake quota、dependency_overrides、tmp 目录 | 最慢但最干净 |
| `"class"` / `"module"` | 整个测试类 / 整个测试文件共享一次 | 纯只读、昂贵的准备（如加载不修改的模型实例） | 测试 A 改了状态，测试 B 看到脏数据 |
| `"session"` | 整轮 pytest 只建一次 | 只读全局配置、只读客户端壳 | 同上，且 override 必须每测试清 |

**黄金法则**：**共享「不变的外壳」，每次新建「可变的内部」**。
比如 FastAPI 测试里想让 `app` 建一次省启动开销（`scope="module"`），但
`dependency_overrides` 是挂在 `app` 上的可变字典——它仍然必须**每个测试清空重设**
（用 function 级 fixture 专门管 override，`yield` 后 `clear()`，即使它复用了 session 级的 app）。

## 5. conftest.py：不用 import 就能拿到的共享层

`conftest.py` 是 pytest 约定俗成的「自动加载配置/夹具文件」，规则：

1. **自动发现**：pytest 收集某个目录下的测试时，会先把该目录的 `conftest.py` 加载好，
   里面的 fixture 对该目录所有测试可见——测试文件里**直接写参数名就能用，不要 `import` 它们**；
2. **向上查找（祖先链）**：`tests/fastapi_server/test_ask.py` 能看到三层 fixture——
   它同目录的 `tests/fastapi_server/conftest.py` → 父目录 `tests/conftest.py` → 根目录 `conftest.py`；
   同名 fixture 遵循**就近覆盖**（子目录版本盖住父目录版本）；
3. **反方向不可见**：子目录 `conftest.py` 里的 fixture，父目录/隔壁目录的测试看不到；
4. **不要 `import conftest`**：conftest 是被 pytest 特殊机制加载的，手动 `import conftest` 容易
   触发同名模块重复加载/作用域错乱。**共享的普通辅助函数（不是 fixture）放进普通模块**
   显式 import——本项目既有做法就是 `tests/api_helpers.py`（`AGENTS.md` 专门要求：
   公共设施在 `api_helpers.py`，不要各写一份）。简单记：
   **「以 fixture 形式交给 pytest 管的放 conftest.py；以函数形式手动调用的放普通 .py 模块」**。

### autouse=True：不需要写进签名也自动跑的 fixture

`tests/conftest.py:25` 的 `_isolate_gameguide_data` 就是真实例子：

```python
@pytest.fixture(autouse=True)
def _isolate_gameguide_data(tmp_path, monkeypatch):
    module = sys.modules.get("api_server")
    if module is None:
        return                      # 没加载 api_server 就早退（纯算法测试不受影响）
    monkeypatch.setattr(module, "TURNS_DIR", tmp_path / "turns", raising=False)
    ...
```

- 不用在任何测试签名里写出 `_isolate_gameguide_data`，每个测试都会自动带着它跑；
- 适合**安全底线类**措施（如「禁止任何测试写脏生产数据」）；普通业务 fixture 别滥用 autouse——
  隐式执行会让测试依赖关系从签名上看不出来。

## 6. 常用内置 fixture 速查

不用自己定义，直接写进参数就能用：

| fixture 名 | 给你的东西 | 典型用法 |
|---|---|---|
| `tmp_path` | 一个当前测试专属的临时目录 `Path`，测完自动清 | `DailyQuota(tmp_path / "quota.json", limit=100)` |
| `monkeypatch` | 临时改属性/环境变量/setitem 的对象，测完自动还原 | `monkeypatch.setattr("server.routers.ask.ask", slow_ask)` |
| `capsys` / `capfd` | 捕获测试里 print/stdout 输出 | `assert "xxx" in capsys.readouterr().out` |
| `caplog` | 捕获 logging 日志 | `assert "warning" in caplog.text` |
| `request` | 当前测试的元信息上下文对象 | 读 fixture 参数/间接参数化（进阶再看） |

`monkeypatch` 最值钱的特性是**路径必须写到「使用方模块里的那个名字」**：
`ask.py` 里是 `from rag_agent.multi_agent import ask`，所以要 patch
`server.routers.ask.ask`，而不是 `rag_agent.multi_agent.ask`。

## 7. 目录组织与本项目沙箱落地方案

### 为什么子目录加 `__init__.py`

pytest 默认（无 `__init__.py`）会把子目录塞进 `sys.path` 按裸文件名导入，
两个不同子目录里同名的 `test_ask.py` 会撞模块报 `import file mismatch`。
给 `tests/fastapi_server/` 加空 `__init__.py`，它就按完整包路径
`tests.fastapi_server.test_ask` 导入，天然免疫同名冲突。

```mermaid
flowchart TD
    ROOT["根 conftest（如有）"] --> T["tests/conftest.py<br/>全局数据隔离 autouse"]
    T --> SUB["tests/fastapi_server/conftest.py<br/>只对本目录生效：client / fake_quota fixtures"]
    SUB --> F1["test_ask.py（test_扣退款超时.py）"]
    SUB --> F2["test_status_quota.py"]
    subgraph VIS["conftest 可见性（向上可见，向下/横向不可见）"]
        A["test_ask.py 能看到父级 + 本级"] ~~~ B["tests/test_session_api.py 看不到本级"]
    end
```

### 建议的目录结构（tests/fastapi_server/）

```
tests/
  ├── conftest.py                  （原有，不动）
  ├── api_helpers.py               （原有 aiohttp 辅助函数，不动）
  └── fastapi_server/              ← FastAPI 迁移测试专区
      ├── __init__.py              （空文件）
      ├── conftest.py              ← 沙箱 fixtures（client / 参数化超时客户端）
      ├── test_ask.py              ← 扣费 / 退款 / 超时 504 / 限速
      ├── test_status_quota.py     ← /api/status 与 /api/quota
      └── test_errors.py           ← 错误体形状与 request_id 贯通
```

### conftest.py 参考写法（可直接抄进 tests/fastapi_server/conftest.py）

要点：测试默认不碰真 `data/quota.json`（quota 指到 `tmp_path`）、不共享限速桶
（每个测试新建 `RateLimiter`，免得上个测试把 20/分 跑光污染本测试）、不限速阈值干扰。

```python
from contextlib import ExitStack
from itertools import count
import pytest
from fastapi.testclient import TestClient

from server.main import app
from server.deps import get_quota, get_config, get_rate_limiter
from server.services.quota import DailyQuota
from server.services.rate import RateLimiter


@pytest.fixture
def base_config():
    return {
        "rate_limit_per_min": 1000,   # 默认不触发限速，方便测扣费/超时；测限速时单测传 20
        "rate_limit_per_day": 10000,
        "daily_quota": 100,
        "request_timeout": 10,
        "trusted_proxies": ["127.0.0.1", "::1"],
    }


@pytest.fixture
def make_client(tmp_path, base_config):
    """工厂 fixture：返回 _make() -> (client, quota)。override 挂在同一个 app 上，
    最后调用的 _make 决定 override 指向谁——所以常规一个测试用一个 client 最干净。"""
    stack = ExitStack()
    counter = count()

    def _make(*, limit=100, request_timeout=10, rate_limit_per_min=1000):
        # 每次调用用独立编号文件，多次调用互不覆盖 quota 计数
        test_quota = DailyQuota(tmp_path / f"quota_{next(counter)}.json", limit=limit)
        cfg = {**base_config,
               "request_timeout": request_timeout,
               "rate_limit_per_min": rate_limit_per_min,
               "daily_quota": limit}
        limiter = RateLimiter()

        app.dependency_overrides[get_quota] = lambda: test_quota
        app.dependency_overrides[get_config] = lambda: cfg
        app.dependency_overrides[get_rate_limiter] = lambda: limiter

        c = stack.enter_context(TestClient(app))   # 统一托管 lifespan 退出
        return c, test_quota                       # 连同计数器对象交回，方便断言退款后的真实计数

    yield _make
    stack.close()                          # 自动逆序退出所有 with TestClient（触发关闭清理）
    app.dependency_overrides.clear()
```

注：`ExitStack` 是标准库里的「堆叠多个 `with` 上下文管理器、最后统一 `close` 收尾」的工具——
在这里让每个测试创建的 `TestClient(app)` 都会由 `stack.close()` 干净退出（跑完 lifespan 的
yield 之后清理段），不用手写 `c.__enter__` / `c.__exit__`。

### 超时 504 测试示例（test_ask.py）

```python
import time
import pytest

def test_timeout_refunds_quota(make_client, monkeypatch):
    # 1. 替换「使用方模块里的 ask 名字」为慢函数
    def slow_ask(*args, **kwargs):
        time.sleep(0.5)
        return "不该到达"

    monkeypatch.setattr("server.routers.ask.ask", slow_ask)

    # 2. 造一个 0.05s 超时的客户端（同时拿回它的 fake quota 对象）
    c, q = make_client(request_timeout=0.05)
    resp = c.post("/api/ask", json={"question": "空洞骑士螳螂爪"})

    # 3. 三件事全断言：状态码、错误体 code、额度确实退了（used 回到 0）
    assert resp.status_code == 504
    assert resp.json()["code"] == "http_504"   # 走 HTTPException 处理器 → http_504
    assert q.status()["used"] == 0
```

## 8. 常见报错与排障速查

| 报错 / 现象 | 根因 | 解法 |
|---|---|---|
| `fixture 'xxx' not found` | 名字拼错、fixture 在兄弟目录 conftest 里、忘了加 `@pytest.fixture` | 用参数名去对应 conftest 搜；检查装饰器 |
| 测试里 `AttributeError: 'State' object has no attribute 'quota'` | 用了裸 `TestClient(app).post(...)`，lifespan 没跑 | `with TestClient(app) as c:`（或显式驱动 lifespan） |
| `monkeypatch` 改了但没生效 | patch 了定义处（`rag_agent...`）而非 import 后的使用处 | patch `server.routers.ask.ask` |
| 前一个测试设了 override，后一个行为不对 | `dependency_overrides` 忘清或 fixture 作用域太大 | fixture teardown 里 `app.dependency_overrides.clear()`，用 function 作用域 |
| `import file mismatch` | 两个子目录里有同名 `test_*.py` 且无 `__init__.py` | 子目录加 `__init__.py` 或保证文件名唯一 |
