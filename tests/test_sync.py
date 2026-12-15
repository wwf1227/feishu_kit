import asyncio
import http.server
import json
import threading

import pytest

from feishu_kit import Client
from feishu_kit.errors import FeishuError
from feishu_kit.models import Range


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


_OPEN_CLIENTS = []


@pytest.fixture(autouse=True)
def _close_open_clients():
    """收干净每个用例用过的 Client。

    Client 自持一个常驻事件循环；不走 `with` 的用例必须显式 close()，
    否则循环对象被回收时会冒 ResourceWarning: unclosed event loop。
    """
    _OPEN_CLIENTS.clear()
    yield
    while _OPEN_CLIENTS:
        _OPEN_CLIENTS.pop().close()


def _fake_client(payloads):
    c = Client("id", "secret")
    c._async._session = FakeSession([TOKEN_PAYLOAD] + payloads)
    _OPEN_CLIENTS.append(c)
    return c, c._async._session


def test_read_range_runs_synchronously():
    client, session = _fake_client([{"code": 0, "data": {"valueRange": {"values": [["a"]]}}}])
    assert client.read_range("TBL", "S!A1:A1") == [["a"]]


def test_write_range_uses_given_range():
    client, session = _fake_client([{"code": 0, "data": {}}])
    client.write_range("TBL", Range.box("IiRzvw", first_col="A", last_col="J", first_row=2, last_row=101), [[1]])
    assert session.calls[1]["json"]["valueRange"]["range"] == "IiRzvw!A2:J101"


def test_upload_image_works_synchronously():
    client, session = _fake_client([{"code": 0, "data": {}}])
    client.upload_image("TBL", Range.cell("S", row=2, column="K"), b"x")
    assert session.calls[1]["url"].endswith("/values_image")


def test_sheet_meta_works_synchronously():
    client, _ = _fake_client([{"code": 0, "data": {"sheets": []}}])
    assert client.sheet_meta("TBL") == {"sheets": []}


def test_context_manager_closes_session():
    """注入必须在 __enter__ 之前，否则会先建出真实 session 再被覆盖、泄漏连接"""
    c = Client("id", "secret")
    fake = FakeSession([TOKEN_PAYLOAD])
    c._async._session = fake
    with c:
        pass
    assert fake.closed is True


def test_raises_clear_error_inside_running_loop():
    """在已有事件循环里调用同步门面，必须给出可读提示而非 RuntimeError"""

    async def scenario():
        with Client("id", "secret"):
            pass

    with pytest.raises(FeishuError) as exc:
        asyncio.run(scenario())
    assert "AsyncClient" in str(exc.value)


def test_raises_clear_error_for_methods_inside_running_loop():
    async def scenario():
        client = Client("id", "secret")
        client._async._session = FakeSession([TOKEN_PAYLOAD, {"code": 0, "data": {}}])
        client.write_range("TBL", "S!A1:A1", [[1]])

    with pytest.raises(FeishuError) as exc:
        asyncio.run(scenario())
    assert "AsyncClient" in str(exc.value)


# ---------------------------------------------------------------------------
# 真实 HTTP：这一层用 fake session 测不出来
#
# 上面所有用例都在 __enter__ 之前把 FakeSession 注入进去，于是完全绕开了
# 「session 绑在哪个事件循环上」这件事。session 由 __enter__ 建好后，若每次
# 调用各起一个 asyncio.run 临时循环，session 就绑在一个已经关闭的循环上，
# 真实请求一发出即 RuntimeError: Event loop is closed。只有真实 session +
# 真实 HTTP 才能复现。
# ---------------------------------------------------------------------------


class _CannedHandler(http.server.BaseHTTPRequestHandler):
    """返回罐头 JSON 的最小飞书替身。"""

    def _reply(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path.endswith("/tenant_access_token/internal"):
            self._reply({"code": 0, "tenant_access_token": "t", "expire": 7200})
        else:
            self._reply({"code": 0, "data": {}})

    def do_GET(self):
        self._reply({"code": 0, "data": {"valueRange": {"values": [["a"]]}}})

    def log_message(self, *args):
        pass  # 别把访问日志混进 pytest 输出


@pytest.fixture
def base_url():
    server = http.server.HTTPServer(("127.0.0.1", 0), _CannedHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_real_http_request_succeeds_inside_context_manager(base_url):
    """context manager 内必须真的能发出请求（session 与循环同生命周期）"""
    with Client("i", "s", base_url=base_url) as fs:
        assert fs.read_range("TBL", "S!A1:A1") == [["a"]]


def test_real_http_request_succeeds_without_context_manager(base_url):
    """不用 `with` 时循环懒建；close() 必须真的把循环释放掉"""
    fs = Client("i", "s", base_url=base_url)
    try:
        assert fs.read_range("TBL", "S!A1:A1") == [["a"]]
        assert fs._loop is not None
    finally:
        fs.close()
    assert fs._loop is None
