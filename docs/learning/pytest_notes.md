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

**参数从哪里来**：测试签名里的参数名统一去「已注册 fixture 表」按名字查，来源可以
三层混合——自己 `conftest.py` 写的（如 `client`）、pytest 内置插件自动注册的
（如 `tmp_path` / `monkeypatch`，不用 import）、普通辅助参数（`@pytest.mark.parametrize` 给的）。
`tmp_path` 底层在系统临时目录下建带测试函数名子串的真实目录，每个测试独立一份，
默认保留最近几次运行方便排查失败现场。想看当前全部可用 fixture 及官方说明：

```bash
.venv/bin/python -m pytest --fixtures -q
```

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

## 9. 演进理念：从 unittest 到 fixture，为什么会变？

### 家谱与来源

测试框架有一条清晰的家族树：**xUnit**（Kent Beck 为 Smalltalk 写的 SUnit）
→ Java 的 **JUnit**（1998）→ Python 官方标准库的 **unittest**（PyUnit，1999 年诞生，
后并入标准库）→ 2002 年 Python 社区另起炉灶的 **pytest**（脱胎于 PyPy 项目的
py.test）。Python 的 unittest 严格说只是 xUnit 思想「翻译」进 Python 的版本，
它的类结构更像 Java 而非 Python 原生习惯——这也是它后来被改造的伏笔。

### 早期 xUnit / unittest 的哲学（OOP 时代：继承 + 模板方法）

unittest 的世界观建立在两个经典 OOP 模式上：

1. **继承与模板方法（Template Method）**：框架定义好「一生」的骨架
   （`setUp` → `test_xxx` → `tearDown`），你的任务是继承 `TestCase`、
   填重写这些格子。这就是 Hollywood Principle：**「你别调用框架，框架来调用你」**；
2. **`self` 对象状态当共享上下文**：一个测试方法是一套对象生命周期，
   `setUp` 把东西挂在 `self` 上，测试方法从 `self` 取——对象即容器。

当年这么设计完全合理：Java 时代写测试的大都是后端工程师，类与继承是最熟悉的
工具；编译型语言里方法名与类型受编译器检查，`self.xxx` 是显式字段。

### 实践中暴露出的五个痛点（变革的推动力）

1. **信噪比低、仪式重**：测一个 3 行的函数，也要先写 `class TestFoo(TestCase):`
   再往里缩进两层；断言还不能用 Python 原生 `assert`——因为原生 `assert a == b`
   失败时只说一句干巴巴的「assert False」（且 Python `-O` 模式会把 assert 语句直接剥掉！），
   所以 unittest 被迫造出 `assertEqual`、`assertNotIn`、`assertAlmostEqual`、
   `assertRaises`……几十个方法名（业界戏称 assert 动物园）。测试本来是要读逻辑，
   结果被类声明和方法名噪音淹没；
2. **一个类只能有一套 setUp**：10 个测试里 8 个要普通配额、2 个要 0 配额，
   共享准备就打架——要么在 setUp 里写 `if self._testMethodName == ...` 丑陋分支，
   要么硬拆出 `TestQuotaEmpty` 等一堆继承子类。**类继承树被迫反映「测试准备的组合」，
   而不是业务含义**（违反组合优于继承）；
3. **`self` 是隐式黑板**：`setUp` 和测试方法隔在文件两头，靠 `self.quota` 传值——
   读者得来回翻找 `self` 上被塞了哪些属性；类型检查器/IDE 也不知道类型；
   更隐蔽的是多个测试共享同一个类实例属性默认值时容易串状态；
4. **复用靠继承层次**：想在多个测试类间复用一段准备逻辑，只能写 mixin 基类再继承，
   组合多个能力时容易掉进多重继承菱形坑；
5. **难并行、难按参数组合**：`self` 实例状态和类级共享状态让「同时开 4 个进程并行跑测试」
   风险很高。

### pytest 的三次关键破局

**破局一：测试就是普通函数 + 原生 assert（断言重写 assertion rewriting）**

pytest 敢说「测试直接写函数、断言直接写 `assert`」，靠的是一项硬核工程：
它在 import 测试模块时用 AST 变换改写 `assert` 语句——遇到 `assert a == b` 时，
先算两边值，不等时自动把两边各自的值/子结构 diff 拼进报错信息（哪怕开了 `-O`，
pytest 加载时改写的代码仍生效）。这直接消灭了 assert 动物园：一行原生
`assert resp.json()["code"] == "http_504"` 比 `self.assertEqual(...)` 更短，
失败时给的差异信息还更丰富。

