import pytest

from feishu_kit.errors import (
    FeishuAPIError,
    FeishuAuthError,
    FeishuError,
    FeishuTransportError,
)


def test_all_errors_share_base():
    for cls in (FeishuAuthError, FeishuAPIError, FeishuTransportError):
        assert issubclass(cls, FeishuError)
    assert issubclass(FeishuError, Exception)


def test_api_error_keeps_raw_fields():
    """真实 code/msg 必须原样保留——CLI 层靠它拼「失败原因」备注"""
    err = FeishuAPIError(code=90202, msg="Image size exceeds limit", http_status=400)
    assert err.code == 90202
    assert err.msg == "Image size exceeds limit"
    assert err.http_status == 400


def test_api_error_default_message_contains_code_and_msg():
    err = FeishuAPIError(code=90202, msg="boom")
    text = str(err)
    assert "90202" in text
    assert "boom" in text


def test_api_error_accepts_custom_message():
    err = FeishuAPIError(code=1, msg="m", message="重试 3 次后仍失败")
    assert str(err) == "重试 3 次后仍失败"
    assert err.code == 1


def test_api_error_http_status_optional():
    assert FeishuAPIError(code=1, msg="m").http_status is None


def test_errors_are_catchable_by_base():
    with pytest.raises(FeishuError):
        raise FeishuAuthError("凭据无效")
