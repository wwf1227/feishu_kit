import json
import subprocess
import sys
import textwrap

import pytest

from feishu_kit import cli
from feishu_kit.errors import FeishuAuthError


def test_main_without_args_exits_nonzero(capsys):
    assert cli.main([]) != 0


def test_auth_args_are_accepted():
    ns = cli.build_parser().parse_args(
        ["--app-id", "i", "--app-secret", "s", "sheet", "meta", "TBL"]
    )
    assert ns.app_id == "i"
    assert ns.app_secret == "s"
    assert ns.table == "TBL"
    assert ns.func is not None


def test_sheet_read_parses_range():
    ns = cli.build_parser().parse_args(["sheet", "read", "TBL", "IiRzvw!A1:K101"])
    assert ns.table == "TBL"
    assert ns.range == "IiRzvw!A1:K101"


def test_sheet_upload_image_parses_cell(tmp_path):
    img = tmp_path / "a.png"
    img.write_bytes(b"x")
    ns = cli.build_parser().parse_args(
        ["sheet", "upload-image", "TBL", "--sheet", "IiRzvw", "--cell", "K30", "--path", str(img)]
    )
    assert ns.sheet == "IiRzvw"
    assert ns.cell == "K30"
    assert ns.path == img


def test_cell_parser_rejects_bad_cell():
    with pytest.raises(SystemExit):
        cli.main(["sheet", "upload-image", "TBL", "--sheet", "S", "--cell", "30K", "--path", "x.png"])


def test_cell_to_row_col():
    assert cli.parse_cell("K30") == (30, "K")
    assert cli.parse_cell("A1") == (1, "A")
    assert cli.parse_cell("AA101") == (101, "AA")


def test_cell_parse_rejects_garbage():
    for bad in ("30K", "K", "30", "", "K30X"):
        with pytest.raises(ValueError):
            cli.parse_cell(bad)


def test_read_prints_json(monkeypatch, capsys, tmp_path):
    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read_range(self, table, rng):
            return [["a", "b"]]

    monkeypatch.setattr(cli, "Client", FakeClient)
    monkeypatch.setenv("FEISHU_APP_ID", "i")
    monkeypatch.setenv("FEISHU_APP_SECRET", "s")

    rc = cli.main(["sheet", "read", "TBL", "S!A1:B1"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out) == [["a", "b"]]


def test_write_reads_values_from_file(monkeypatch, capsys, tmp_path):
    seen = {}

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def write_range(self, table, rng, values):
            seen["values"] = values

    monkeypatch.setattr(cli, "Client", FakeClient)
    monkeypatch.setenv("FEISHU_APP_ID", "i")
    monkeypatch.setenv("FEISHU_APP_SECRET", "s")

    data = tmp_path / "d.json"
    data.write_text(json.dumps([[1, 2], [3, 4]]))

    rc = cli.main(["sheet", "write", "TBL", "S!A1:B2", "--file", str(data)])
    assert rc == 0
    assert seen["values"] == [[1, 2], [3, 4]]


def test_upload_image_sends_bytes(monkeypatch, tmp_path):
    seen = {}

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def upload_image(self, table, rng, image, name="image.png"):
            seen["rng"] = str(rng)
            seen["image"] = image

    monkeypatch.setattr(cli, "Client", FakeClient)
    monkeypatch.setenv("FEISHU_APP_ID", "i")
    monkeypatch.setenv("FEISHU_APP_SECRET", "s")

    img = tmp_path / "a.png"
    img.write_bytes(b"\x89PNG")

    rc = cli.main(["sheet", "upload-image", "TBL", "--sheet", "IiRzvw", "--cell", "K30", "--path", str(img)])
    assert rc == 0
    assert seen["rng"] == "IiRzvw!K30:K30"
    assert seen["image"] == b"\x89PNG"


def test_missing_credentials_returns_error_code(monkeypatch, capsys):
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)
    rc = cli.main(["sheet", "read", "TBL", "S!A1:A1"])
    assert rc == 2
    assert "FEISHU_APP_ID" in capsys.readouterr().err


