# tests/fastapi_server/test_quota_billing.py
# 纯业务组件单测：不启动 TestClient、不走 HTTP、不依赖 client fixture。
# 测试对象：server/services/quota_billing.py 的 quota_billing 异步上下文管理器。

import asyncio
from pathlib import Path

import pytest

from server.errors import QuotaExceeded
from server.services.quota import DailyQuota
from server.services.quota_billing import quota_billing, NON_LLM_ROUTES


class SpyQuota(DailyQuota):
    """在真 DailyQuota 基础上额外记录 refund 被调用的次数。

    为什么用 Spy 而不只看 count 数字：在 limit=0 的计数器上即使误调了 refund()，
    count 也是 max(0, 0-1) = 0——只看数字看不出「多调了退款」这个行为错误。
    子类 Spy（≈ 简化版 mock）直接记调用次数，行为断言更精确。
    """

    def __init__(self, path: Path, limit: int = 100):
        super().__init__(path, limit=limit)
        self.refund_calls = 0

    def refund(self, n: int = 1) -> dict:
        self.refund_calls += 1
        return super().refund(n)


# 测试写法约定：普通同步 def test_xxx() 内部用 asyncio.run(协程()) 驱动异步场景——
# 不依赖 pytest-asyncio 插件，每个场景独享一个新事件循环，互不串状态。

def test_agent_success_keeps_charge(tmp_path):
    async def scenario():
        q = SpyQuota(tmp_path / "q.json")
        meta = {"route": "agent"}

        async with quota_billing(q, meta) as bill:
            # 进入 async with 时就应该已经扣过 1 次额度了
            assert q.status()["used"] == 1

        # 块正常结束且是真实 LLM 路由（agent）：不退款
        assert q.status()["used"] == 1
        assert bill.quota_status["used"] == 1      # 交出的快照与真实对象一致
        assert q.refund_calls == 0                 # 一次 refund 都没调过
    asyncio.run(scenario())


def test_exhausted_raises_without_calling_refund_or_entering_body(tmp_path):
    async def scenario():
        q = SpyQuota(tmp_path / "q.json", limit=0)
        body_ran = False

        with pytest.raises(QuotaExceeded):
            async with quota_billing(q, {}):
                body_ran = True                    # 拒绝进入时不应执行到块内

        assert body_ran is False
        assert q.status()["used"] == 0             # consume 超限不计数
        assert q.refund_calls == 0                 # 没扣费就不该退款（consume 阶段 raise 在 yield 之前）
    asyncio.run(scenario())


@pytest.mark.parametrize("route", ["menu", "unknown", "error"])
def test_non_llm_route_refunds_and_restores_snapshot(tmp_path, route):
    # parametrize 展开 3 个独立测试；起点特意预置 used=5 而不是 0，
    # 验证「退款是退回本步前的水平，不是清零」。
    assert "menu" in NON_LLM_ROUTES               # 顺便确认契约常量包含三种非 LLM 路由

    async def scenario():
        q = SpyQuota(tmp_path / "q.json")
        for _ in range(5):
            q.consume()                          # 进入前已有 5 次用量

        meta = {"route": route}                  # 共享同一个 dict 引用，组件退出时直接读它
        async with quota_billing(q, meta) as bill:
            assert q.status()["used"] == 6       # 块内处于已扣费状态（5→6）

        assert q.status()["used"] == 5           # 退回到进入前的 5
        assert bill.quota_status["used"] == 5    # 且 bill.quota_status 已被更新为退款后的快照
        assert q.refund_calls == 1               # 恰好退一次
    asyncio.run(scenario())


def test_exception_refunds_and_reraises_original_error(tmp_path):
    async def scenario():
        q = SpyQuota(tmp_path / "q.json")
        meta = {}

        # match="LLM down"：确保抛出去的还是原来那个 RuntimeError 原异常，
        # 不是被上下文管理器吞掉或替换成了别的错误类型
        with pytest.raises(RuntimeError, match="LLM down"):
            async with quota_billing(q, meta):
                raise RuntimeError("LLM down")

        assert q.status()["used"] == 0
        assert q.refund_calls == 1               # 异常分支同样只退一次，绝不重复退款
    asyncio.run(scenario())


def test_cancelled_error_still_refunds(tmp_path):
    async def scenario():
        q = SpyQuota(tmp_path / "q.json")

        # asyncio.CancelledError 继承自 BaseException 而不是 Exception！
        # 若实现里用 except Exception 捕获处理退款，这一支会直接漏掉——
        # 用 finally 结算则天然覆盖它。这条测试就是钉死「取消信号也要退款且继续抛」。
        with pytest.raises(asyncio.CancelledError):
            async with quota_billing(q, {}):
                raise asyncio.CancelledError()

        assert q.status()["used"] == 0
        assert q.refund_calls == 1
    asyncio.run(scenario())
