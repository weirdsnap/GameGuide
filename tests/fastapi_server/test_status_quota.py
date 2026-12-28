from server.services.quota import DailyQuota
from server.deps import get_quota
from server.main import app


def test_quota_endpoint_returns_current_status(client, tmp_path):

    q = DailyQuota(tmp_path / "q.json", limit=10)
    for _ in range(3):
        q.consume()                                # 预先扣掉 3 次
    app.dependency_overrides[get_quota] = lambda: q  # 覆盖 client fixture 里 limit=100 的那个

    resp = client.get("/api/quota")

    assert resp.status_code == 200                  # 当前未实现 → 会 404，红在 `assert 404 == 200` ✅
    body = resp.json()
    assert body["used"] == 3
    assert body["limit"] == 10
    assert body["remaining"] == 7
    assert set(body.keys()) == {"date", "used", "limit", "remaining"}


def test_quota_endpoint_does_not_consume(client):
    before = client.test_quota.status()["used"]
    resp = client.get("/api/quota")
    assert resp.status_code == 200
    assert client.test_quota.status()["used"] == before