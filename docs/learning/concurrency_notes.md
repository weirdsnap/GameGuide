# Python 并发学习笔记

> 个人速查用，随学习进度持续补充。素材来自 `server/services/quota.py`
> （`DailyQuota` 的锁与持久化设计）。FastAPI 笔记在 `fastapi_notes.md`，
> 架构决策在 `architecture_notes.md`。

---

## 1. threading.Lock ≈ C++ 的 std::mutex

`DailyQuota`（全局每日额度计数器）用一把 `threading.Lock` 包住 `_state` 的
「读-改-写」与文件写盘。本质就是互斥锁：CPython 在 POSIX 上底层就是包了一层
`pthread_mutex`，作用与 `std::mutex` + `lock_guard` 相同——同一时刻只允许
一个线程进临界区。

### 对应关系速查

| Python | C++ | 说明 |
|---|---|---|
| `with lock:` | `std::lock_guard<std::mutex> g(m);` | 作用域守卫，出作用域自动释放 |
| `lock.acquire()` / `release()` | `m.lock()` / `m.unlock()` | 手动版，需自套 try/finally |
| `threading.Lock` | `std::mutex` | 不可重入，同线程二次 acquire 死锁 |
| `threading.RLock` | `std::recursive_mutex` | 可重入，但要计数配对，更重 |

### 不可重入引发的拆分手法

`threading.Lock` 同一线程第二次 `acquire()` 直接死锁。`DailyQuota` 因此拆出
`status_unlocked()`：`consume()`/`refund()` 已持锁，内部调无锁版本；对外暴露
加锁的 `status()`。C++ 里对应「私有 xxx_unlocked + 公有 xxx 持锁转发」，或
换 `recursive_mutex`——选前者更轻，且让持锁状态在代码里显式可见。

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

GIL 只保证**单个字节码**原子，不保证一段逻辑原子。`consume()` 里的
「检查 count < limit → count += 1 → 写文件」是多步操作，两个线程可交错
（都通过检查后各自 +1），即经典 check-then-act 竞态，GIL 挡不住，必须显式锁。

## 4. 单线程事件循环里加锁是防御性的

本项目 `api_server.py` 是 aiohttp 单线程事件循环，协程只在 `await` 点让出，
而 `consume()`/`refund()` 内部无 `await`，理论上不会交错——但锁让这段代码
不依赖「调用方恰好单线程」这个前提：pytest 起多线程压测、未来改多 worker，
计数依然正确。开销纳秒级，几乎免费。