**破局二：把「继承基类」换成「声明参数依赖」——和 FastAPI `Depends` 是同一思想**

fixture 的本质是**依赖注入（Dependency Injection）**：

```python
# 继承范式（Hollywood）：你属于某个基类，框架按固定骨架调你，状态存 self
# 注入范式（声明式）：你声明「我这个测试需要哪些东西」，框架按名字把参数组装好递进来
def test_refund(client, tmp_path): ...
```

映射关系惊人地对称：

| unittest 时代 | pytest 时代 | 同样发生在 Web 框架里（你们正在经历的） |
|---|---|---|
| 继承 `TestCase` 基类 | 写普通函数 | 继承/遵守框架固定 handler 模板 → 普通 `async def` |
| `self` 黑板共享状态 | 参数显式声明依赖 | handler 里自己掏全局/请求 dict → `body: AskIn` + `Depends` |
| 一个类一套 `setUp` | 任意多个 fixture 自由组合 | 一个巨型 `try` 块处理所有请求 → 依赖树组合 |
| 覆写 `setUp` 钩子方法 | `yield` + 上下文管理器管生命周期 | 回调钩子 → `lifespan` 的 `asynccontextmanager` |

为什么行业两边同时转向「参数声明依赖」？因为函数式/声明式的签名把
**「要什么、给了什么、生命周期在哪结束」全部压缩到一个可见的签名里**，框架从
「父类模板」退到了「自动组装图（graph）的执行器」。fixture 之间可以依赖 fixture
（`client(tmp_path)`）→ pytest 把所有 fixture 关系看成一张**有向无环图（DAG）**
做拓扑排序执行（有环直接报错）——和依赖注入容器（Spring/Guice）以及 FastAPI 的
`Depends` 解析树一模一样。

**破局三：组合优于继承 + 局部性 + 隔离默认**

- **组合**：两个互不相关的 fixture（`quota` 和 `limiter`）在同一个测试里组合使用，
  不需要它们同在一个基类里；
- **局部性（locality）**：资源准备与清理写在 `yield` 前后同一处函数里（借助生成器
  实现，本质就是 §with/RAII），而不像 `setUp`/`tearDown` 分处两个方法隔着屏幕；
- **隔离成为默认值**：默认 `scope="function"` 每次新建——宁可慢一点点，也默认假设
  测试之间**互相独立**（不假设执行顺序、可随机顺序跑、可并行 pytest-xdist 跑）。
  这是测试理论里的共识：**共享可变状态的测试，最后都会变得没人敢随便重排和并行**。

### 也要诚实看代价（pytest 不是银弹）

fixture 不是零代价的胜利，理解代价才知道什么时候收敛使用：

- **字符串名字查找是运行期的**：`def test_x(cient):`（拼错一个字母）Python 编译期
  完全不报错，要到 pytest 跑起来才抛 `FixtureLookupError`；普通函数引用在 IDE 里
  能「查找引用」，字符串 fixture 名跳转和重命名重构更难。所以 FastAPI 推荐
  `Annotated[T, Depends(fn)]` 显式给函数引用，pytest 社区也发展出插件辅助补全；
- **隐式魔法多**：`autouse=True`、同名覆盖、向上查找三层 conftest——图省事堆多了，
  会出现「测试签名只写了 1 个参数，实际背后自动跑了 5 个准备步骤」，出 bug 难追。
  所以原则不变：**安全底线（隔离数据目录）用 autouse，业务依赖全显式写参数名**。

一句话总结演进主线：**从「框架定义类模板、人用继承往里填」，演进为「人写纯函数
声明需要什么、框架用图把依赖组装好」，代价是用一部分静态可检查性换取了组合自由度
和测试信噪比。**

### 与 unittest setUp / tearDown 的一眼对照

| unittest | pytest fixture |
|---|---|
| `setUp(self)` | fixture 的 `yield` 之前 |
| `tearDown(self)`（测试失败也执行） | `yield` 之后（或 `try/finally` 的 finally 段） |
| `self.xxx` 黑板挂属性传值 | `yield` / `return` 直接交回参数（如 `yield c`） |
| `setUpClass` / `tearDownClass` | `scope="module"` / `"session"` |
| 一个类固定一套套餐 | 测试在参数列表按需点菜 + `autouse` 兜底 |

