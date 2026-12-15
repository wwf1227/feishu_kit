"""feishu-kit：飞书开放平台电子表格客户端。

本模块是唯一对外入口，只导出稳定接口；内部实现细节不导出。
"""

from . import errors
from .client import AsyncClient
from .errors import (
    FeishuAPIError,
    FeishuAuthError,
    FeishuError,
    FeishuTransportError,
)
from .sheet import AsyncSheet, RetryPolicy
from .sync import Client
from .token import FeishuToken

__version__ = "0.1.0"

__all__ = [
    "AsyncClient",
    "Client",
    "AsyncSheet",
    "FeishuToken",
    "RetryPolicy",
    "FeishuError",
    "FeishuAuthError",
    "FeishuAPIError",
    "FeishuTransportError",
    "errors",
    "__version__",
]
