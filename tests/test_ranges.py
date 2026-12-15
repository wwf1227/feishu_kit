from dataclasses import FrozenInstanceError

import pytest

from feishu_kit.models import Range


def test_cell_uses_same_row_twice():
    assert str(Range.cell("IiRzvw", row=30, column="K")) == "IiRzvw!K30:K30"
    assert str(Range.cell("IiRzvw", row=101, column="K")) == "IiRzvw!K101:K101"
    assert str(Range.cell("IiRzvw", row=1, column="A")) == "IiRzvw!A1:A1"


def test_box_starts_where_told():
    """防回归：起始行必须可控，曾经它被写死成 1"""
    assert str(Range.box("IiRzvw", first_col="A", last_col="J", first_row=2, last_row=101)) == "IiRzvw!A2:J101"
    assert str(Range.box("IiRzvw", first_col="A", last_col="K", first_row=1, last_row=1)) == "IiRzvw!A1:K1"
    assert str(Range.box("IiRzvw", first_col="A", last_col="T", first_row=1, last_row=200)) == "IiRzvw!A1:T200"


def test_header_write_and_data_write_are_different_ranges():
    """防回归：写表头与写数据必须是两个不同范围"""
    header = str(Range.box("IiRzvw", first_col="A", last_col="K", first_row=1, last_row=1))
    data = str(Range.box("IiRzvw", first_col="A", last_col="J", first_row=2, last_row=101))
    assert header != data
    assert not data.startswith("IiRzvw!A1:")


def test_row_span_is_inclusive():
    assert Range.box("S", first_col="A", last_col="J", first_row=2, last_row=101).row_span == 100
    assert Range.box("S", first_col="A", last_col="J", first_row=1, last_row=1).row_span == 1
    assert Range.box("S", first_col="A", last_col="J", first_row=1, last_row=101).row_span == 101


def test_range_is_immutable_and_hashable():
    r = Range.cell("IiRzvw", row=30, column="K")
    assert hash(r) == hash(Range.cell("IiRzvw", row=30, column="K"))
    assert r == Range.cell("IiRzvw", row=30, column="K")
    with pytest.raises((FrozenInstanceError, AttributeError)):
        r.first_row = 1
