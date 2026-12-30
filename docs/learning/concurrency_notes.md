# Python 并发学习笔记

> 个人速查用，随学习进度持续补充。素材来自 `server/services/quota.py`
> （`DailyQuota` 的锁与持久化设计）。FastAPI 笔记在 `fastapi_notes.md`，
> 架构决策在 `architecture_notes.md`。

---

## 0. 先看全景：DailyQuota 从磁盘文件到 HTTP 响应

`DailyQuota` 是全局每日提问额度计数器：跨 IP、跨会话共享，持久化到
`data/quota.json`，重启不清零。它的状态最终会长成 API 响应里的 JSON，
先把「数据怎么从文件流到响应」看一遍，后面的锁设计才知道在保护什么。

**磁盘上的文件**（`data/quota.json`，全局只有这一份状态）：

```json
{
  "date": "2026-12-25", 
  "count": 37
}
```

**只读查询**：`GET /api/quota` → handler 直接返回 `quota.status()`（整个响应体
就是它，字段是平的）：

```json
{
  "date": "2026-12-25",
  "used": 37, 
  "limit": 100, 
  "remaining": 63
}
```

**同一份状态，多处嵌套**：`{date, used, limit, remaining}` 永远只由
`DailyQuota.status()` 一个函数产生；其他端点把它作为**子对象**塞进各自响应，
字段不变，只是嵌套在哪一层不同：

| 端点 | 位置 | 响应里额度的形态 |
|---|---|---|
| `GET /api/quota` | `api_server.py:752` | 整个响应体就是 status() |
| `GET /api/status`（健康检查） | `api_server.py:1032` | 嵌在 `quota` 键下，平级是 `status/version/uptime` |
| `POST /api/ask` 成功响应 | `api_server.py:816` | 嵌在 `quota` 键下，平级是 `answer/elapsed/turn_id` |
| `GET /api/dashboard/summary` | `api_server.py:1112` | 嵌在 `quota` 键下，平级是 `summary/daily/budget` |
| SSE `done` / `error` 事件 | `api_server.py:979` | 事件 JSON 里的 `quota` 键 |

`GET /api/status` 实际长这样（`quota` 子对象与 `/api/quota` 的响应完全同构）：

```json
{
  "status": "ok",
  "version": "v0.9.2-14-g4bd39b2",
  "uptime": 3602.4,
  "quota": {"date": "2026-12-25", "used": 37, "limit": 100, "remaining": 63}
}
```

**正常问答**：`POST /api/ask` 先 `quota.consume()` 扣一次，回答成功后把最新
额度状态塞进响应的 `quota` 字段：

```json
{
  "answer": "螳螂爪在真菌荒地……",
  "elapsed": 6.3,
  "quota": {"date": "2026-12-25", "used": 38, "limit": 100, "remaining": 62},
  "turn_id": "a1b2c3d4e5f6",
  "session_id": "...",
  "client_id": "..."
}
```

**额度用尽**：`consume()` 返回 `allowed=False` 且不计数，handler 回 429，
`error` 文案由 `quota_exceeded_message()` 按 `limit` 生成（改配置不用改代码）：

```json
{
  "error": "今天的 100 个问题额度已经用完了，明天再来吧",
  "quota": {"date": "2026-12-25", "used": 100, "limit": 100, "remaining": 0}
}
```

**退款**：菜单轮 / 未识别游戏 / 超时 / 异常这些没调 LLM 的轮次不该计费，
handler 在对应分支调 `quota.refund()` 把 count 退回去（见 `api_server.py`
的 `NON_LLM_ROUTES` 判断与各 except 分支）。流式接口（`/api/ask/stream`）
同理，额度状态走 SSE 的 `done` / `error` 事件带给前端。

一轮请求里的调用时序：

```
请求进来 → consume()      扣 1 次，写盘；超限直接 429
         → ask()          调 LLM 干活
         ├─ 正常且是真实问答     → 不动额度
         ├─ 菜单/未识别（没烧 token）→ refund() 退回
         └─ 超时/异常             → refund() 退回
```

