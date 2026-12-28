# tests/fastapi_server/test_ask.py 顶部
import time
from server.main import app
from server.deps import get_config, get_quota
from server.services.quota import DailyQuota

class FakeAsk:
    """可控的假 LLM：用 mode 决定扮演哪种结局，calls 记录被调了几次、收到什么。"""

    def __init__(self, mode="agent"):
        self.mode = mode          # "agent" 正常问答 | "menu" 菜单轮 | "timeout" 慢死 | "boom" 抛异常
        self.calls = []           # 每次被调记一条 (question, history)

    def __call__(self, question, history=None, verbose=False, meta=None):
        self.calls.append((question, history))
        if self.mode == "menu":
            meta["route"] = "menu"
            return "请选择游戏菜单"
        if self.mode == "timeout":
            time.sleep(0.5)       # 配合 0.05s 超时必然超时
        if self.mode == "boom":
            raise RuntimeError("模拟 DeepSeek 挂了")
        meta["route"] = "agent"   # 默认正常 agent
        return "这是假答案：螳螂爪在真菌荒地"

def override_cfg(**kw):
    """辅助函数，更新config修改限制让测试更易触发"""
    base = {
        "rate_limit_per_min": 1000, "rate_limit_per_day": 10000,
        "daily_quota": 100, "request_timeout": 10,
        "trusted_proxies": ["127.0.0.1", "::1"],
    }
    cfg = {**base, **kw}
    app.dependency_overrides[get_config] = lambda: cfg

def test_noemal_ask_should_cost_one_quota(client, monkeypatch):
    fake = FakeAsk("agent")
    monkeypatch.setattr("server.routers.ask.ask", fake)

    # 用历史传参顺便验证 handler 有没有把模型转成 list[dict] 传给 ask
    resp = client.post("/api/ask", json={
        "question": "螳螂爪在哪",
        "history": [{"role": "user", "content": "上一句"}, {"role": "assistant", "content": "上一答"}],
    })

    # ---- 断言：响应契约 + 真实计数器状态 + 传给下游的参数 ----
    assert resp.status_code == 200
    body = resp.json()
    assert body["answer"] == "这是假答案：螳螂爪在真菌荒地"
    assert body["quota"]["used"] == 1
    assert client.test_quota.status()["used"] == 1     # 响应快照和真实对象一致
    assert len(body["turn_id"]) == 12
    assert fake.calls == [("螳螂爪在哪", [{"role": "user", "content": "上一句"}, {"role": "assistant", "content": "上一答"}])]


def test_menu_ask_refunds_quota(client, monkeypatch):
    fake = FakeAsk("menu")
    monkeypatch.setattr("server.routers.ask.ask", fake)
    resp = client.post("/api/ask", json={"question": "你好"})
    assert resp.status_code == 200
    assert resp.json()["quota"]["used"] == 0
    assert client.test_quota.status()["used"] == 0


def test_quota_exhausted_returns_429(client, monkeypatch, tmp_path):
    fake = FakeAsk("agent")
    monkeypatch.setattr("server.routers.ask.ask", fake)
    zero_quota = DailyQuota(tmp_path / "q0.json", limit=0)
    app.dependency_overrides[get_quota] = lambda: zero_quota
    resp = client.post("/api/ask", json={"question": "螳螂爪在哪"})
    assert resp.status_code == 429
    assert resp.json()["code"] == "quota_exceeded"
    assert zero_quota.status()["used"] == 0
    assert fake.calls == []


def test_timeout_refunds_quota(client, monkeypatch):
    fake = FakeAsk("timeout")
    monkeypatch.setattr("server.routers.ask.ask", fake)
    override_cfg(request_timeout=0.05)
    resp = client.post("/api/ask", json={"question": "螳螂爪在哪"})
    assert resp.status_code == 504
    assert resp.json()["code"] == "http_504"
    assert client.test_quota.status()["used"] == 0
    assert len(fake.calls) == 1


def test_exception_refunds_quota(client, monkeypatch):
    fake = FakeAsk("boom")
    monkeypatch.setattr("server.routers.ask.ask", fake)
    resp = client.post("/api/ask", json={"question": "螳螂爪在哪"})
    assert resp.status_code == 500
    assert resp.json()["error"] == "处理请求时出错"
    assert resp.json()["code"] == "internal_error"
    assert "Traceback" not in resp.json()["error"]
    assert client.test_quota.status()["used"] == 0


def test_rate_limit_blocks_before_quota_consume(client, monkeypatch):
    fake = FakeAsk("agent")
    monkeypatch.setattr("server.routers.ask.ask", fake)
    override_cfg(rate_limit_per_min=2)
    r1 = client.post("/api/ask", json={"question": "问题1"})
    r2 = client.post("/api/ask", json={"question": "问题2"})
    r3 = client.post("/api/ask", json={"question": "问题3"})
    assert r1.status_code == 200 and r2.status_code == 200
    assert r3.status_code == 429
    assert r3.json()["code"] == "rate_limited"
    assert client.test_quota.status()["used"] == 2
    assert len(fake.calls) == 2


def test_invalid_input_returns_400_without_charge(client, monkeypatch):
    fake = FakeAsk("agent")
    monkeypatch.setattr("server.routers.ask.ask", fake)
    r1 = client.post("/api/ask", json={"question": "   "})
    r2 = client.post("/api/ask", content=b"not-json", headers={"Content-Type": "application/json"})
    assert r1.status_code == 400 and r2.status_code == 400
    assert client.test_quota.status()["used"] == 0
    assert fake.calls == []