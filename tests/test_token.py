import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path

import aiohttp
import pytest

from feishu_kit.errors import FeishuAuthError, FeishuTransportError
from feishu_kit.token import (
    DEFAULT_BASE_URL,
    FeishuToken,
    add_auth_args,
    load_env_file,
    resolve_credentials,
)


class FakeResponse:
    def __init__(self, payload):
        self.status = 200
        self._payload = payload

    async def json(self):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeSession:
    """记录调用并按序返回预设响应"""

    def __init__(self, payloads):
        self.calls = []
        self._payloads = list(payloads)

    def post(self, url, **kw):
        self.calls.append({"url": url, **kw})
        return FakeResponse(self._payloads.pop(0))


def test_get_fetches_and_caches_in_memory(tmp_path):
    session = FakeSession([{"code": 0, "tenant_access_token": "t1", "expire": 7200}])
    tok = FeishuToken("id", "secret")

    first = asyncio.run(tok.get(session))
    second = asyncio.run(tok.get(session))

    assert first == "t1"
    assert second == "t1"
    assert len(session.calls) == 1  # 第二次走内存缓存，没有再打网络


def test_get_persists_to_cache_file_when_given(tmp_path):
    cache = tmp_path / "tok.json"
    session = FakeSession([{"code": 0, "tenant_access_token": "t1", "expire": 7200}])
    asyncio.run(FeishuToken("id", "secret", cache_file=cache).get(session))

    assert cache.exists()
    saved = json.loads(cache.read_text())
    assert saved["token"] == "t1"


def test_no_cache_file_leaves_no_files_and_keeps_memory_cache(tmp_path, monkeypatch):
    """cache_file=None 必须完全不落盘，且内存缓存照常生效"""
    monkeypatch.chdir(tmp_path)
    session = FakeSession([{"code": 0, "tenant_access_token": "t1", "expire": 7200}])
    tok = FeishuToken("id", "secret")

    assert asyncio.run(tok.get(session)) == "t1"
    assert list(tmp_path.iterdir()) == []  # 工作目录里没留下任何文件
    assert asyncio.run(tok.get(session)) == "t1"
    assert len(session.calls) == 1  # 第二次走内存缓存，没有再打网络


def test_get_uses_cache_file_instead_of_network(tmp_path):
    cache = tmp_path / "tok.json"
    cache.write_text(json.dumps({"token": "cached", "expire_time": 9e9}))

    session = FakeSession([])  # 不该被调用
    got = asyncio.run(FeishuToken("id", "secret", cache_file=cache).get(session))

    assert got == "cached"
    assert session.calls == []


def test_get_ignores_expired_cache_file(tmp_path):
    cache = tmp_path / "tok.json"
    cache.write_text(json.dumps({"token": "stale", "expire_time": 1}))

    session = FakeSession([{"code": 0, "tenant_access_token": "fresh", "expire": 7200}])
    got = asyncio.run(FeishuToken("id", "secret", cache_file=cache).get(session))

    assert got == "fresh"
    assert len(session.calls) == 1


def test_get_corrupt_cache_file_is_ignored(tmp_path):
    cache = tmp_path / "tok.json"
    cache.write_text("{ 不是 json")

    session = FakeSession([{"code": 0, "tenant_access_token": "fresh", "expire": 7200}])
    assert asyncio.run(FeishuToken("id", "secret", cache_file=cache).get(session)) == "fresh"


def test_nonzero_code_raises_auth_error():
    session = FakeSession([{"code": 10003, "msg": "app_secret invalid"}])
    with pytest.raises(FeishuAuthError) as exc:
        asyncio.run(FeishuToken("id", "bad").get(session))
    assert "10003" in str(exc.value)
    # 原始 code/msg 必须能在异常上程序化取到，调用方不该靠子串匹配
    assert exc.value.code == 10003
    assert exc.value.msg == "app_secret invalid"


def test_posts_credentials_to_token_endpoint():
    session = FakeSession([{"code": 0, "tenant_access_token": "t", "expire": 7200}])
    asyncio.run(FeishuToken("myid", "mysecret").get(session))

    call = session.calls[0]
    assert call["url"].endswith("/open-apis/auth/v3/tenant_access_token/internal")
    assert call["json"] == {"app_id": "myid", "app_secret": "mysecret"}


class RaisingSession:
    """post 直接抛异常，用来覆盖 token.py 的 FeishuTransportError 分支"""

    def __init__(self, exc):
        self._exc = exc
        self.calls = 0

    def post(self, url, **kw):
        self.calls += 1
        raise self._exc