## 1. threading.Lock ≈ C++ 的 std::mutex

`DailyQuota` 用一把 `threading.Lock` 包住 `_state` 的「读-改-写」与文件写盘。
本质就是互斥锁：CPython 在 POSIX 上底层就是包了一层 `pthread_mutex`，作用与
`std::mutex` + `lock_guard` 相同——同一时刻只允许一个线程进临界区。

### 对应关系速查

| Python | C++ | 说明 |
|---|---|---|
| `with lock:` | `std::lock_guard<std::mutex> g(m);` | 作用域守卫，出作用域自动释放 |
| `lock.acquire()` / `release()` | `m.lock()` / `m.unlock()` | 手动版，需自套 try/finally |
| `threading.Lock` | `std::mutex` | 不可重入，同线程二次 acquire 死锁 |
| `threading.RLock` | `std::recursive_mutex` | 可重入，但要计数配对，更重 |

### 不可重入引发的拆手法

`threading.Lock` 同一线程第二次 `acquire()` 直接死锁。`DailyQuota` 因此拆出
`status_unlocked()`：`consume()`/`refund()` 已持锁，内部调无锁版本；对外暴露
加锁的 `status()`：

```python
def consume(self):
    with self._lock:
        ...
        return True, self.status_unlocked()   # 已持锁，不能再调加锁的 status()
```

C++ 里对应「私有 xxx_unlocked + 公有 xxx 持锁转发」，或换
`recursive_mutex`——选前者更轻，且让持锁状态在代码里显式可见。

## 2. with + 锁 = RAII 效果

`with` 语句是 Python 实现 RAII 的标准手段，语义与 C++ 栈对象析构一一对应：

```python
with self._lock:          # __enter__()  → acquire()
    ...临界区...
# 出 with 块 → __exit__() → release()
```

```cpp
{
    std::lock_guard<std::mutex> g(m);  // 构造 → lock()
    ...临界区...
}  // 析构 → unlock()
```

两个核心保证两边等价：

1. **释放时机由词法作用域决定**，是确定性的，不依赖 Python GC
   （GC 只管内存回收，时机不确定，与资源释放无关）。
2. **异常安全**：临界区抛异常，栈展开时解释器照样调 `__exit__()`，
   锁不泄漏——等价于 C++ 栈展开调局部对象析构。`with` 展开后就是
   `acquire()` + `try/finally: release()`，只是不用手写。

细微差别：C++ RAII 是「任何对象出作用域都析构」，跟着生命周期走；Python 的
`with` 只对实现了上下文管理器协议（`__enter__`/`__exit__`）的对象生效，
是协议约定而非普适的生命周期保证。就「锁/文件/连接的确定释放」而言效果等价
（`with open(...)`、连接池 `with pool.connection()` 同理）。

### 扩展：上下文管理器完整机制（脱离业务的纯 Python 协议）

定义：**「进入代码块时自动准备、离开代码块时（无论正常还是抛异常）自动收尾」的协议**。
加锁、开关文件、计时、事务、临时改配置再还原——凡「成对动作」都适合。

#### A. 原型：类实现 `__enter__` / `__exit__`

```python
class Timer:
    def __enter__(self):
        self.start = 10.0
        return self                      # return 什么，with ... as 就拿到什么

    def __exit__(self, exc_type, exc_val, tb):
        # exc_type 异常类型 / exc_val 异常实例 / tb 堆栈；正常离开时三者全为 None
        print(f"__exit__ 执行，exc_type={exc_type}")
        return False                     # False/None = 不吞异常；True = 吞掉异常
```

四条核心规则：

1. **`as` 接到的值 = `__enter__` 的返回值**，不一定是 `self`：
   若 `__enter__` 写 `return "宝贝"`，则 `with Box() as x:` 里 `x` 就是 `"宝贝"`。
   `__enter__` 若返回 `self`，`as` 变量自然就是该类实例。
2. **`__exit__(self, exc_type, exc_val, tb)` 固定收三个位置参数**（形参名任意）：
   正常结束全 `None`；块内抛异常则填上异常类型、实例、堆栈，可在收尾处分类处理。
