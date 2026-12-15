"""xlsx_to_feishu 纯逻辑层测试（不触碰网络）。

网络部分（write_range / upload_image）由 --dry-run 与单图探测覆盖，此处不测。
"""

import pytest
from openpyxl import Workbook

from feishu_kit.xlsx import (
    FAIL_PREFIX,
    IMAGE_HEADER,
    assess_target,
    build_text_matrix,
    check_image_file,
    failure_note,
    find_column,
    has_local_image,
    is_failure_note,
    matrix_fits,
    should_process,
)

HEADERS = [
    "作品链接",
    "评论内容",
    "用户昵称",
    "状态",
    "截图路径",
    "匹配正文",
    "点赞数",
    "匹配数",
    "备注",
    "耗时_秒",
]


def _make_ws(rows):
    """用内存 workbook 造一个 Sheet1，rows 为含表头的二维列表"""
    wb = Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    return ws


# ---------------------------------------------------------------------------
# find_column
# ---------------------------------------------------------------------------


def test_find_column_returns_1based_index():
    assert find_column(HEADERS, "截图路径") == 5
    assert find_column(HEADERS, "作品链接") == 1
    assert find_column(HEADERS, "耗时_秒") == 10


def test_find_column_strips_whitespace():
    assert find_column([" 截图路径 "], "截图路径") == 1


def test_find_column_missing_raises_with_name():
    with pytest.raises(ValueError) as exc:
        find_column(HEADERS, "不存在的列")
    assert "不存在的列" in str(exc.value)


def test_find_column_ignores_none_cells():
    assert find_column([None, "截图路径"], "截图路径") == 2


# ---------------------------------------------------------------------------
# check_image_file —— 返回 None 表示可用，否则返回真实失败原因
# ---------------------------------------------------------------------------


def test_check_image_file_ok(tmp_path):
    f = tmp_path / "shot.png"
    f.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 100)
    assert check_image_file(str(f)) is None


def test_check_image_file_empty_cell_is_not_an_error():
    # 空单元格不是失败：该行本来就没有截图
    assert check_image_file(None) is None
    assert check_image_file("") is None
    assert check_image_file("   ") is None


def test_check_image_file_missing_file_reports_real_path(tmp_path):
    path = str(tmp_path / "nope.png")
    reason = check_image_file(path)
    assert reason is not None
    assert "本地文件不存在" in reason
    assert path in reason  # 必须带上真实路径，便于排查


def test_check_image_file_rejects_url():
    reason = check_image_file("https://example.com/a.png")
    assert reason is not None
    assert "不是本地文件路径" in reason


def test_check_image_file_rejects_directory(tmp_path):
    reason = check_image_file(str(tmp_path))
    assert reason is not None
    assert "不是文件" in reason


# ---------------------------------------------------------------------------
# has_local_image —— 区分「本来就无截图」与「有路径但有问题」
# ---------------------------------------------------------------------------


def test_has_local_image():
    assert has_local_image("/tmp/a.png") is True
    assert has_local_image("  /tmp/a.png  ") is True
    # 空单元格 = 该行本来就没有截图，不是失败
    assert has_local_image(None) is False
    assert has_local_image("") is False
    assert has_local_image("   ") is False
    # URL 属于「有值但不是本地路径」，交给 check_image_file 报原因
    assert has_local_image("https://x.com/a.png") is False


# ---------------------------------------------------------------------------
# assess_target —— 目标表能不能写
# ---------------------------------------------------------------------------


def test_assess_target_empty():
    assert assess_target(None, "作品链接", 10) == "empty"
    assert assess_target([], "作品链接", 10) == "empty"
    assert assess_target([[None, None], [None, None]], "作品链接", 10) == "empty"
    assert assess_target([["", "  "]], "作品链接", 10) == "empty"


def test_assess_target_recognises_our_own_output():
    """重跑时目标表已经有上次写的数据，这不该被当成「外人数据」拦住"""
    values = [["作品链接", "评论内容"], ["url1", "评论1"]]
    assert assess_target(values, "作品链接", 10) == "ours"


def test_assess_target_foreign_content():
    values = [["别人的表头", "别的"], ["x", "y"]]
    assert assess_target(values, "作品链接", 10) == "foreign"


def test_assess_target_ignores_image_column():
    """图片列在覆盖范围之外：探测贴了一张图，不能让全表被误判成外来数据"""
    values = [
        [None] * 10 + [[{"id": 1, "type": "embed-image"}]],
    ]
    assert assess_target(values, "作品链接", 10) == "empty"


