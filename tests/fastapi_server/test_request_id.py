# tests/fastapi_server/test_request_id.py
# 责任区：request_id 中间件的「生成 / 回显 / 每次独立 / 全错误通道一致」契约。
# 设计原理见 docs/learning/fastapi_notes.md §8「request_id 设计原理深挖」。

import pytest


def test_200_has_12_hex_request_id_header(client):
    # 打最简单的 GET /api/status：它不碰 LLM，天然无外部成本。
    resp = client.get("/api/status")

    # 【保纯 Red 技巧】用 .get() 而不是 resp.headers["x-request-id"]：
    # 中间件未实现时这里拿到 None → 报干净的 AssertionError: assert (None is not None)；
    # 若用 [] 下标则会抛 KeyError——那是测试代码先崩了，没走到真正的契约断言。
    # httpx 的响应头对象大小写不敏感，所以 x-request-id / X-Request-Id 都能取到。
    rid = resp.headers.get("x-request-id")

    assert rid is not None and len(rid) == 12
    # 为什么用字符遍历检查 hex 而不用 int(rid, 16)？
    # 因为 int("xyz", 16) 会抛 ValueError（同样污染断言失败形态），字符遍历失败只会是 AssertionError。
    assert all(ch in "0123456789abcdef" for ch in rid)


def test_incoming_request_id_is_echoed(client):
    # 传自定义请求头的方式：client.get(..., headers={...})。
    # 对应契约：「客户端传了非空 X-Request-Id 就原样回用」，便于前后端/网关链路对账。
    # 注：trace-abc-001 本身也是合法安全字符，未来加「白名单过滤」后这条依然该过。
    resp = client.get("/api/status", headers={"X-Request-Id": "trace-abc-001"})

    assert resp.headers.get("x-request-id") == "trace-abc-001"


def test_two_requests_get_different_ids(client):
    # 防的实现偷懒：把 uuid 写在模块顶层只算一次（全局常量），或错误地放进 app.state 共享。
    # 正确做法是每次请求进中间件时现生成，存在请求私有的 request.state 里。
    r1 = client.get("/api/status")
    r2 = client.get("/api/status")

    assert r1.headers.get("x-request-id") != r2.headers.get("x-request-id")


def test_400_and_404_error_body_id_matches_header(client):
    # 这两条请求都进不了 handler：400 在 pydantic 入参校验阶段被拦，404 在路由匹配阶段失败。
    # 它们的存在证明：request_id 必须在「handler 之前」的中间件里写入 request.state，
    # 内层 ExceptionMiddleware 里的异常处理器才能通过 request.state 读到同一个值。
    r400 = client.post("/api/ask", json={"question": "   "})
    r404 = client.get("/api/not-exist-xyz")

    for resp in (r400, r404):
        rid = resp.headers.get("x-request-id")
        assert rid is not None and len(rid) == 12
        # 双位置一致断言：响应头 == ErrorOut.request_id。
        # 用户侧报错只看 body 能拿到单号，运维 curl/网关看响应头也能拿到同一个单号。
        body_rid = resp.json().get("request_id")
        assert body_rid == rid


def test_429_business_error_body_id_matches_header(client, tmp_path):
    from server.main import app
    from server.deps import get_quota
    from server.services.quota import DailyQuota

    # 三条错误通道里最特别的一条：429 业务异常走的是自研 AppError 处理器（errors.py），
    # 和上面的 HTTPException(404) 处理器、RequestValidationError(400) 处理器是三份独立代码，
    # 所以每条通道都值得各写一条测试确认它们读的都是 request.state.request_id。
    # 用 limit=0 计数器让额度在第一道门就拒绝，无需 monkeypatch 假 LLM（压根走不到 ask）。
    q0 = DailyQuota(tmp_path / "zero.json", limit=0)
    # 临时 override：清理靠 client fixture 退出时的 app.dependency_overrides.clear()，
    # 因此本测试签名里必须保留 client 参数。
    app.dependency_overrides[get_quota] = lambda: q0

    resp = client.post("/api/ask", json={"question": "任意问题"})

    assert resp.status_code == 429
    assert resp.json().get("code") == "quota_exceeded"  # 确认确实是业务额度 429，而非限速 429
    assert resp.json().get("request_id") == resp.headers.get("x-request-id")
    assert resp.json().get("request_id") is not None


def test_empty_request_id_header_is_treated_as_missing(client):
    # 契约里写的是「非空则原样用」，空字符串 "" 属于「没给有效值」→ 应当服务端新生成 12 位 id。
    # 实现提示：Python 的 or 对空字符串 "" 是假值短路，(headers.get(...) or "") 可天然处理这条。
    resp = client.get("/api/status", headers={"X-Request-Id": ""})
    rid = resp.headers.get("x-request-id")
    assert rid is not None and len(rid) == 12


# 原 strict xfail 欠条已于 2026-12-29 兑现转正（补上 errors.py 的 Exception 兜底处理器后 XPASS）：
def test_unhandled_exception_500_also_has_request_id(client):
    # 【历史注释：strict=True 欠条模式】原测试预期失败（XFAIL），套件整体不算失败；
    # 一旦未来实现到位，它会通过并变成 XPASS——而 strict=True 会把 XPASS 判为 FAIL，
    # 强制提醒你回来删掉 @pytest.mark.xfail 这行装饰器，把欠条变成永久回归守卫。
    from server.main import app
    from server.deps import get_client_ip

    def crash_ip():
        raise RuntimeError("模拟依赖层未捕获崩溃")

    # 【绕过 handler 内部防线】为什么不能 monkeypatch ask 抛 RuntimeError？
    # 因为 ask 被 handler 里的 try/except Exception 包着，会被接住转成 AppError（走正常异常处理器）。
    # 而 get_client_ip 在 handler 执行之前的 Depends 解析阶段运行，异常发生在 handler 的 try 之外，
    # 直接穿透到 Starlette 最外层的 ServerErrorMiddleware——这才真正模拟了「未捕获异常」。
    app.dependency_overrides[get_client_ip] = crash_ip

    # 【TestClient 特有开关】默认 raise_server_exceptions=True。
    # 两个连环真相（Starlette 设计如此）：
    #   ① 即使注册了 Exception 兜底处理器，ServerErrorMiddleware 也是「先调用 handler 发送 500 响应，
    #      然后故意再次 raise exc」——生产里 uvicorn 接住它只记日志（用户早已收到 500 JSON）；
    #      测试里只有 raise_server_exceptions=False 时，TestClient 的 transport 才会吞掉这次二次抛出。
    #   ② 开关必须传给构造函数 TestClient(app, raise_server_exceptions=False)（由 __init__ 同步给内部 transport）；
    #      在已建好的实例上写 client.raise_server_exceptions = False 只改了外层属性，transport 根本读不到！
    from fastapi.testclient import TestClient

    with TestClient(app, raise_server_exceptions=False) as c:
        resp = c.post("/api/ask", json={"question": "hi"})

    assert resp.status_code == 500
    assert resp.headers.get("x-request-id") is not None
    assert resp.json().get("request_id") == resp.headers.get("x-request-id")