pytest 能直接收集运行 `unittest.TestCase` 子类，`setUp`/`tearDown` 照常生效，
因此老测试不用改，新测试直接写函数即可。

## 10. /api/ask 测试实战：门控规则、FakeAsk、monkeypatch vs mock

### 测什么：测门控规则，不测 LLM 聪明不聪明

HTTP handler 单元测试测的是**门控规则**（扣费、退款、限速先后顺序、超时与异常退款、
入参转换、响应契约）。LLM 本身**一律换成假的**——毫秒级、不烧 token、输出可控。
LLM 真实效果评估另走 e2e / ragas 通道。

### 可控假替身：FakeAsk（spy + stub 合一）

handler 调用方式：`ask(body.question, history=..., verbose=True, meta=meta)`。
假函数签名必须收得下这 4 个参数，并顺手写 `meta["route"]`（退款分支依赖它）：

```python
class FakeAsk:
    def __init__(self, mode="agent"):
        self.mode = mode          # "agent" | "menu" | "timeout" | "boom"
        self.calls = []           # 记录每次被调参数（spy）

    def __call__(self, question, history=None, verbose=False, meta=None):
        self.calls.append((question, history))
        if self.mode == "menu":
            meta["route"] = "menu"; return "菜单"
        if self.mode == "timeout":
            time.sleep(0.5)
        if self.mode == "boom":
            raise RuntimeError("LLM down")
        meta["route"] = "agent"; return "假答案"
```

安装：`monkeypatch.setattr("server.routers.ask.ask", fake)`。
要测「被拦下的请求根本没碰 LLM」，断言 **`fake.calls == []`** 即可，比文字硬得多。

### 三层断言法（每个测试尽量三层都查）

1. **响应层**：HTTP 状态码、`body["code"]` / `answer` / `quota`；
2. **内部状态层**：直接查计数器对象 `client.test_quota.status()["used"]`（绕过 HTTP 独立验真，
   防响应快照碰巧蒙对而库扣错）；
3. **下游交互层**：`fake.calls == []` 或 `len(fake.calls) == N`、检查传给下游的 history 是否已
   从模型转成了 list[dict]。

七条核心用例与「出口—退款表」一一对应（测试名可用中文，失败报告极直观）：
正常问答（扣 1、`turn_id` 12 位）/ 菜单轮退款（响应 used 与库 count 都回 0）/
额度耗尽 429（换 `limit=0` 的 `DailyQuota` override，不计数且 `fake.calls==[]`）/
超时 504（`request_timeout=0.05` 配 sleep 0.5s）/ 异常 500（`code="internal_error"`、
无 Traceback、退款）/ 限速 429（`rate_limit_per_min=2`，第 3 次 `rate_limited` 且额度仍 2）/
参数非法 400（空白与 `content=b"not-json"`，不扣费不进 handler）。

### 中途改配置的辅助函数放哪

像 `override_cfg(request_timeout=0.05)` 这种**参数在测试中途才确定、每次调用不同**的，
写成普通函数放在 `test_ask.py` 顶部（`FakeAsk` 下方）即可，不用 `@pytest.fixture`。
注意它的清理责任：若依赖 `client` fixture 末尾的 `app.dependency_overrides.clear()`
来清理，**所有调用它的测试签名里都必须带 `client`**（否则 override 泄漏到下个测试）。
哪天有测试不带 `client`，就升级为独立 fixture 自带 `yield` 后清理。

### monkeypatch 与 unittest.mock 的精确关系

`unittest.mock` 是**两件东西**：① `patch`（临时替换模块里的名字）+ ② `Mock` 对象
（可编程返回值/副作用、自动记录 `call_args_list`）。

- pytest 的 `monkeypatch` **只管第①件**（替换名字、测试结束自动回滚）；
- 手写 `FakeAsk` 干的是**第②件**——`self.calls` 就是手写版的 `Mock.call_args_list`。
  完全等价于 `with patch("server.routers.ask.ask") as m: m.side_effect = my_fn; ...`。

体验差异：不用 `unittest.mock` 装饰器叠罗汉（`@patch` 会把 mock 对象按**倒序**塞进
测试函数参数列表，极易对错号），也不用多一层 `with` 缩进——`monkeypatch` 是 fixture，
一个干净参数，替换语句按执行顺序写，测试结束（含失败）自动恢复。