3. **`__exit__` 返回值控制异常去留（抑制异常机制）**：
   | `__exit__` 返回 | 效果 |
   |---|---|
   | `False` 或 `None`（不写 return 默认 None） | 不拦截：收尾后原异常继续往外抛 |
   | `True` | **吞掉异常**：出 `with` 块后程序继续往下跑（块内 raise 之后的行仍跳过） |

   只吞指定异常的标准写法：
   ```python
   def __exit__(self, exc_type, exc_val, tb):
       if exc_type is TimeoutError:
           return True
       return False                 # 其它异常原样放行
   ```

4. **块内提前 `return` 也会触发清理**：`with` 内写 `return` 时，`__exit__` 在函数真正返回前
   照常执行完毕。

#### B. 语法糖：`@contextmanager` + `yield`（日常最常用）

```python
from contextlib import contextmanager

@contextmanager
def demo():
    resource = {"状态": "已打开"}
    try:
        yield resource                 # 把值交给 with ... as
    finally:
        print("清理执行")              # 无论块里正常、异常还是 return 都跑

with demo() as r:                      # 只能在 with 块里使用一次（生成器消耗完即失效）
    ...
```

**生成器如何被驱动成上下文管理器**：装饰器替你做了三件事——
1. 进 `with` 调 `next(gen)`：函数跑到 `yield` 暂停，`yield` 后的值交给 `as`；
2. 正常出 `with` 再调 `next(gen)`：从 `yield` 往下跑完（`finally` 执行）；
3. **块内抛异常出 `with` 时，框架用 `gen.throw(异常)` 把异常「扔回」到 `yield` 那一行炸开！**

理解了第 3 点，就懂了两种写法的差别：

- **只清理不吞异常（`try: yield ... finally: ...`）**：异常从 `yield` 行冒出 → 执行 `finally` →
  没有被 `except` 捕获 → 异常继续向外抛。**最常用、最安全默认**；
- **处理/吞掉块内异常（`try: yield ... except ValueError as e: ...`）**：
  `except` 抓到的是 **with 块里面抛出的异常**！若分支里不重新 `raise`，生成器函数正常结束
  = 异常被吞掉（等价于类版 `return True`）；只想处理一部分，分支末尾写裸 `raise` 放行其余的。
- 对比记忆：类版 `return True` 的「吞掉」在生成器版里就是 `except` 里「不 re-raise」。

#### C. 异步双胞胎：只差前缀和关键字

| | 同步 | 异步 |
|---|---|---|
| 装饰器 | `@contextmanager`（`contextlib`） | `@asynccontextmanager`（`contextlib`） |
| 类方法 | `__enter__` / `__exit__` | `async def __aenter__` / `async def __aexit__` |
| 使用 | `with cm() as x:` | `async with cm() as x:`（只能写在 `async def` 里） |

返回值/吞异常语义与同步版**完全一致**。需要异步版的理由：清理本身可能是异步操作
（如释放异步连接、cancel 后 `await task`），同步 `__exit__` 里不能写 `await`，
所以用 `async def __aexit__` / `@asynccontextmanager` 的异步 `finally`（可 `await`）。

#### D. 常用组合与标准库工具

- 一行多个管理器：`with open(a) as f1, open(b) as f2:`（Python 3.10+ 可圆括号换行写）——
  从左到右依次进入，从右到左逆序退出；
- 自己重入复用注意：裸 `@contextmanager` 生成器是一次性的，不能把同一个 cm 对象跨两次
  `with` 复用（需要多次进入就用工厂函数/类实现协议，或每次调函数新建）；
- `contextlib.suppress(ValueError)`：现成的吞指定异常管理器；
- `contextlib.closing(obj)`：给只有 `.close()` 没实现协议的对象套上 `with`；
- `contextlib.ExitStack`：动态循环 `stack.enter_context(cm)` 堆任意多个上下文，
  最后统一 `stack.close()`（或 `with ExitStack() as stack:`）按逆序全部退出——适合
  「按运行期条件创建 N 个资源」的场景（前文 pytest 测试管理多个 TestClient 用过）。