def test_assess_target_still_catches_foreign_data_inside_region():
    """但覆盖范围内的外来数据必须拦住"""
    values = [[None] * 11, [None] * 3 + ["别人的数据"]]
    assert assess_target(values, "作品链接", 10) == "foreign"


# ---------------------------------------------------------------------------
# 失败备注
# ---------------------------------------------------------------------------


def test_failure_note_carries_raw_api_error():
    """备注必须原样带上接口返回的 code/msg，不能只写笼统标签"""
    note = failure_note("上传失败: HTTP 400, code=90202, msg=Image size exceeds limit")
    assert note.startswith(FAIL_PREFIX)
    assert "90202" in note
    assert "Image size exceeds limit" in note


def test_is_failure_note():
    assert is_failure_note(f"{FAIL_PREFIX} 本地文件不存在: /a/b.png") is True
    assert is_failure_note("") is False
    assert is_failure_note(None) is False
    assert is_failure_note("   ") is False
    # 图片单元格回读出来不是失败备注，不能被误判成可重试
    assert is_failure_note("一些普通文本") is False


# ---------------------------------------------------------------------------
# should_process —— --skip-existing 的语义
# ---------------------------------------------------------------------------


def test_no_local_image_is_never_processed():
    assert should_process(None, has_local_image=False, skip_existing=False) is False
    assert should_process("anything", has_local_image=False, skip_existing=True) is False


def test_without_skip_existing_always_processes():
    assert should_process(None, has_local_image=True, skip_existing=False) is True
    assert should_process("已有内容", has_local_image=True, skip_existing=False) is True


def test_skip_existing_processes_empty_cell():
    assert should_process(None, has_local_image=True, skip_existing=True) is True
    assert should_process("", has_local_image=True, skip_existing=True) is True


def test_skip_existing_retries_previous_failure():
    cell = failure_note("上传失败: HTTP 500")
    assert should_process(cell, has_local_image=True, skip_existing=True) is True


def test_skip_existing_skips_already_uploaded_image():
    assert should_process("已有图片", has_local_image=True, skip_existing=True) is False


def test_skip_existing_handles_real_embed_image_cell():
    """钉住飞书真实回读值：图片单元格是嵌套结构，不是字符串。

    实测 K30 贴图后 valueRenderOption=ToString 返回：
        [[{"id": 1, "type": "embed-image"}]]
    这必须被判定为「已有图，跳过」，否则重跑会把同一张图重复贴一遍。
    """
    cell = [[{"id": 1, "type": "embed-image"}]]
    assert should_process(cell, has_local_image=True, skip_existing=True) is False
    assert is_failure_note(cell) is False


# ---------------------------------------------------------------------------
# build_text_matrix
# ---------------------------------------------------------------------------


def test_build_text_matrix_keeps_header_and_blanks():
    ws = _make_ws([HEADERS, ["url1", "评论1", None, "已截图", "/tmp/a.png"]])
    matrix = build_text_matrix(ws, n_cols=10)
    assert len(matrix) == 2
    assert matrix[0][:3] == ["作品链接", "评论内容", "用户昵称"]
    assert len(matrix[0]) == 10  # 表头不足 10 列时补 None
    assert matrix[1][0] == "url1"
    assert matrix[1][2] is None
    assert len(matrix[1]) == 10


def test_build_text_matrix_row_count():
    rows = [HEADERS] + [[f"url{i}"] for i in range(5)]
    ws = _make_ws(rows)
    matrix = build_text_matrix(ws, n_cols=10)
    assert len(matrix) == 6


# ---------------------------------------------------------------------------
# 范围拼装 —— 真实事故的回归测试
#
# 事故：数据写入的起始行被硬编码成 1，范围成了 A1:J101，100 行数据从第 1 行
# 铺开，把表头整行冲掉、全表文本错位一行。程序自身汇报「0 失败」，只有回读比对
# 才发现。以下测试锁死起始行必须可控。
# ---------------------------------------------------------------------------


def test_matrix_fits_guards_against_off_by_one():
    """行数与范围必须严格相符，否则宁可报错也不要错位写入"""
    values_100 = [[f"r{i}"] for i in range(100)]
    assert matrix_fits(values_100, 2, 101) is True   # 第2..101行 = 100 行
    assert matrix_fits(values_100, 1, 101) is False  # 差一行，正是事故的形状
    assert matrix_fits(values_100, 1, 100) is True
    assert matrix_fits([[1]], 1, 1) is True
    assert matrix_fits([], 1, 1) is False


