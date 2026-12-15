"""值对象。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Range:
    """一个 A1 记号表示的区域，如 IiRzvw!A2:J101。

    起始行必须显式给出。曾经范围拼装把起始行硬编码成 1，导致「写数据」
    用成了 A1:J101，把表头整行覆盖掉、所有文本错位一行，而接口照样返回成功。
    把它做成显式字段，是为了让这个错误在类型层面就写不出来。
    """

    sheet: str
    first_col: str
    first_row: int
    last_col: str
    last_row: int

    @classmethod
    def cell(cls, sheet: str, *, row: int, column: str) -> "Range":
        """单个单元格。

        `row` / `column` 是 keyword-only：两者类型不同（int / str），
        按字段序传位置参数不会报错，只会静默拼出 "S!2K:2K" 这样的垃圾范围串，
        而本类存在的全部理由就是让范围串错不了。
        """
        return cls(sheet, column, row, column, row)

    @classmethod
    def box(
        cls,
        sheet: str,
        *,
        first_col: str,
        last_col: str,
        first_row: int,
        last_row: int,
    ) -> "Range":
        """矩形区域。

        四个坐标全部 keyword-only。参数序是「两列在前、两行在后」，
        而 dataclass 的字段序是「列、行、列、行」——两者**交错**。
        允许位置传参时，按字段序书写不会报错，只会静默产出垃圾范围串
        （如把 A2:J101 写成 A2:101J 之类），接口照样返回成功。故强制具名。
        """
        return cls(sheet, first_col, first_row, last_col, last_row)

    @property
    def row_span(self) -> int:
        """覆盖的行数（含首尾）"""
        return self.last_row - self.first_row + 1

    def __str__(self) -> str:
        return (
            f"{self.sheet}!{self.first_col}{self.first_row}"
            f":{self.last_col}{self.last_row}"
        )