def test_get_network_failure_raises_transport_error():
    """离线 / DNS 失败是最高频的真实故障，此前零覆盖。

    token.py 把请求期异常包成 FeishuTransportError 并以 `from e` 保留原始异常，
    这样调用方 except FeishuError 能抓到，排查时也仍看得到底层原因。
    """
    session = RaisingSession(aiohttp.ClientConnectionError("no route to host"))

    with pytest.raises(FeishuTransportError) as exc:
        asyncio.run(FeishuToken("id", "secret").get(session))

    assert session.calls == 1
    assert isinstance(exc.value.__cause__, aiohttp.ClientConnectionError)


def test_expiry_margin_applies_to_both_memory_and_disk(tmp_path):
    """临近过期的 token 必须判为过期并重取——余量 600 秒。

    内存路径（`_fresh`）与磁盘路径（`_load_cache`）各自减去 _EXPIRE_MARGIN_S。
    把 _EXPIRE_MARGIN_S 改成 0、或删掉那两处减法，本用例的两条断言都会变红。
    """
    now = datetime.now().timestamp()
    payload = {"code": 0, "tenant_access_token": "fresh", "expire": 7200}

    # 磁盘：还差 300 秒才过期，落在 600 秒余量之内，必须当过期处理
    cache = tmp_path / "tok.json"
    cache.write_text(json.dumps({"token": "stale", "expire_time": now + 300}))
    disk_session = FakeSession([dict(payload)])
    got = asyncio.run(FeishuToken("id", "s", cache_file=cache).get(disk_session))
    assert got == "fresh"
    assert len(disk_session.calls) == 1

    # 内存：同样还差 300 秒
    tok = FeishuToken("id", "s")
    tok._token, tok._expire_time = "stale", now + 300
    mem_session = FakeSession([dict(payload)])
    assert asyncio.run(tok.get(mem_session)) == "fresh"
    assert len(mem_session.calls) == 1


# ---------- .env 解析 ----------


def test_load_env_file_parses_key_value(tmp_path):
    p = tmp_path / ".env"
    p.write_text(
        "# 注释行\n"
        "\n"
        "FEISHU_APP_ID=cli_abc\n"
        "FEISHU_APP_SECRET = secret123 \n"
        "带引号='值'\n"
    )
    env = load_env_file(p)
    assert env["FEISHU_APP_ID"] == "cli_abc"
    assert env["FEISHU_APP_SECRET"] == "secret123"  # 两侧空白被去掉
    assert env["带引号"] == "值"  # 引号被剥掉


def test_load_env_file_missing_returns_empty(tmp_path):
    assert load_env_file(tmp_path / "nope.env") == {}


def test_resolve_credentials_prefers_explicit_args():
    app_id, secret = resolve_credentials("explicit_id", "explicit_secret")
    assert (app_id, secret) == ("explicit_id", "explicit_secret")


def test_resolve_credentials_falls_back_to_environment(monkeypatch):
    monkeypatch.setenv("FEISHU_APP_ID", "env_id")
    monkeypatch.setenv("FEISHU_APP_SECRET", "env_secret")
    assert resolve_credentials() == ("env_id", "env_secret")


def test_resolve_credentials_reads_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)
    p = tmp_path / ".env"
    p.write_text("FEISHU_APP_ID=file_id\nFEISHU_APP_SECRET=file_secret\n")
    assert resolve_credentials(env_file=p) == ("file_id", "file_secret")


def test_resolve_credentials_missing_raises_with_guidance(monkeypatch):
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)
    with pytest.raises(FeishuAuthError) as exc:
        resolve_credentials()
    text = str(exc.value)
    assert "FEISHU_APP_ID" in text
    assert "FEISHU_APP_SECRET" in text


def test_add_auth_args_registers_expected_flags():
    p = argparse.ArgumentParser()
    add_auth_args(p)
    ns = p.parse_args(["--app-id", "i", "--app-secret", "s", "--env-file", "/tmp/x"])

    assert ns.app_id == "i"
    assert ns.app_secret == "s"
    assert ns.env_file == Path("/tmp/x")


def test_add_auth_args_has_no_builtin_credentials():
    """库绝不内置默认凭据——不传就必须是 None，逼调用方显式提供"""
    p = argparse.ArgumentParser()
    add_auth_args(p)
    ns = p.parse_args([])

    assert ns.app_id is None
    assert ns.app_secret is None
    assert ns.env_file is None
    assert ns.base_url == DEFAULT_BASE_URL
