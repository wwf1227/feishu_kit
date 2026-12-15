"""同步门面。

供不想碰 asyncio 的调用方使用（例如 pla 的 toutiao_publisher.py）。
内部自持一个常驻事件循环驱动异步核心，因此不能在已有事件循环中调用——
被调用时给出明确提示，而不是把 RuntimeError 丢给调用方。
"""

import asyncio

from .client import AsyncClient
from .errors import FeishuError
from .sheet import RetryPolicy
from .token import DEFAULT_BASE_URL

_LOOP_HINT = (
    "同步 Client 不能在运行中的事件循环里使用，请改用 AsyncClient。"
)


def _assert_no_running_loop():
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise FeishuError(_LOOP_HINT)


class Client:
    """飞书电子表格的同步客户端。

        with Client(app_id=..., app_secret=...) as fs:
            rows = fs.read_range("Gfc...", "IiRzvw!A1:K101")
            fs.write_range("Gfc...", Range.box("IiRzvw", first_col="A", last_col="J", first_row=2, last_row=101), matrix)
            fs.upload_image("Gfc...", Range.cell("IiRzvw", row=30, column="K"), png)

    内部持有一个常驻事件循环：session 在 __enter__ 时建好，之后每次调用都在
    同一个循环上 run_until_complete，于是「不重复建连」与「每次调用驱动一次
    异步核心」得以共存。

    这里不能用 asyncio.run：它每次都会把临时循环关掉，而 aiohttp 的
    ClientSession 在构造时就把自己绑到当时运行的循环上（connector 同理）。
    临时循环一关，后续请求就撞上已关闭的循环，逃逸出
    RuntimeError: Event loop is closed。

    不用 `with` 而直接调方法时，循环与 session 会在首次调用时懒建；用完必须
    调用 close() 释放，否则会泄漏一个 ClientSession 和一个事件循环。
    """

    def __init__(
        self,
        app_id: str,
        app_secret: str,
        base_url: str = DEFAULT_BASE_URL,
        cache_file=None,
        retry: RetryPolicy = None,
    ):
        self._async = AsyncClient(
            app_id,
            app_secret,
            base_url=base_url,
            cache_file=cache_file,
            retry=retry,
        )
        self._loop = None

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        """常驻循环：懒建一次，之后所有调用复用同一个。"""
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
        return self._loop

    def __enter__(self) -> "Client":
        _assert_no_running_loop()
        self._ensure_loop().run_until_complete(self._async.__aenter__())
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def close(self) -> None:
        """释放 session 与常驻事件循环。

        用 `with` 时由 `__exit__` 自动调用；不用 `with` 而直接调方法时，
        循环会在首次调用时懒建，必须在用完后调用本方法，否则会泄漏一个
        ClientSession 与一个事件循环。
        """
        _assert_no_running_loop()
        if self._loop is None:
            return
        try:
            if self._async._session is not None:
                self._loop.run_until_complete(self._async.__aexit__(None, None, None))
        finally:
            self._loop.close()
            self._loop = None

    def read_range(
        self, table: str, rng, *, value_render_option: str | None = "ToString"
    ) -> list:
        _assert_no_running_loop()
        return self._ensure_loop().run_until_complete(
            self._async.read_range(table, rng, value_render_option=value_render_option)
        )

    def download_media(self, file_token: str) -> tuple[bytes, str]:
        _assert_no_running_loop()
        return self._ensure_loop().run_until_complete(
            self._async.download_media(file_token)
        )

    def write_range(self, table: str, rng, values: list) -> None:
        _assert_no_running_loop()
        self._ensure_loop().run_until_complete(self._async.write_range(table, rng, values))

    def upload_image(self, table: str, rng, image: bytes, name: str = "image.png") -> None:
        _assert_no_running_loop()
        self._ensure_loop().run_until_complete(
            self._async.upload_image(table, rng, image, name)
        )

    def sheet_meta(self, table: str) -> dict:
        _assert_no_running_loop()
        return self._ensure_loop().run_until_complete(self._async.sheet_meta(table))
