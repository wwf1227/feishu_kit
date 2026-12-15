"""飞书电子表格 HTTP 调用（sheets v2 接口）。

HTTP 细节全部集中在本模块：将来若要从 v2 迁到 v3，只改这里。
"""

import asyncio
import base64
import logging
import random
from dataclasses import dataclass

import aiohttp

from .errors import FeishuAPIError, FeishuTransportError
from .models import Range
from .token import DEFAULT_BASE_URL

logger = logging.getLogger(__name__)

# 可重试的 HTTP 状态：5xx + 429（限流）。4xx 其余状态重试无意义。
RETRYABLE_STATUS = {429, 500, 502, 503, 504}

# 飞书自己的限流错误码。**它不是 HTTP 429，而是 HTTP 200/400 + 业务 code** ——
# 只按状态码判可重试，等于一次限流就零重试，整行的写回当场断在那里（实测形态：
# 图已经贴进单元格、紧随其后的状态写入被挡掉，该行被记成 错误_其他）。
# 实测样本：code=90217, msg="too many request"。将来遇到别的限流码，往这里加。
RATE_LIMIT_CODES = frozenset({90217})


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int = 3
    base_delay: float = 1.0
    timeout_read: float = 30.0
    timeout_write: float = 60.0
    timeout_image: float = 90.0