from feishu_kit import xlsx
from feishu_kit.errors import FeishuAPIError


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    """流程会解析凭据，测试里给一份假的，避免真的去读环境"""
    monkeypatch.setenv("FEISHU_APP_ID", "test-id")
    monkeypatch.setenv("FEISHU_APP_SECRET", "test-secret")


class FakeClient:
    """记录写入与贴图，可选让某一行贴图失败"""

    def __init__(self, app_id=None, app_secret=None, **kw):
        self.writes = []
        self.images = []
        self.fail_rows = set()
        self.existing = []  # read_range 回读到的目标表内容，默认空表
        self.fail_writes = set()  # 命中这些 range 的写入直接报错

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read_range(self, table, rng):
        # Client 接口的一部分：默认目标表是空的，需要时由用例塞 self.existing
        return self.existing

    def write_range(self, table, rng, values):
        if str(rng) in self.fail_writes:
            raise FeishuAPIError(code=99999, msg="write rejected", http_status=500)
        self.writes.append((str(rng), values))

    def upload_image(self, table, rng, image, name="image.png"):
        self.images.append((str(rng), image))
        row = int(str(rng).split("!")[1].lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ").split(":")[0])
        if row in self.fail_rows:
            raise FeishuAPIError(code=90202, msg="Image size exceeds limit", http_status=400)


@pytest.fixture
def sample_xlsx(tmp_path):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["作品链接", "评论内容", "截图路径"])
    ws.append(["u1", "c1", "/tmp/does-not-matter-1.png"])
    ws.append(["u2", "c2", None])
    ws.append(["u3", "c3", "/tmp/does-not-matter-3.png"])

    # 造两个真实存在的图片文件
    for i in (2, 4):
        (tmp_path / f"img{i}.png").write_bytes(b"\x89PNG" + bytes(i))
        ws.cell(i, 3).value = str(tmp_path / f"img{i}.png")

    p = tmp_path / "book.xlsx"
    wb.save(p)
    return p


def test_run_cli_dry_run_writes_nothing(monkeypatch, capsys, sample_xlsx, tmp_path):
    client = FakeClient()
    monkeypatch.setattr(xlsx, "Client", lambda *a, **kw: client)

    rc = xlsx.run_cli(
        [str(sample_xlsx), "--table", "TBL", "--sheet", "S", "--dry-run"],
        default_table="TBL",
        default_sheet="S",
    )

    assert rc == 0
    assert client.writes == []
    assert client.images == []
    assert "dry-run" in capsys.readouterr().out


def test_dry_run_splits_paste_count_from_failure_note_count(monkeypatch, capsys, tmp_path):
    """dry-run 不能把「会贴图」与「会写失败备注」混成一个数。

    本地文件缺失的行不会贴图，只会收到一条 ❌ 备注。早先输出把两者一起算作
    「将贴图 N 张」，等于在预览里说了一句不实的话。
    """
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["作品链接", "截图路径"])
    ws.append(["u1", str(tmp_path / "missing.png")])  # 路径有、文件无 -> 只会写备注
    ws.append(["u2", None])  # 本就没有截图 -> 两者都不算
    book = tmp_path / "b.xlsx"
    wb.save(book)

    client = FakeClient()
    monkeypatch.setattr(xlsx, "Client", lambda *a, **kw: client)

    rc = xlsx.run_cli(
        [str(book), "--table", "TBL", "--sheet", "S", "--image-col", "C", "--dry-run"],
        default_table="TBL",
        default_sheet="S",
    )

    out = capsys.readouterr().out
    assert rc == 0
    assert client.writes == [] and client.images == []
    assert "贴图 0 行" in out
    assert "写失败备注 1 行" in out
    assert "将贴图" not in out  # 旧措辞不得复现


