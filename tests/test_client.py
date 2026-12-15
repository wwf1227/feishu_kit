import asyncio

from feishu_kit import AsyncClient
from feishu_kit.models import Range
from feishu_kit.token import DEFAULT_BASE_URL


class FakeResponse:
    def __init__(self, payload):
        self.status = 200
        self._payload = payload

    async def json(self, content_type=None):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeSession:
    def __init__(self, payloads):
        self.calls = []
        self._payloads = list(payloads)
        self.closed = False

    def _record(self, method, url, **kw):
        self.calls.append({"method": method, "url": url, **kw})
        return FakeResponse(self._payloads.pop(0) if self._payloads else {"code": 0, "data": {}})

    def get(self, url, **kw):
        return self._record("GET", url, **kw)

    def post(self, url, **kw):
        return self._record("POST", url, **kw)

    def put(self, url, **kw):
        return self._record("PUT", url, **kw)

    async def close(self):
        self.closed = True


TOKEN_PAYLOAD = {"code": 0, "tenant_access_token": "tok", "expire": 7200}


def _client(payloads):
    c = AsyncClient("id", "secret")
    session = FakeSession([TOKEN_PAYLOAD] + payloads)
    c._session = session  # 测试注入，避免真建连接
    return c, session


def _fake_session_factory(monkeypatch, created):
    """把 aiohttp.ClientSession 顶替成一个假会话工厂，返回该工厂类。

    建出来的假会话必须能真的收发请求（先 token 后一次读），否则 token
    取不到，就测不出「先建 session 再取 token」这件事。构造参数收集进
    `created`，便于断言只建了一个 session。
    """

    class FakeSessionFactory(FakeSession):
        def __init__(self, **kw):
            created.append(kw)
            super().__init__(
                [
                    TOKEN_PAYLOAD,
                    {"code": 0, "data": {"valueRange": {"values": [["a"]]}}},
                ]
            )

    monkeypatch.setattr("feishu_kit.client.aiohttp.ClientSession", FakeSessionFactory)
    return FakeSessionFactory


def test_read_range_accepts_string_range():
    client, session = _client([{"code": 0, "data": {"valueRange": {"values": [["a"]]}}}])
    rows = asyncio.run(client.read_range("TBL", "IiRzvw!A1:K101"))
    assert rows == [["a"]]
    assert session.calls[1]["url"].endswith("/values/IiRzvw!A1:K101")


def test_write_range_sends_string_range():
    client, session = _client([{"code": 0, "data": {}}])
    asyncio.run(client.write_range("TBL", "S!A1:A1", [["a"]]))
    assert session.calls[1]["method"] == "PUT"
    assert session.calls[1]["json"]["valueRange"]["range"] == "S!A1:A1"


def test_read_range_accepts_range_object():
    client, session = _client([{"code": 0, "data": {"valueRange": {"values": [["a"]]}}}])
    asyncio.run(client.read_range("TBL", Range.box("IiRzvw", first_col="A", last_col="K", first_row=1, last_row=101)))
    assert session.calls[1]["url"].endswith("/values/IiRzvw!A1:K101")


def test_token_is_fetched_once_across_calls():
    client, session = _client(
        [
            {"code": 0, "data": {"valueRange": {"values": []}}},
            {"code": 0, "data": {"valueRange": {"values": []}}},
        ]
    )
    asyncio.run(client.read_range("TBL", "S!A1:A1"))
    asyncio.run(client.read_range("TBL", "S!A1:A1"))

    token_calls = [c for c in session.calls if "tenant_access_token" in c["url"]]
    assert len(token_calls) == 1


def test_upload_image_passes_base64():
    import base64

    client, session = _client([{"code": 0, "data": {}}])
    asyncio.run(client.upload_image("TBL", Range.cell("S", row=2, column="K"), b"\x89PNG"))
    assert base64.b64decode(session.calls[1]["json"]["image"]) == b"\x89PNG"


def test_sheet_meta_returns_data():
    client, _ = _client([{"code": 0, "data": {"sheets": [{"sheetId": "abc"}]}}])
    assert asyncio.run(client.sheet_meta("TBL")) == {"sheets": [{"sheetId": "abc"}]}


def test_context_manager_closes_session():
    """注入必须在 __aenter__ 之前，否则 __aenter__ 会先建出真实 session
    再被覆盖，泄漏一个未关闭的连接。"""

    async def run():
        c = AsyncClient("id", "secret")
        fake = FakeSession([TOKEN_PAYLOAD])
        c._session = fake  # __aenter__ 见到 _session 非空会沿用，不会真建连接
        async with c:
            pass
        return fake

    assert asyncio.run(run()).closed is True


def test_aclose_releases_auto_created_session(monkeypatch):
    """不用 async with 时，aclose() 必须释放自动建出的 session"""

    created = []
    factory = _fake_session_factory(monkeypatch, created)

    client = AsyncClient("id", "secret")
    assert client._session is None
    asyncio.run(client.read_range("TBL", "S!A1:A1"))  # 首次调用自动建 session
    auto = client._session
    assert isinstance(auto, factory) and auto.closed is False

    asyncio.run(client.aclose())
    assert auto.closed is True
    assert client._session is None


def test_session_reference_released_even_if_close_raises():
    """close() 抛异常时也不许把 _session 留在非 None 上。

    否则同步门面的 close() 早已把 _loop 置空，下次 close() 撞上
    `if self._loop is None: return` 直接返回，那个 session 再也没人释放，
    aiohttp 会报 Unclosed client session。故 __aexit__ 必须先摘引用再关闭。
    """

    class ExplodingClose(FakeSession):
        async def close(self):
            raise RuntimeError("close 失败")

    async def run():
        c = AsyncClient("id", "secret")
        c._session = ExplodingClose([TOKEN_PAYLOAD])
        try:
            await c.aclose()
        except RuntimeError:
            pass
        return c

    assert asyncio.run(run())._session is None


def test_default_base_url_is_open_feishu():
    assert AsyncClient("id", "secret").base_url == DEFAULT_BASE_URL


def test_methods_work_without_context_manager(monkeypatch):
    """首次调用必须自动建 session，且 session 不能先于 token 被读成 None"""
    created = []
    _fake_session_factory(monkeypatch, created)

    client, _ = _client([{"code": 0, "data": {"valueRange": {"values": [["a"]]}}}])
    client._session = None  # 模拟未进入上下文管理器
    rows = asyncio.run(client.read_range("TBL", "S!A1:A1"))
    assert rows == [["a"]]
    assert len(created) == 1


def test_package_exports_stable_surface():
    import feishu_kit

    for name in ("AsyncClient", "AsyncSheet", "FeishuToken", "RetryPolicy", "errors"):
        assert hasattr(feishu_kit, name), name