#### E. `with ... as x:` 的变量出了 `with` 还能用吗？（合法性与最佳实践）

**合法，有官方语言参考明确定义**。Python 语言参考 §8.5 给出等价展开
（[官方原文](https://docs.python.org/3/reference/compound_stmts.html#the-with-statement)，源自 PEP 343）：

```python
manager = (EXPRESSION)
enter = manager.__enter__
exit = manager.__exit__
value = enter()
hit_except = False
try:
    TARGET = value          # 关键：就是一句普通的赋值语句，不包任何新作用域！
    SUITE
except:
    hit_except = True
    if not exit(*sys.exc_info()):
        raise
finally:
    if not hit_except:
        exit(None, None, None)
```

- **作用域规则**：官方教程 §9.2 与 PEP 227——Python 只按 module / function（含外层函数）
  / class / 推导式划分作用域；`if`、`for`、`while`、`try`、`with` 的缩进只控制执行流，
  **不创建命名空间**。`as x` 赋值进的就是当前函数局部作用域（[教程原文](https://docs.python.org/3/tutorial/classes.html#python-scopes-and-namespaces)）。
- 自验小技巧：块里赋值后未走到赋值的路径在块外读它，抛的是 **`UnboundLocalError`**
  （"cannot access local variable..."）而不是 `NameError`——证明编译器已把它编为函数局部变量。
- **最佳实践分界**：
  - ✅ **带纯值/快照出来用**：如 `with open(...) as f: data = f.read()` 出来用 `data`，
    或 `async with quota_billing(...) as bill:` 出来后用 `bill.quota_status`（最终结算快照）。
  - ❌ **带已关闭/已释放的资源本体出来继续操作**：如出 `with` 后还调 `f.read()`（文件已关）。
  - ⚠️ **避免条件分支才赋值、分支外裸用**（`if cond: x=1` 后外面用 `x`）——静态工具会报
    `possibly-unbound-variable`。而顺序执行的 `async with ... as bill` 能走到下一行就必然
    已绑定（未绑定的情形均已抛异常离开函数），连 lint 都不会告警。

## 3. 有 GIL 为什么还要锁

GIL 只保证**单个字节码**原子，不保证一段逻辑原子。以 `consume()` 为例，
假设额度只剩 1（count=99, limit=100），两个请求线程交错执行：

```
线程 A                          线程 B
读 count=99，检查 99<100 ✔
                                读 count=99，检查 99<100 ✔   ← 都通过了检查
count += 1 → 100，写盘
                                count += 1 → 101，写盘       ← 超发 1 次
```

即经典 check-then-act 竞态：「检查」和「+1」之间 GIL 随时可能切换线程
（写文件还涉及 I/O，更是切换高发点）。结果：额度 100 实际放行了 101 次。
GIL 挡不住这种交错，必须用锁把「检查+计数+写盘」变成一个整体。

## 4. 单线程事件循环里加锁是防御性的

本项目 `api_server.py` 是 aiohttp 单线程事件循环，协程只在 `await` 点让出，
而 `consume()`/`refund()` 内部无 `await`，理论上不会交错——但锁让这段代码
不依赖「调用方恰好单线程」这个前提：pytest 起多线程压测、未来改多 worker，
计数依然正确。开销纳秒级，几乎免费。

## 5. 附：写盘为什么用「临时文件 + os.replace」

与锁正交的另一层保护。直接 `open(path, "w")` 写 JSON，进程写到一半被 kill
会留下半个文件，下次 `_load()` 解析失败（虽然有兜底从头计数，但额度记录丢了）。
改成：

```python
tmp.write_text(json.dumps(self._state, ...))
os.replace(tmp, self._path)   # POSIX 原子重命名：要么旧文件，要么新文件
```

读者任意时刻看到的都是完整的一份。这是持久化小状态文件的通用模式
（redis 的 AOF rewrite、SQLite 的 WAL 切换都是同思路的亲戚）。