def test_run_cli_writes_header_and_data_separately(monkeypatch, sample_xlsx):
    """表头与数据分开写；表头本身又拆成两笔。

    本地表头写 A1:<最后一列>1（正好 n_cols 个值），图片表头单独写图片列那一格。
    范围的宽度不再由图片列的位置决定 —— 那正是「截图」表头落在第 n_cols+1 列
    （而不是图片列）的旧缺陷。
    """
    client = FakeClient()
    monkeypatch.setattr(xlsx, "Client", lambda *a, **kw: client)

    xlsx.run_cli(
        [str(sample_xlsx), "--table", "TBL", "--sheet", "S", "--image-col", "D"],
        default_table="TBL",
        default_sheet="S",
    )

    ranges = [r for r, _ in client.writes]
    assert ranges[:3] == ["S!A1:C1", "S!D1:D1", "S!A2:C4"]
    # 本地表头：3 列正好 3 个值，不掺图片表头
    assert dict(client.writes)["S!A1:C1"] == [["作品链接", "评论内容", "截图路径"]]
    # 图片表头：只有那一格
    assert dict(client.writes)["S!D1:D1"] == [[IMAGE_HEADER]]
    # 数据行只到最后一列，不含图片列，也绝不能铺成 A1:C4 那种错位形状
    assert not any(r == "S!A1:C4" for r in ranges)


def test_image_column_far_from_last_local_column(monkeypatch, sample_xlsx):
    """图片列不挨着本地最后一列时（本地 3 列，图片列 F），两笔表头各写各的。

    旧实现把 n_cols+1 个值灌进 A1:<image_col>1：值个数与范围宽度耦合，
    「截图」于是落在 D1（第 n_cols+1 列）而不是 F1，同时覆盖 D/E 两格。
    这里锁死：本地表头只占 A1:C1、图片表头只占 F1:F1，谁都不伸进对方的区间。
    """
    client = FakeClient()
    monkeypatch.setattr(xlsx, "Client", lambda *a, **kw: client)

    rc = xlsx.run_cli(
        [str(sample_xlsx), "--table", "TBL", "--sheet", "S", "--image-col", "F"],
        default_table="TBL",
        default_sheet="S",
    )

    assert rc == 0
    ranges = [r for r, _ in client.writes]
    # 文本只有三笔：本地表头、图片表头、数据；贴图另走 upload_image
    assert ranges == ["S!A1:C1", "S!F1:F1", "S!A2:C4"]
    assert dict(client.writes)["S!A1:C1"] == [["作品链接", "评论内容", "截图路径"]]
    assert dict(client.writes)["S!F1:F1"] == [[IMAGE_HEADER]]
    assert [r for r, _ in client.images] == ["S!F2:F2", "S!F4:F4"]
    # 本地表头的区间止步于最后一列，图片表头恰好落在图片列：没有任何一笔写入
    # 伸进 D/E 之间的空隙，也就没有哪一格被悄悄覆盖。
    assert not any("D" in r or "E" in r for r in ranges)


def test_run_cli_uploads_only_rows_with_existing_files(monkeypatch, sample_xlsx):
    client = FakeClient()
    monkeypatch.setattr(xlsx, "Client", lambda *a, **kw: client)

    xlsx.run_cli(
        [str(sample_xlsx), "--table", "TBL", "--sheet", "S", "--image-col", "D"],
        default_table="TBL",
        default_sheet="S",
    )

    assert [r for r, _ in client.images] == ["S!D2:D2", "S!D4:D4"]


def test_run_cli_writes_real_reason_on_failure(monkeypatch, sample_xlsx):
    client = FakeClient()
    client.fail_rows = {2}
    monkeypatch.setattr(xlsx, "Client", lambda *a, **kw: client)

    rc = xlsx.run_cli(
        [str(sample_xlsx), "--table", "TBL", "--sheet", "S", "--image-col", "D"],
        default_table="TBL",
        default_sheet="S",
    )

    assert rc == 0  # 单行失败不中止整批
    notes = [(r, v) for r, v in client.writes if r == "S!D2:D2"]
    assert len(notes) == 1
    cell = notes[0][1][0][0]
    assert cell.startswith(xlsx.FAIL_PREFIX)
    assert "90202" in cell
    assert "Image size exceeds limit" in cell