`monkeypatch.setattr("pkg.mod.attr", new_val)` 执行机制：拆出模块路径（pytest 自动 import）
与属性名 → 把旧值记入回滚清单 → `setattr` 替换。默认 `raising=True`：**模块属性名打错会
当场报错**，不会静默新建一个拼错的属性让真函数漏跑。

路径铁律再强调：**patch「使用方模块里的名字」而非「定义处」**——`ask.py` 是
`from rag_agent.multi_agent import ask`，就要 patch `server.routers.ask.ask`。

## 11. 测试覆盖怎么评估：出口表 + 状态转移，分清分层职责

不要只看「测试条数够不够多」，按两个维度对表查盲区：

1. **出口表覆盖**：分支的每个代表路径有没有用例（非流式 6 个出口已有 7 条全绿覆盖）；
   注意同一分支的**等价输入变体**——例如 `NON_LLM_ROUTES = {menu, unknown, error}`，
   只测了 `menu` 不够，尤其 `route="error"`（`ask()` 正常返回错误文案但 meta 标 error，
   走退款）与「抛异常进 except」是两条完全不同的代码路径；反向再验 `route="fallback"`
   不在退款集合里（正常扣 1，防误加进退款表）。
2. **状态转移覆盖（最大盲区）**：单测各自重置状态，掩盖「连续操作后计数器坏掉」。
   应在**同一个测试里对同一计数器连发序列**，断言状态依次变化：
   `正常扣 1 → 菜单退 0 → 再扣 1 → 超时退 1`（`used` 依次 `1 → 0 → 1 → 1`）——
   钉住「加减可逆」和快照同步。

其它值得补的高性价比边界（handler 层）：

- 回传字段：`client_id` / `session_id` 请求带值时原样回传；连发两次 `turn_id` 不相等
  （防写死常量）；
- 校验变体：缺 `question` 键（`{}`）→ 400；`history` 里 `role="system"` → 400
  （`Literal["user", "assistant"]` 契约守卫）；`"  螳螂爪  "` → 200 且下游收到
  **已 strip 的值**（验证 `@field_validator` 真的 `return v` 写回了字段）；
- `get_client_ip` 的白名单两侧（非白名单来源带 XFF 应被忽略）——可拆到 deps 函数
  单测里直接构造假 request 测，比在 TestClient 里凑来源 IP 简单稳定。

**分层职责、不在 handler 层重复测的东西**：`DailyQuota` 自身的多线程并发原子性、
跨天 `_roll` 切日重置，归已有的 `tests/test_quota.py` 单测负责；handler 层只验证
「在正确的时机调了 consume/refund」。给框架行为本身写测试（如 response_model 过滤
多余键）也没必要——证明的是 FastAPI 没坏，不是业务没坏。

## 12. TDD 红—绿—重构与契约先行（xfail 欠条模式）

### 两种场景两种规则

- **给已有代码补回归测试**：写出来**必须第一次就绿**。红只说明「测试写错」或「代码有 bug」，
  当场的任务就是改到绿，不能攒着红往下写。
- **给未实现的契约写测试（契约先行 / TDD）**：先按目标契约写断言，此时应当**先红**
  再写实现转绿。

**Red 的核心纪律：必须「红得对」**。合格的 Red 是跑到了 `assert` 行、报
`AssertionError: assert 200 == 429` 这类「契约尚未实现」的差异；如果是
`NameError` / `KeyError` / `TypeError` 挂掉，说明测试自己没写对、根本没测到契约。
**没见过一次正确红的测试可能是假绿**（断言对象写错，怎么改实现都过）。

实操小技巧——**让 Red 保持干净的 AssertionError，而不是 KeyError/TypeError**：
- 断言响应头用 `resp.headers.get("x-request-id")`，别用下标 `resp.headers["x-request-id"]`
  （未实现时前者返回 None → `assert None == expected` 干净失败；后者直接抛 KeyError）；
- 断言错误体字段同理用 `body.get("request_id")`；
- 假替身函数签名一定收全被测代码传入的关键字参数（如 `__call__(self, question,
  history=None, verbose=False, meta=None)`，或直接 `def fake(*args, **kwargs)` 兜底），
  避免 `TypeError: unexpected keyword argument 'meta'` 这类「假替身没装好」的伪红。

### 推进节奏

- **节奏 B（推荐，TDD 小步循环）**：一次只写「下一条」契约测试 → 红（且红得对）→
  写最小实现让它绿 → **同时确保原有测试一条不变红**（绿色部分就是防止新代码
  破坏旧契约的护栏）→ 小步提交 → 下一条。
