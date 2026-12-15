"""异步客户端：把 token 与 sheet 组合起来，管理 session 生命周期。"""

import aiohttp

from .sheet import AsyncSheet, RetryPolicy
from .token import DEFAULT_BASE_URL, FeishuToken


class AsyncClient:
    """飞书电子表格的异步客户端。

        async with AsyncClient(app_id=..., app_secret=...) as fs:
            rows = await fs.read_range("Gfc...", "IiRzvw!A1:K101")
            await fs.write_range("Gfc...", Range.box("IiRzvw", first_col="A", last_col="J", first_row=2, last_row=101), matrix)
            await fs.upload_image("Gfc...", Range.cell("IiRzvw", row=30, column="K"), png)

    也可以不用上下文管理器直接调用；首次调用会自动建 session，
    但用完必须 `await fs.aclose()` 释放，否则会泄漏一个 ClientSession。
    """

    def __init__(
        self,
        app_id: str,
        app_secret: str,
        base_url: str = DEFAULT_BASE_URL,
        cache_file=None,
        retry: RetryPolicy = None,
    ):
        self.base_url = base_url
        self.token = FeishuToken(app_id, app_secret, cache_file=cache_file, base_url=base_url)
        self.sheet = AsyncSheet(base_url=base_url, retry=retry)
        self._session = None

    async def __aenter__(self) -> "AsyncClient":
        if self._session is None:
            connector = aiohttp.TCPConnector(limit=20, limit_per_host=10)
            self._session = aiohttp.ClientSession(connector=connector)
        return self

    async def __aexit__(self, *exc):
        # 先摘引用再关闭。若写成「先 close 再置空」，而 close() 恰好抛异常，
        # _session 会停在非 None 上；同步门面的 close() 此时已把 _loop 置空，
        # 于是下次 close() 直接返回，那个 session 再也释放不掉，aiohttp 会报
        # Unclosed client session。摘引用在前，失败也不会留下半截状态。
        session, self._session = self._session, None
        if session is not None:
            await session.close()
        return False

    async def aclose(self) -> None:
        """释放 session。

        不用 `async with` 而直接调用方法时，session 由首次调用自动创建；
        用完后必须调用本方法释放，否则会泄漏一个 ClientSession。
        """
        await self.__aexit__(None, None, None)

    async def _ready(self) -> tuple:
        """确保 session 存在并取到 token，返回 (session, token)。

        必须先把 session 建好再去取 token，所以这里不能把
        `self._session` 与 `await self.token.get(...)` 写在同一个参数列表里——
        参数是从左到右求值的，那样 `self._session` 会在 session 建好之前
        就被读成 None。
        """
        if self._session is None:
            await self.__aenter__()
        return self._session, await self.token.get(self._session)

    async def read_range(
        self, table: str, rng, *, value_render_option: str | None = "ToString"
    ) -> list:
        session, token = await self._ready()
        return await self.sheet.read_range(
            session, token, table, rng, value_render_option=value_render_option
        )

    async def download_media(self, file_token: str) -> tuple[bytes, str]:
        session, token = await self._ready()
        return await self.sheet.download_media(session, token, file_token)

    async def write_range(self, table: str, rng, values: list) -> None:
        session, token = await self._ready()
        await self.sheet.write_range(session, token, table, rng, values)

    async def upload_image(self, table: str, rng, image: bytes, name: str = "image.png") -> None:
        session, token = await self._ready()
        await self.sheet.upload_image(session, token, table, rng, image, name)

    async def sheet_meta(self, table: str) -> dict:
        session, token = await self._ready()
        return await self.sheet.sheet_meta(session, token, table)