def test_run_cli_missing_local_file_is_noted_and_continues(monkeypatch, tmp_path):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["作品链接", "截图路径"])
    ws.append(["u1", str(tmp_path / "nope.png")])
    ws.append(["u2", "/tmp/also-missing.png"])
    book = tmp_path / "b.xlsx"
    wb.save(book)

    client = FakeClient()
    monkeypatch.setattr(xlsx, "Client", lambda *a, **kw: client)

    rc = xlsx.run_cli([str(book), "--table", "TBL", "--sheet", "S", "--image-col", "C"],
                      default_table="TBL", default_sheet="S")

    assert rc == 0
    assert client.images == []
    # 第 1 行是图片表头那一格，不算「失败备注」
    noted = {r for r, _ in client.writes if r.startswith("S!C") and r != "S!C1:C1"}
    assert noted == {"S!C2:C2", "S!C3:C3"}
    for _, values in client.writes:
        if values and str(values[0][0]).startswith(xlsx.FAIL_PREFIX):
            assert "本地文件不存在" in str(values[0][0])


def test_image_column_must_be_a_new_column(monkeypatch, sample_xlsx, capsys):
    client = FakeClient()
    monkeypatch.setattr(xlsx, "Client", lambda *a, **kw: client)

    rc = xlsx.run_cli(
        [str(sample_xlsx), "--table", "TBL", "--sheet", "S", "--image-col", "A"],
        default_table="TBL",
        default_sheet="S",
    )

    assert rc == 2
    assert client.writes == []
    assert "新列" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# 拒绝写入这条链路的接线
#
# assess_target 的纯逻辑另有覆盖，这里钉的是接线：交给它的区间必须是
# A..本地最后一列。历史事故正是这条接线把图片列也算进覆盖区间，于是探测时
# 贴过一张图，整张表就被误判成「外来数据」而拒绝写入。
# ---------------------------------------------------------------------------


def test_run_cli_refuses_foreign_table_without_writing(monkeypatch, sample_xlsx):
    client = FakeClient()
    client.existing = [["别人的表头", "别的", "别的"]]  # A..最后一列里有外来数据
    monkeypatch.setattr(xlsx, "Client", lambda *a, **kw: client)

    rc = xlsx.run_cli(
        [str(sample_xlsx), "--table", "TBL", "--sheet", "S", "--image-col", "D"],
        default_table="TBL",
        default_sheet="S",
    )

    assert rc == 1
    assert client.writes == []  # 拒绝时不得有任何写入
    assert client.images == []


def test_run_cli_force_writes_over_foreign_table(monkeypatch, sample_xlsx):
    client = FakeClient()
    client.existing = [["别人的表头", "别的", "别的"]]
    monkeypatch.setattr(xlsx, "Client", lambda *a, **kw: client)

    rc = xlsx.run_cli(
        [str(sample_xlsx), "--table", "TBL", "--sheet", "S", "--image-col", "D", "--force"],
        default_table="TBL",
        default_sheet="S",
    )

    assert rc == 0
    assert [r for r, _ in client.writes][:3] == ["S!A1:C1", "S!D1:D1", "S!A2:C4"]
    assert [r for r, _ in client.images] == ["S!D2:D2", "S!D4:D4"]


def test_run_cli_image_column_content_is_not_foreign_data(monkeypatch, sample_xlsx):
    """图片列在覆盖区间之外：那里已有图，不该拦下整批写入"""
    client = FakeClient()
    client.existing = [
        [None, None, None, [{"id": 1, "type": "embed-image"}]],
    ]
    monkeypatch.setattr(xlsx, "Client", lambda *a, **kw: client)

    rc = xlsx.run_cli(
        [str(sample_xlsx), "--table", "TBL", "--sheet", "S", "--image-col", "D"],
        default_table="TBL",
        default_sheet="S",
    )

    assert rc == 0
    assert [r for r, _ in client.images] == ["S!D2:D2", "S!D4:D4"]


def test_run_cli_flags_note_write_failure(monkeypatch, capsys, sample_xlsx):
    """贴图与备注都写不进去时，摘要必须点出「备注写入也失败」，不让那句断言变成假话"""
    client = FakeClient()
    client.fail_rows = {2}            # 第 2 行贴图失败
    client.fail_writes = {"S!D2:D2"}  # 紧接着写该行备注也失败
    monkeypatch.setattr(xlsx, "Client", lambda *a, **kw: client)

    rc = xlsx.run_cli(
        [str(sample_xlsx), "--table", "TBL", "--sheet", "S", "--image-col", "D"],
        default_table="TBL",
        default_sheet="S",
    )

    assert rc == 0
    assert all(r != "S!D2:D2" for r, _ in client.writes)  # 备注确实没写进表
    out = capsys.readouterr().out
    assert "行 2: HTTP 400, code=90202, msg=Image size exceeds limit" in out
    assert "备注写入也失败" in out