- **节奏 A（一次写几十条全红再逐个改绿）**：失败清单噪声大，分不清「旧欠账」和
  「新引入的回归」，日常开发不推荐；只适合做一次性全量契约审计清单。

### 想「提前整批写好目标契约」怎么办：xfail(strict=True) 欠条模式

给未实现契约的测试挂上预期失败标记，平时套件整体是绿的、欠账数可见：

```python
@pytest.mark.xfail(strict=True, reason="request_id 中间件待实现")
def test_error_response_carries_request_id(client, monkeypatch):
    ...  # 断言按目标契约正常写，不改
```

三态自动跟踪：

| 实现状态 | 测试运行结果 | pytest 判定 | 含义 |
|---|---|---|---|
| 未实现 | 失败 | **XFAIL**（套件整体绿，计为预期失败） | 账上的欠条 |
| 已实现 | 通过 | **XPASS** → 因 `strict=True` 判为 **FAIL**！ | **强制提醒摘掉标记**，测试转正 |

`strict=True` 必不可少：不加时实现好了只是静默显示 XPASS 无人理会，加了的目的是
「逼你回来摘标记」。本项目现成先例：

- `tests/test_routing_gaps.py` / `test_routing_regression.py`：`xfail(strict=True)`
  做「已知债务白名单」（注释明确写「修好后变 XPASS 直接报 failure，提醒摘除」）；
- `tests/test_history_trim.py`：**条件式 xfail**（`condition=函数尚未存在`，补齐实现后
  condition 自动失效变真测试）；
- `tests/test_spoiler_act3_terms.py`：词表补齐前整文件 xfail，补齐后自动变真守卫。

一句话总结：**回归测试永远不欠红债；新契约用「一次红一条、绿一条」推进；
要提前整批写下远期契约，就给它们挂 strict 欠条，别让整个套件长期泡在失败里。**

### 实战规格：第 2 步 `/api/quota` 与 `request_id` 的 TDD 契约

**先写测试、跑出预期 Red 再实现**；文件放 `tests/fastapi_server/test_status_quota.py`
与 `test_request_id.py`（同目录共享 `conftest.py` 的 `client` fixture，测试里临时加的
`dependency_overrides` 也会由它的 teardown 统一 clear）。

**契约一：`GET /api/quota`**
- 200 + `QuotaOut` 四键（`date/used/limit/remaining`，`set(body) == {...}` 精确锁键）；
- 只查不扣：连续调用后 quota 计数不变；预扣 3 次后查询显示 `used=3, limit=10, remaining=7`。
- **预期 Red**：`assert 404 == 200`（路由未注册，404 走统一 http_exception_handler）。

**契约二：`request_id` 中间件**
1. 请求头 `X-Request-Id` 非空则原样回用，否则服务端生成 `uuid4().hex[:12]`（12 位 hex）；
2. 每个响应带 `X-Request-Id` 响应头，值等于该 id；
3. 写入 `request.state.request_id`，使 `ErrorOut.request_id` 与响应头同值（不再为 None）；
4. 覆盖 200（`/api/status`）、400（空白问题）、404（不存在路径）、429（`limit=0` AppError）。
- **预期 Red**：`.get("x-request-id")` 返回 None → `assert rid is not None` 失败
  （中间件未实现），旧门控测试保持全绿。

## 13. 进阶测试技巧与实战教训（2026-12-29 补充覆盖复盘）

### `@pytest.mark.parametrize` 优于函数内 for 循环断言

多组输入/预期写成列表交给装饰器展开，pytest 会为每行生成独立测试项（`-v` 可见）：

```python
@pytest.mark.parametrize("route,expected_used", [
    ("menu", 0), ("unknown", 0), ("error", 0), ("fallback", 1),
])
def test_matrix(client, monkeypatch, route, expected_used): ...
```

优势：for 循环第 2 个断言失败即中断，后面几种情况的结果看不到；parametrize 独立执行
独立报告，一次跑完看全哪几类失败，也能单独指定跑 `[error]` 那一项调试。

### 累计计数器的「退款」≠「清零」（状态序列测试抓出的真实认知坑）

