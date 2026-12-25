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
