"""tenant_access_token 管理与凭据解析。

凭据不内置任何默认值：FeishuToken 只接受显式参数；从环境变量 / .env
读取只发生在 resolve_credentials()，由 CLI 层调用。
"""

import argparse
import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Optional

import aiohttp

from .errors import FeishuAuthError, FeishuTransportError

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://open.feishu.cn"

ENV_APP_ID = "FEISHU_APP_ID"
ENV_APP_SECRET = "FEISHU_APP_SECRET"

# 提前多久判定即将过期
_EXPIRE_MARGIN_S = 600


class FeishuToken:
    """tenant_access_token 的获取、内存缓存、可选磁盘缓存与自动续期"""

    def __init__(
        self,
        app_id: str,
        app_secret: str,
        cache_file: Optional[str | Path] = None,
        base_url: str = DEFAULT_BASE_URL,
    ):
        self.app_id = app_id
        self.app_secret = app_secret
        self.cache_path = Path(cache_file) if cache_file else None
        self.base_url = base_url
        self._token: Optional[str] = None
        self._expire_time: float = 0.0

    def _fresh(self) -> bool:
        return bool(self._token) and (
            datetime.now().timestamp() < self._expire_time - _EXPIRE_MARGIN_S
        )

    def _load_cache(self) -> bool:
        if self.cache_path is None or not self.cache_path.exists():
            return False
        try:
            cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if datetime.now().timestamp() < cache.get("expire_time", 0) - _EXPIRE_MARGIN_S:
                self._token = cache["token"]
                self._expire_time = cache["expire_time"]
                logger.info("使用磁盘缓存 Token")
                return True
        except Exception as e:
            logger.warning(f"读取 Token 缓存失败，忽略: {e}")
        return False

    def _save_cache(self):
        if self.cache_path is None:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(
            json.dumps({"token": self._token, "expire_time": self._expire_time}),
            encoding="utf-8",
        )

    async def get(self, session: aiohttp.ClientSession) -> str:
        """取一个有效 Token，过期自动刷新"""
        if self._fresh():
            return self._token
        if self._load_cache():
            return self._token

        url = f"{self.base_url}/open-apis/auth/v3/tenant_access_token/internal"
        logger.info("正在获取新 Token...")
        try:
            async with session.post(
                url,
                json={"app_id": self.app_id, "app_secret": self.app_secret},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                body = await resp.json()
        except Exception as e:
            raise FeishuTransportError(f"请求 Token 失败: {type(e).__name__}: {e}") from e

        if body.get("code") != 0:
            raise FeishuAuthError(
                f"获取 Token 失败: code={body.get('code')}, msg={body.get('msg')}",
                code=body.get("code"),
                msg=body.get("msg"),
            )

        self._token = body["tenant_access_token"]
        self._expire_time = datetime.now().timestamp() + body["expire"]
        self._save_cache()
        logger.info("Token 获取成功")
        return self._token


# ---------------------------------------------------------------------------
# 凭据解析（仅 CLI 层使用）
# ---------------------------------------------------------------------------


def load_env_file(path) -> dict:
    """极简 .env 解析：只支持 KEY=VALUE 与 # 注释。

    不支持引号转义之外的语法（变量插值、多行值等），够用即可。
    """
    env: dict[str, str] = {}
    p = Path(path)
    if not p.exists():
        return env
    for raw in p.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            env[key] = value
    return env


def resolve_credentials(
    app_id: Optional[str] = None,
    app_secret: Optional[str] = None,
    env_file=None,
) -> tuple[str, str]:
    """按 显式参数 -> 环境变量 -> .env 文件 的顺序解析凭据。

    注意顺序：环境变量优先于 .env 文件，显式参数优先于两者。
    """
    from_file = load_env_file(env_file) if env_file else {}

    final_id = app_id or os.environ.get(ENV_APP_ID) or from_file.get(ENV_APP_ID)
    final_secret = (
        app_secret or os.environ.get(ENV_APP_SECRET) or from_file.get(ENV_APP_SECRET)
    )

    missing = [
        name
        for name, value in ((ENV_APP_ID, final_id), (ENV_APP_SECRET, final_secret))
        if not value
    ]
    if missing:
        raise FeishuAuthError(
            f"缺少凭据 {', '.join(missing)}。"
            f"请设置环境变量、用 --env-file 指定 .env，或直接传 --app-id/--app-secret。"
        )
    return final_id, final_secret


def add_auth_args(parser) -> None:
    """把凭据相关的命令行参数挂到 parser 上。

    放在本模块而不是 cli.py：cli.py 需要 import xlsx 来挂载子命令，
    而 xlsx.run_cli 又需要这组参数。放在任一侧都会形成循环导入，
    放在两者都依赖的 token.py 则不会。
    """
    parser.add_argument("--app-id", help="飞书应用 App ID，缺省读环境变量 " + ENV_APP_ID)
    parser.add_argument(
        "--app-secret", help="飞书应用 App Secret，缺省读环境变量 " + ENV_APP_SECRET
    )
    parser.add_argument("--env-file", type=Path, help="从 .env 文件读取凭据")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="飞书开放平台基址")