def test_env_file_is_used(monkeypatch, tmp_path):
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)
    env = tmp_path / ".env"
    env.write_text("FEISHU_APP_ID=from_file\nFEISHU_APP_SECRET=from_file_s\n")

    seen = {}

    class FakeClient:
        def __init__(self, app_id, app_secret, **kw):
            seen["creds"] = (app_id, app_secret)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def sheet_meta(self, table):
            return {}

    monkeypatch.setattr(cli, "Client", FakeClient)

    rc = cli.main(["--env-file", str(env), "sheet", "meta", "TBL"])
    assert rc == 0
    assert seen["creds"] == ("from_file", "from_file_s")


def test_xlsx_subcommand_parses():
    ns = cli.build_parser().parse_args(
        ["xlsx", "import", "book.xlsx", "--table", "TBL", "--sheet", "S", "--dry-run"]
    )
    assert str(ns.file) == "book.xlsx"
    assert ns.table == "TBL"
    assert ns.dry_run is True
    assert ns.func is not None


def test_xlsx_subcommand_defaults():
    ns = cli.build_parser().parse_args(["xlsx", "import", "book.xlsx", "--table", "TBL", "--sheet", "S"])
    assert ns.image_col == "K"
    assert ns.path_column == "截图路径"
    assert ns.header == "截图"
    assert ns.skip_existing is False
    assert ns.force is False


def _run_without_openpyxl(body: str) -> subprocess.CompletedProcess:
    """在子进程里把 openpyxl 的 import 挡掉，执行 body（模拟「没装这个可选依赖」）。

    必须在子进程里做：本会话中别的测试可能早已 import 了 openpyxl，
    查 sys.modules 说明不了问题。屏蔽按前缀匹配，openpyxl.utils 这类子模块同样挡掉。
    """
    code = textwrap.dedent(
        """
        import builtins, sys

        real_import = builtins.__import__

        def blocked(name, *a, **kw):
            if name == "openpyxl" or name.startswith("openpyxl."):
                raise ModuleNotFoundError(f"No module named {name!r}", name=name)
            return real_import(name, *a, **kw)

        builtins.__import__ = blocked
        """
    ) + textwrap.dedent(body)
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)


def test_cli_works_without_openpyxl():
    """openpyxl 是 feishu-kit[xlsx] 可选依赖：没装它的机器上 CLI 与 sheet 子命令照常可用。"""
    proc = _run_without_openpyxl(
        """
        import feishu_kit.cli as cli

        assert "openpyxl" not in sys.modules
        # sheet 子命令照常可解析
        assert cli.build_parser().parse_args(["sheet", "meta", "TBL"]).func is not None
        # xlsx import 的全部参数照常可解析（参数定义不依赖 openpyxl）
        ns = cli.build_parser().parse_args(
            ["xlsx", "import", "book.xlsx", "--table", "T", "--sheet", "S", "--dry-run"]
        )
        assert ns.func is not None
        assert ns.table == "T"
        assert ns.force is False

        print("ok")
        """
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ok"


def test_xlsx_import_without_openpyxl_reports_missing_dependency():
    """缺 openpyxl 时不能把「依赖没装」说成「参数写错了」。

    带完整参数跑（用户真实的调用形式）：参数必须照常解析通过，
    然后在命令体里给出可操作的提示，返回 2。
    """
    proc = _run_without_openpyxl(
        """
        import feishu_kit.cli as cli

        rc = cli.main(
            ["xlsx", "import", "book.xlsx", "--table", "T", "--sheet", "S", "--dry-run"]
        )
        print("rc =", rc)
        """
    )
    assert proc.returncode == 0, proc.stderr
    assert "rc = 2" in proc.stdout
    assert "openpyxl" in proc.stderr
    assert "unrecognized arguments" not in proc.stderr