`used` 是累计计数，退款只是把刚扣的 1 加回，**回到本步操作前的水平**（起点 1，菜单轮
扣到 2 再退到 1，结果仍是 1 不是 0）。所以连续序列 `正常→菜单→正常→超时` 的净 `used`
是 `[1, 1, 2, 2]`。同时**断言「对象实际值」与「响应里的快照值」两者**：
若漏了 `quota_status = quota_service.refund()` 重赋值，对象计数退对了但响应快照仍是扣后值，
前端看到虚高——两套断言一起写才能同时抓「没退」和「退了没报对」。

### 在 TestClient 里测「未捕获异常裸 500」的两个必备技巧

1. **为什么 `client.raise_server_exceptions = False` 不行，构造函数传参才行（实测排障复盘）**

   **错法**：
   ```python
   client.raise_server_exceptions = False   # 看似关掉了开关
   resp = client.post("/api/ask", ...)       # ← 结果仍抛 RuntimeError 打断测试，根本没执行到下面 assert！
   ```
   **对法**（开关在 `__init__` 里传入，且用 `with` 驱动生命周期）：
   ```python
   with TestClient(app, raise_server_exceptions=False) as c:
       resp = c.post("/api/ask", ...)        # 正常拿到 HTTP 500 Response 对象，继续往下断言
   ```

   **两层机制叠加，缺一不可理解**：

   - **机制 A（TestClient 内部结构）**：`TestClient` 本身只是个门面，真正收发请求、检查
     `raise_server_exceptions` 的是它在 `__init__` 里创建的内部 **`TestClientTransport` 对象**。
     `__init__` 会在构造时把 `raise_server_exceptions` 参数值**复制一份存进 transport 自己的属性里**。
     事后在 `client` 实例上赋 `client.raise_server_exceptions = False`，只是往外层对象的
     `__dict__` 里写了个新属性——transport 对象存的那份值仍然是构造时的 `True`，没人去读外层属性。
     所以**配置类开关要么在构造函数传参，要么改配置对象的引用本身**，不要在已建好的组合体外贴属性。

   - **机制 B（ServerErrorMiddleware 的「先发响应、再抛异常」）**：即使你注册了
     `app.add_exception_handler(Exception, handler)`，`ServerErrorMiddleware` 的处理流程也是
     `调你的 handler 生成 500 JSONResponse → await response(...) 把响应发出去 → 最后故意 raise exc`。
     它源码里就写明了理由：让服务器层能记日志，并让测试客户端可选地把异常抛出来。
     生产环境 uvicorn 接住这个二次异常只记服务器日志（客户端早就收到 JSON 响应了）；
     而测试里 transport 读到 `raise_server_exceptions=True` 就会接住这次二次异常并往测试函数里抛。

   **补充实测（2026-12-30）：为什么 `TimeoutError` 测试默认就绿、`Exception` 兜底测试默认红？**
   Starlette 分流判断在 `starlette/applications.py:68`：`if key in (500, Exception):`
   ——`in` 元组按**相等判断**（类相等只看类身份），只有**精确等于 `Exception` 基类**（或 500）
   的注册项才进外层 `ServerErrorMiddleware`；而 **`TimeoutError` 是子类但不等于 `Exception` 本体，
   落进 `else` 走内层 `ExceptionMiddleware`（发完响应正常返回，不二次抛出）**。
   因此 handler 改走方案 B（零 try/except）后，HTTP 层输出完全正确，但默认 TestClient 会在
   `test_exception_refunds_quota` 里把二次 raise 扔进来导致测试红。
   解法：直接在 `client` fixture 里统一用 `TestClient(app, raise_server_exceptions=False)`——
   所有契约测试统一按「真实客户端收到的 HTTP 响应」断言（服务端堆栈照由 `logger.exception`
   记录），A/B 两种错误处理方案对同一组业务断言就全部通用了。

   两条链放一起对照，一目了然：

   ```mermaid
   flowchart TD
       H["你的 Exception 兜底 handler 已生成并发出 500 JSON"] --> R["ServerErrorMiddleware 故意再 raise exc"]
       R --> T{"transport 里的 raise_server_exceptions"}
       T -->|"仍为 True（外层赋属性没生效时）"| X["异常被抛进测试函数<br/>client.post() 处中断，拿不到 resp ❌"]
       T -->|"False（构造函数传参生效）"| OK["transport 吞掉二次异常<br/>把已发出的 500 Response 交回测试 ✅"]
   ```

   实用排障启示：**「业务 handler 明明跑了、测试却抛异常」时，先看 pytest 的 `Captured log call`**——
   本次测试里日志已打印 `ERROR gameguide.api: errors.py 未捕获异常`，直接证明业务兜底函数已执行，
   是测试装置把响应流上的异常给抛了出来。`pytest --runxfail` 参数也很实用：临时无视所有
   `xfail` 标记跑测试，看被欠条藏起来的真实断言/异常到底是什么。

