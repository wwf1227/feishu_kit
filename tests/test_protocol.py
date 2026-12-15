import asyncio
from types import SimpleNamespace

import aiohttp
import pytest

from feishu_kit import errors
from feishu_kit.models import Range
from feishu_kit.sheet import AsyncSheet, RetryPolicy


class FakeResponse:
    def __init__(self, status=200, payload=None, body=b""):
        self.status = status
        self._payload = payload if payload is not None else {"code": 0, "data": {}}
        self._body = body

    async def json(self, content_type="application/json"):
        return self._payload

    async def read(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class TruncatedJSONResponse(FakeResponse):
    """标称 JSON 但响应体截断/为空：json.loads 会失败"""

    async def json(self, content_type="application/json"):
        raise ValueError("Expecting value: line 1 column 1 (char 0)")


class HTMLResponse(FakeResponse):
    """WAF/代理返回 text/html 的 4xx：aiohttp 默认按 mimetype 拒收"""

    async def json(self, content_type="application/json"):
        raise aiohttp.ContentTypeError(
            SimpleNamespace(real_url="https://open.feishu.cn/x", method="GET"),
            (),
            message="Attempt to decode JSON with unexpected mimetype",
        )


class PayloadErrorResponse(FakeResponse):
    """标称 2xx，但读 body 时连接被截断 —— aiohttp 抛 ClientPayloadError。

    resp.json() 内部要 await resp.read()，所以「截断」是在解析这一步炸出来的
    ClientError：它是传输层的错，与「body 不是 JSON」根本不是一回事。
    """

    async def json(self, content_type="application/json"):
        raise aiohttp.ClientPayloadError("Response payload is not completed")


class TransportFailingSession:
    """所有请求都抛传输层异常（连接被重置）"""

    def __init__(self):
        self.calls = []

    def _fail(self, method, url, **kw):
        self.calls.append({"method": method, "url": url, **kw})
        raise aiohttp.ClientConnectionError("conn reset")

    def get(self, url, **kw):
        return self._fail("GET", url, **kw)

    def post(self, url, **kw):
        return self._fail("POST", url, **kw)

    def put(self, url, **kw):
        return self._fail("PUT", url, **kw)


class RecordingSession:
    """记录所有请求，按序返回预设响应"""

    def __init__(self, responses=None):
        self.calls = []
        self._responses = list(responses or [])

    def _next(self):
        return self._responses.pop(0) if self._responses else FakeResponse()

    def _record(self, method, url, **kw):
        self.calls.append({"method": method, "url": url, **kw})
        return self._next()

    def get(self, url, **kw):
        return self._record("GET", url, **kw)

    def post(self, url, **kw):
        return self._record("POST", url, **kw)

    def put(self, url, **kw):
        return self._record("PUT", url, **kw)


def _fast_retry(**kw):
    """重试测试用：不真的睡"""
    kw.setdefault("max_retries", 3)
    kw.setdefault("base_delay", 0.0)
    return RetryPolicy(**kw)


# ---------- payload 形状：这类断言才拦得住错位事故 ----------


def test_upload_image_sends_single_cell_range():
    session = RecordingSession([FakeResponse(payload={"code": 0})])
    sheet = AsyncSheet(retry=_fast_retry())
    rng = Range.cell("IiRzvw", row=30, column="K")

    asyncio.run(sheet.upload_image(session, "tok", "TBL", rng, b"png-bytes"))

    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"].endswith("/open-apis/sheets/v2/spreadsheets/TBL/values_image")
    assert call["json"]["range"] == "IiRzvw!K30:K30"
    assert call["json"]["name"] == "image.png"


def test_upload_image_base64_encodes_bytes():
    import base64

    session = RecordingSession([FakeResponse(payload={"code": 0})])
    asyncio.run(
        AsyncSheet(retry=_fast_retry()).upload_image(
            session, "tok", "TBL", Range.cell("S", row=2, column="K"), b"\x89PNG"
        )
    )
    assert base64.b64decode(session.calls[0]["json"]["image"]) == b"\x89PNG"


def test_write_range_sends_data_range_not_header_range():
    """防回归：写数据必须是 A2:J101，绝不能是 A1:J101"""
    session = RecordingSession([FakeResponse(payload={"code": 0})])
    rng = Range.box("IiRzvw", first_col="A", last_col="J", first_row=2, last_row=101)

    asyncio.run(AsyncSheet(retry=_fast_retry()).write_range(session, "tok", "TBL", rng, [[1]]))

    call = session.calls[0]
    assert call["method"] == "PUT"
    assert call["url"].endswith("/open-apis/sheets/v2/spreadsheets/TBL/values")
    assert call["json"]["valueRange"]["range"] == "IiRzvw!A2:J101"
    assert call["json"]["valueRange"]["values"] == [[1]]


def test_read_range_sends_range_and_render_options():
    session = RecordingSession([FakeResponse(payload={"code": 0, "data": {"valueRange": {"values": [["a"]]}}})])
    rng = Range.box("IiRzvw", first_col="A", last_col="K", first_row=1, last_row=101)

    rows = asyncio.run(AsyncSheet(retry=_fast_retry()).read_range(session, "tok", "TBL", rng))

    assert rows == [["a"]]
    call = session.calls[0]
    assert call["method"] == "GET"
    assert call["url"].endswith("/open-apis/sheets/v2/spreadsheets/TBL/values/IiRzvw!A1:K101")
    assert call["params"]["valueRenderOption"] == "ToString"


def test_calls_carry_bearer_token():
    session = RecordingSession([FakeResponse(payload={"code": 0, "data": {"valueRange": {"values": []}}})])
    asyncio.run(
        AsyncSheet(retry=_fast_retry()).read_range(
            session, "my-token", "TBL", Range.box("S", first_col="A", last_col="A", first_row=1, last_row=1)
        )
    )
    assert session.calls[0]["headers"]["Authorization"] == "Bearer my-token"


# ---------- 重试 ----------


def test_retries_on_5xx_then_succeeds():
    session = RecordingSession(
        [FakeResponse(status=502, payload={"code": 0}), FakeResponse(payload={"code": 0})]
    )
    asyncio.run(
        AsyncSheet(retry=_fast_retry()).write_range(
            session, "t", "TBL", Range.box("S", first_col="A", last_col="A", first_row=1, last_row=1), [[1]]
        )
    )
    assert len(session.calls) == 2


def test_retries_on_429():
    session = RecordingSession(
        [FakeResponse(status=429, payload={"code": 0}), FakeResponse(payload={"code": 0})]
    )
    asyncio.run(
        AsyncSheet(retry=_fast_retry()).write_range(
            session, "t", "TBL", Range.box("S", first_col="A", last_col="A", first_row=1, last_row=1), [[1]]
        )
    )
    assert len(session.calls) == 2


def test_does_not_retry_on_4xx():
    session = RecordingSession(
        [FakeResponse(status=400, payload={"code": 1, "msg": "bad"}) for _ in range(5)]
    )
    with pytest.raises(errors.FeishuAPIError):
        asyncio.run(
            AsyncSheet(retry=_fast_retry()).write_range(
                session, "t", "TBL", Range.box("S", first_col="A", last_col="A", first_row=1, last_row=1), [[1]]
            )
        )
    assert len(session.calls) == 1  # 4xx 不重试


def test_does_not_retry_on_business_error_code():
    session = RecordingSession([FakeResponse(payload={"code": 90202, "msg": "too big"}) for _ in range(5)])
    with pytest.raises(errors.FeishuAPIError) as exc:
        asyncio.run(
            AsyncSheet(retry=_fast_retry()).upload_image(
                session, "t", "TBL", Range.cell("S", row=2, column="K"), b"x"
            )
        )
    assert len(session.calls) == 1
    assert exc.value.code == 90202
    assert exc.value.msg == "too big"


def test_gives_up_after_max_retries_and_reports_last_error():
    session = RecordingSession([FakeResponse(status=500, payload={"code": 0}) for _ in range(10)])
    with pytest.raises(errors.FeishuTransportError) as exc:
        asyncio.run(
            AsyncSheet(retry=_fast_retry(max_retries=2)).write_range(
                session, "t", "TBL", Range.box("S", first_col="A", last_col="A", first_row=1, last_row=1), [[1]]
            )
        )
    assert len(session.calls) == 2
    assert "500" in str(exc.value)


def test_api_error_keeps_http_status():
    session = RecordingSession([FakeResponse(status=400, payload={"code": 7, "msg": "nope"})])
    with pytest.raises(errors.FeishuAPIError) as exc:
        asyncio.run(
            AsyncSheet(retry=_fast_retry()).upload_image(
                session, "t", "TBL", Range.cell("S", row=2, column="K"), b"x"
            )
        )
    assert exc.value.http_status == 400
    assert exc.value.code == 7


def test_retries_on_feishu_rate_limit_code():
    """飞书限流是 HTTP 200 + ``code=90217``,不是 HTTP 429。

    只认 429 等于**一次限流就零重试**(真机形态:图已经贴上去、紧随其后的状态写入
    被挡掉,整行被记成 错误_其他)。多台机器共用一个文档时这不是偶发,故必须重试。
    """
    session = RecordingSession([
        FakeResponse(payload={"code": 90217, "msg": "too many request"}),
        FakeResponse(payload={"code": 0}),
    ])
    asyncio.run(
        AsyncSheet(retry=_fast_retry()).upload_image(
            session, "t", "TBL", Range.cell("S", row=2, column="K"), b"x"
        )
    )
    assert len(session.calls) == 2


def test_gives_up_after_persistent_rate_limit_but_reports_the_real_code():
    """重试耗尽后仍要如实报出飞书给的那个 code/msg —— 排障全靠它。"""
    session = RecordingSession(
        [FakeResponse(payload={"code": 90217, "msg": "too many request"}) for _ in range(10)]
    )
    with pytest.raises(errors.FeishuTransportError) as exc:
        asyncio.run(
            AsyncSheet(retry=_fast_retry(max_retries=2)).upload_image(
                session, "t", "TBL", Range.cell("S", row=2, column="K"), b"x"
            )
        )
    assert len(session.calls) == 2
    assert "90217" in str(exc.value)
    assert "too many request" in str(exc.value)


def test_backoff_grows_exponentially_and_carries_jitter():
    """退避要带抖动:几台机器共用一个文档时,同一个节拍重试只会互相挤成共振。"""
    sheet = AsyncSheet(retry=RetryPolicy(base_delay=1.0))

    first = [sheet._backoff(0) for _ in range(20)]
    third = [sheet._backoff(2) for _ in range(20)]

    assert all(0.5 <= d <= 1.5 for d in first), first
    assert all(2.0 <= d <= 6.0 for d in third), third      # 1.0 * 2**2 = 4, ±50%
    assert len(set(first)) > 1, "每次退避都是同一个值 —— 没有抖动"


def test_backoff_is_zero_when_base_delay_is_zero():
    """测试与 `--delay 0` 场景下不得真的去睡。"""
    assert AsyncSheet(retry=RetryPolicy(base_delay=0.0))._backoff(3) == 0.0


# ---------- 传输层重试、超时、信封 ----------


def test_transport_error_retries_max_then_raises_transport_error():
    """传输层异常必须重试到上限，且底层原因保留在 __cause__"""
    session = TransportFailingSession()
    with pytest.raises(errors.FeishuTransportError) as exc:
        asyncio.run(
            AsyncSheet(retry=_fast_retry()).write_range(
                session, "t", "TBL", Range.box("S", first_col="A", last_col="A", first_row=1, last_row=1), [[1]]
            )
        )
    assert len(session.calls) == 3  # max_retries=3 即最多尝试 3 次
    assert "已尝试 3 次" in str(exc.value)  # 文案如实：是尝试次数
    assert isinstance(exc.value.__cause__, aiohttp.ClientError)


def test_sheet_meta_hits_metainfo_endpoint_and_uses_read_timeout():
    session = RecordingSession([FakeResponse(payload={"code": 0, "data": {"sheets": [{"id": 1}]}})])
    meta = asyncio.run(AsyncSheet(retry=_fast_retry()).sheet_meta(session, "tok", "TBL"))

    assert meta == {"sheets": [{"id": 1}]}
    call = session.calls[0]
    assert call["method"] == "GET"
    assert call["url"].endswith("/open-apis/sheets/v2/spreadsheets/TBL/metainfo")
    assert call["headers"]["Authorization"] == "Bearer tok"
    assert call["timeout"].total == 30.0  # timeout_read


def test_4xx_with_truncated_json_body_is_api_error_and_not_retried():
    """4xx 响应体解析不了：算业务错误，不得按传输异常重试、不得丢 http_status"""
    session = RecordingSession([TruncatedJSONResponse(status=403) for _ in range(5)])
    with pytest.raises(errors.FeishuAPIError) as exc:
        asyncio.run(
            AsyncSheet(retry=_fast_retry()).write_range(
                session, "t", "TBL", Range.box("S", first_col="A", last_col="A", first_row=1, last_row=1), [[1]]
            )
        )
    assert len(session.calls) == 1  # 不重试
    assert exc.value.http_status == 403


def test_4xx_with_html_body_is_api_error_and_not_retried():
    """WAF/代理返回 text/html 的 4xx：ContentTypeError 不得被当成传输异常"""
    session = RecordingSession([HTMLResponse(status=401) for _ in range(5)])
    with pytest.raises(errors.FeishuAPIError) as exc:
        asyncio.run(
            AsyncSheet(retry=_fast_retry()).write_range(
                session, "t", "TBL", Range.box("S", first_col="A", last_col="A", first_row=1, last_row=1), [[1]]
            )
        )
    assert len(session.calls) == 1  # 不重试
    assert exc.value.http_status == 401


def test_2xx_with_truncated_body_is_retried_not_api_error():
    """2xx 但 body 读中断（ClientPayloadError）属于传输层，必须按传输层重试。

    旧实现用一个裸 except Exception 把它一起吞掉、降级成「响应体不是合法
    JSON」，于是在 2xx 上抛不可重试的 FeishuAPIError —— xlsx 流程随后会给一行
    其实可能贴图成功的记录写上 ❌ 备注。本项目视「写出可能不实的结论」为严重
    问题，所以这里锁死：截断不是「body 不合法」，更不许冒充业务错误。
    """
    session = RecordingSession([PayloadErrorResponse(status=200) for _ in range(5)])
    with pytest.raises(errors.FeishuTransportError):
        asyncio.run(
            AsyncSheet(retry=_fast_retry()).write_range(
                session, "t", "TBL", Range.box("S", first_col="A", last_col="A", first_row=1, last_row=1), [[1]]
            )
        )
    assert len(session.calls) == 3  # max_retries=3：按传输层重试到上限


def test_2xx_with_truncated_body_recovers_on_retry():
    """前两笔 body 读中断、第三笔正常：必须恢复成功，不能变成不实结论"""
    session = RecordingSession(
        [
            PayloadErrorResponse(status=200),
            PayloadErrorResponse(status=200),
            FakeResponse(status=200, payload={"code": 0}),
        ]
    )
    result = asyncio.run(
        AsyncSheet(retry=_fast_retry()).write_range(
            session, "t", "TBL", Range.box("S", first_col="A", last_col="A", first_row=1, last_row=1), [[1]]
        )
    )
    assert result is None
    assert len(session.calls) == 3


def test_max_retries_zero_still_attempts_once():
    """max_retries=0 不能凭空失败：至少发一次请求，文案如实"""
    session = RecordingSession([FakeResponse(status=500, payload={"code": 0}) for _ in range(5)])
    with pytest.raises(errors.FeishuTransportError) as exc:
        asyncio.run(
            AsyncSheet(retry=_fast_retry(max_retries=0)).write_range(
                session, "t", "TBL", Range.box("S", first_col="A", last_col="A", first_row=1, last_row=1), [[1]]
            )
        )
    assert len(session.calls) == 1
    assert "已尝试 1 次" in str(exc.value)


def test_missing_envelope_raises_api_error_not_keyerror():
    """成功信封缺字段时抛 FeishuAPIError，而不是裸 KeyError"""
    read_session = RecordingSession([FakeResponse(payload={"code": 0, "data": {}})])
    with pytest.raises(errors.FeishuAPIError) as exc:
        asyncio.run(
            AsyncSheet(retry=_fast_retry()).read_range(
                read_session, "t", "TBL", Range.box("S", first_col="A", last_col="A", first_row=1, last_row=1)
            )
        )
    assert "响应缺少字段" in str(exc.value)
    assert exc.value.code == 0

    meta_session = RecordingSession([FakeResponse(payload={"code": 0})])
    with pytest.raises(errors.FeishuAPIError):
        asyncio.run(AsyncSheet(retry=_fast_retry()).sheet_meta(meta_session, "t", "TBL"))
