"""打真实飞书接口的集成测试。

默认跳过（pyproject 的 addopts 带 -m 'not integration'）。
需要 FEISHU_APP_ID / FEISHU_APP_SECRET，且它们指向的表里要有
一个专门的测试 tab；用 -m integration 显式开启。

    FEISHU_TEST_TABLE=... FEISHU_TEST_SHEET=... \
        .venv/bin/python -m pytest feishu_kit/tests/test_integration.py -m integration -v
"""

import os

import pytest

from feishu_kit import Client
from feishu_kit.models import Range

pytestmark = pytest.mark.integration

TABLE = os.environ.get("FEISHU_TEST_TABLE")
SHEET = os.environ.get("FEISHU_TEST_SHEET")

# 缺任何一项都 skip 而不是 fail：凭据缺失是「没法测」，不是「测挂了」。
_REQUIRED_ENV = ("FEISHU_TEST_TABLE", "FEISHU_TEST_SHEET", "FEISHU_APP_ID", "FEISHU_APP_SECRET")


@pytest.fixture
def client():
    missing = [name for name in _REQUIRED_ENV if not os.environ.get(name)]
    if missing:
        pytest.skip("未设置 " + " / ".join(missing))
    with Client(
        app_id=os.environ["FEISHU_APP_ID"],
        app_secret=os.environ["FEISHU_APP_SECRET"],
    ) as c:
        yield c


def test_metainfo_reachable(client):
    meta = client.sheet_meta(TABLE)
    assert "sheets" in meta


def test_write_then_read_roundtrip(client):
    rng = Range.box(SHEET, first_col="A", last_col="B", first_row=1, last_row=2)
    client.write_range(TABLE, rng, [["集成测试A", "集成测试B"], ["x", "y"]])

    rows = client.read_range(TABLE, rng)
    assert rows[0][0] == "集成测试A"
    assert rows[1][1] == "y"