### 自检：怎么区分「正当改测试」与「改测试凑绿」

| | 作弊式凑绿 | 正当修正测试 |
|---|---|---|
| 改动对象 | **业务断言标准**（把预期调松，如 `==200` 改成 `in(200,500)`） | **测试装置/契约理解错误**（如开关没传到 transport、断言前测试已崩） |
| 改完断言强度 | 变弱 | 不变甚至更强（如顺手补了 `body["request_id"] == 响应头` 一致性断言） |
| 反向检验 | 删掉业务代码的修复，测试居然还是绿的 | **把业务代码退回修复前，测试立刻重新失败** |

最后那行就是「朴素变异检验法（mutation testing 思想）」：**验证一条测试是不是真守卫，
就临时撤掉被测代码的实现看它会不会红**。不红的测试再漂亮也是摆设。
2. **绕开 handler 内部 try/except 制造异常**：要测「未捕获异常」，不能 patch `ask` 抛错
   （那会被 handler 的 `except Exception` 捕获并包成已注册的 `AppError`，走的是正常
   异常处理器通道）；应当在 `Depends` 解析阶段（如 override `get_client_ip` 抛
   `RuntimeError`）制造异常——它发生在 handler 的 `try` 之外，才真直达最外层
   `ServerErrorMiddleware`。此类「已知边界欠条」用 `@pytest.mark.xfail(strict=True, reason=...)`。

命令行 `pytest -rxX`：`-r` 后的字母控制额外汇总打印哪些结果类别——`x` 列出预期失败
明细，`X` 列出意外通过明细（盯欠条账本超好用，其它常用：`f` failed / `p` passed / `s` skipped）。

### 纯业务异步组件测试：零 HTTP 开销三件套（quota_billing 实例）

测一个异步上下文管理器等纯业务组件时，不开 `TestClient`、不依赖 `client` fixture 更快更准：

1. **普通同步 `def test_...` 内套 `asyncio.run(scenario())`**：无需 `pytest-asyncio` 插件，
   每测试独立新事件循环；
2. **Spy 子类记方法调用次数，防「结果数字巧合掩盖行为错误」**：
   例如 `limit=0` 的计数器即使被误调了 `refund()`，`max(0, count - n)` 算出来 `count` 仍是 0——
   只断言 `count == 0` 抓不到误退款！写 `class SpyQuota(DailyQuota)` 重写 `refund` 累加
   `self.refund_calls`（等价简化版 Mock 的调用计数），断言 `q.refund_calls == 0`
   （超额未扣费绝不该退款）或 `== 1`（防异常分支重复退款）；
3. **直接测 `asyncio.CancelledError` 穿透**：块内手动 `raise asyncio.CancelledError()`，
   外层 `with pytest.raises(asyncio.CancelledError):` 接住，同时断言已退款——
   一条测试钉死「取消异常不是 `Exception` 子类也不漏退、且不被吞掉继续向上抛」两条性质。

### 经典假绿案例：`max(0, ...)` 下限保护掩盖了「重复退款」

实测复盘（2026-12-30）：handler 的 `except` 和上下文管理器的 `finally` **两处同时调了 `refund()`**
（一次超时退两次款）。结果：
- 单条超时测试（起点 `count=0`）**意外通过**：扣 1 → 1，退两次 1→0→`max(0, 0-1)=0`（被下限保护夹回 0），断言 `used == 0` 蒙混过关；
- **非零起点的连续状态序列测试当场抓出**：起点为 2 时，扣 1 变 3，退两次变 **1**（把上一轮正常消费也退了！），断言序列 `[1,1,2,2]` 直接抓到异常值 1。

两条普适经验：
1. **对「恰好发生 N 次」的副作用，除了断言最终数值，还要断言调用次数（Spy）**——`max`/`min`
   这类保护性边界运算会抹掉超调证据；
2. **序列测试与 0 起点单测是互补的**：0 起点方便算预期但容易被钳位/初值巧合掩盖，加入「前置非零状态 +
   连续操作」序列能揭开这类被钳位掩盖的重复副作用 bug。

