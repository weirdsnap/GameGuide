import pytest
from fastapi.testclient import TestClient
from server.main import app
from server.deps import get_quota, get_config

@pytest.fixture
def client(tmp_path):
    from server.services.quota import DailyQuota
    fake_quota = DailyQuota(tmp_path / "quota.json", limit=100)
    app.dependency_overrides[get_quota] = lambda: fake_quota
    with TestClient(app) as c:        # ← with 块才会触发 lifespan 跑起来！
        c.test_quota = fake_quota     # 测试函数里想直接查计数方便
        yield c
    app.dependency_overrides.clear()  # 测试完清干净，防止漏到下一个测试