class AsyncSheet:
    """电子表格读写。所有方法失败即抛异常，成功返回结果。"""

    def __init__(self, base_url: str = DEFAULT_BASE_URL, retry: RetryPolicy = None):
        self.base_url = base_url
        self.retry = retry or RetryPolicy()

    # -- 内部 --------------------------------------------------------------

    def _url(self, table: str, suffix: str) -> str:
        return f"{self.base_url}/open-apis/sheets/v2/spreadsheets/{table}{suffix}"

    @staticmethod
    def _headers(token: str) -> dict:
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

    @staticmethod
    async def _read_body(resp) -> tuple:
        """解析响应体，返回 (body 或 None, 说明文本)。

        失败的响应未必是 JSON：WAF/代理会回 HTML 的 4xx，网关会回截断的空
        body。**只**把「确实解析不了」的两类降级成「没有 body」，交由状态码
        分类决定去留：`ValueError`（json.loads 失败）与 `aiohttp.ContentTypeError`
        （按 mimetype 拒收）。其余异常必须放出去给传输层重试——`resp.json()`
        内部会 `await resp.read()`，body 读中断（`ClientPayloadError`）是在解析
        这步炸出来的 ClientError，把它吞掉就等于把一次可重试的传输失败说成
        「body 不合法」，2xx 上还会立刻变成不可重试的 FeishuAPIError。

        注意 `ContentTypeError` 是 `ClientError` 的子类，必须显式列出，否则会
        被当成上面说的重试信号。
        """
        try:
            body = await resp.json(content_type=None)
        except (ValueError, aiohttp.ContentTypeError) as e:
            return None, f"响应体不是合法 JSON: {type(e).__name__}"
        if not isinstance(body, dict):
            return None, f"响应体不是 JSON 对象: {type(body).__name__}"
        return body, ""

    @staticmethod
    def _dig(body: dict, *keys):
        """按层取信封字段；缺字段时抛 FeishuAPIError，而不是裸 KeyError。"""
        current = body
        for key in keys:
            if not isinstance(current, dict) or key not in current:
                raise FeishuAPIError(
                    code=body.get("code"),
                    msg=f"响应缺少字段 {'/'.join(keys)}",
                )
            current = current[key]
        return current

    def _backoff(self, attempt: int) -> float:
        """第 ``attempt`` 次失败后要等的秒数：指数退避 + 抖动。

        抖动不是装饰：几台机器共用一个飞书文档时，同一个节拍重试只会让它们在同一秒
        再次互撞，退避反而变成共振。``base_delay`` 为 0（测试、显式关掉等待）时
        原样返回 0，不引入随机。
        """
        base = self.retry.base_delay * (2**attempt)
        return base * random.uniform(0.5, 1.5) if base else 0.0

    async def _send(self, session, method, url, *, timeout, **kw):
        """发一个请求并处理状态码与业务 code；返回解析后的 body。

        在传输层异常、可重试状态码（5xx/429）、以及飞书限流码上重试，指数退避 +
        抖动。其余业务错误不重试：重试不会让 code 变好。
        """
        attempts = max(1, self.retry.max_retries)  # 至少发一次请求，不凭空报失败
        last_error = "未知错误"
        last_exc = None
        for attempt in range(attempts):
            try:
                async with getattr(session, method)(
                    url, timeout=aiohttp.ClientTimeout(total=timeout), **kw
                ) as resp:
                    status = resp.status
                    body, why = await self._read_body(resp)

                    if status in RETRYABLE_STATUS:
                        last_error = f"HTTP {status}"
                        if body is None:
                            last_error += f", {why}"
                        elif body.get("code") not in (None, 0):
                            last_error += (
                                f", code={body.get('code')}, msg={body.get('msg')}"
                            )
                    elif body is not None and body.get("code") in RATE_LIMIT_CODES:
                        # 飞书限流走的是业务 code（HTTP 200/400），不是 429。
                        # 与上面那支同等对待：只记原因、往下走去睡一觉再试。
                        last_error = (
                            f"HTTP {status}, code={body.get('code')}, "
                            f"msg={body.get('msg')}"
                        )
                    elif body is None:
                        # 4xx 且响应体解析不了：仍是业务错误，重试无意义
                        raise FeishuAPIError(code=None, msg=why, http_status=status)
                    elif status >= 400 or body.get("code") != 0:
                        raise FeishuAPIError(
                            code=body.get("code"),
                            msg=body.get("msg"),
                            http_status=status,
                        )
                    else:
                        return body

            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                last_exc = e
                last_error = f"{type(e).__name__}: {e}"
            except FeishuAPIError:
                raise  # 业务错误不重试

            logger.warning(f"{method.upper()} 失败 ({attempt + 1}/{attempts}): {last_error}")
            if attempt < attempts - 1:
                await asyncio.sleep(self._backoff(attempt))

        raise FeishuTransportError(
            f"{last_error}（已尝试 {attempts} 次）"
        ) from last_exc

    # -- 公开 --------------------------------------------------------------

    async def read_range(
        self,
        session,
        token: str,
        table: str,
        rng: Range,
        *,
        value_render_option: str | None = "ToString",
    ) -> list:
        params = {"dateTimeRenderOption": "FormattedString"}
        if value_render_option is not None:
            params["valueRenderOption"] = value_render_option
        body = await self._send(
            session,
            "get",
            self._url(table, f"/values/{rng}"),
            timeout=self.retry.timeout_read,
            headers=self._headers(token),
            params=params,
        )
        return self._dig(body, "data", "valueRange", "values")

    async def download_media(
        self, session, token: str, file_token: str
    ) -> tuple[bytes, str]:
        """下载飞书云文档/表格附件或内嵌图片，返回 (bytes, content_type)。"""
        url = f"{self.base_url}/open-apis/drive/v1/medias/{file_token}/download"
        attempts = max(1, self.retry.max_retries)
        last_error = "未知错误"
        last_exc = None
        for attempt in range(attempts):
            try:
                async with session.get(
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=aiohttp.ClientTimeout(total=self.retry.timeout_image),
                ) as resp:
                    status = resp.status
                    if status in RETRYABLE_STATUS:
                        last_error = f"HTTP {status}"
                    elif status >= 400:
                        text = await resp.text()
                        raise FeishuAPIError(
                            code=None,
                            msg=f"下载媒体失败: {text[:200]}",
                            http_status=status,
                        )
                    else:
                        data = await resp.read()
                        content_type = resp.headers.get(
                            "Content-Type", "application/octet-stream"
                        )
                        return data, content_type
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                last_exc = e
                last_error = f"{type(e).__name__}: {e}"
            except FeishuAPIError:
                raise

            logger.warning(f"GET media 失败 ({attempt + 1}/{attempts}): {last_error}")
            if attempt < attempts - 1:
                await asyncio.sleep(self._backoff(attempt))

        raise FeishuTransportError(
            f"{last_error}（已尝试 {attempts} 次）"
        ) from last_exc

    async def write_range(self, session, token: str, table: str, rng: Range, values: list) -> None:
        await self._send(
            session,
            "put",
            self._url(table, "/values"),
            timeout=self.retry.timeout_write,
            headers=self._headers(token),
            json={"valueRange": {"range": str(rng), "values": values}},
        )

    async def upload_image(
        self, session, token: str, table: str, rng: Range, image: bytes, name: str = "image.png"
    ) -> None:
        await self._send(
            session,
            "post",
            self._url(table, "/values_image"),
            timeout=self.retry.timeout_image,
            headers=self._headers(token),
            json={
                "range": str(rng),
                "image": base64.b64encode(image).decode(),
                "name": name,
            },
        )

    async def sheet_meta(self, session, token: str, table: str) -> dict:
        body = await self._send(
            session,
            "get",
            self._url(table, "/metainfo"),
            timeout=self.retry.timeout_read,
            headers=self._headers(token),
        )
        return self._dig(body, "data")
