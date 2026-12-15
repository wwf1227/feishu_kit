"""命令行入口。

凭据优先级：--app-id/--app-secret > 环境变量 > --env-file 指定的 .env。
库本身不读环境变量，只有这里读。

退出码：
  0  成功
  1  已开始写入但因故中止（例如目标表已有非本程序内容、文本写入失败）
  2  用法错误或运行期失败（凭据缺失、参数非法、读取目标表失败等）

xlsx import 与 sheet 各子命令都从这里出去，同守上面的约定。
"""

import argparse
import json
import logging
import re
import sys
from pathlib import Path

from .errors import FeishuError
from .models import Range
from .sync import Client
from .token import add_auth_args, resolve_credentials

logger = logging.getLogger(__name__)

_CELL_RE = re.compile(r"^([A-Za-z]+)(\d+)$")


def parse_cell(cell: str) -> tuple[int, str]:
    """把 "K30" 解析成 (30, "K")"""
    m = _CELL_RE.match(cell or "")
    if not m:
        raise ValueError(f"单元格写法不对: {cell!r}，应形如 K30")
    col, row = m.group(1).upper(), int(m.group(2))
    return row, col


def _cell_arg(value: str) -> str:
    """argparse 的 --cell 校验器：写法不对时以 usage + 退出码 2 拒绝。

    返回值仍是原字符串：命令体用 parse_cell 取行列号，这里只做入口把关，
    免得把畸形单元格带进网络调用再以「参数错误」收场。
    转成 ArgumentTypeError，好让 argparse 原样打印这句中文，而不是
    「invalid _cell_arg value」。
    """
    try:
        parse_cell(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from e
    return value


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="feishu-kit", description="飞书电子表格客户端")
    add_auth_args(p)
    sub = p.add_subparsers(dest="command")

    sheet = sub.add_parser("sheet", help="电子表格操作")
    sheet_sub = sheet.add_subparsers(dest="sheet_command")

    meta = sheet_sub.add_parser("meta", help="表格元信息")
    meta.add_argument("table")
    meta.set_defaults(func=_cmd_meta)

    read = sheet_sub.add_parser("read", help="读区间，输出 JSON")
    read.add_argument("table")
    read.add_argument("range")
    read.set_defaults(func=_cmd_read)

    write = sheet_sub.add_parser("write", help="写区间")
    write.add_argument("table")
    write.add_argument("range")
    write.add_argument("--file", type=Path, required=True, help="JSON 文件，内容为二维数组")
    write.set_defaults(func=_cmd_write)

    upload = sheet_sub.add_parser("upload-image", help="贴图到单元格")
    upload.add_argument("table")
    upload.add_argument("--sheet", required=True, help="工作表 tab id，如 IiRzvw")
    upload.add_argument("--cell", required=True, type=_cell_arg, help="单元格，如 K30")
    upload.add_argument("--path", type=Path, required=True, help="本地图片路径")
    upload.add_argument("--name", default="image.png")
    upload.set_defaults(func=_cmd_upload_image)

    # 参数定义在 xlsx_args（零成本模块）里：xlsx.py 要 import openpyxl（可选依赖），
    # 从这里 import 会让每条命令——包括纯 sheet 命令和 --help——都连带上 openpyxl。
    from .xlsx_args import add_xlsx_args

    xp = sub.add_parser("xlsx", help="本地 xlsx 导入")
    xp_sub = xp.add_subparsers(dest="xlsx_command")
    imp = xp_sub.add_parser("import", help="把本地 xlsx 整表导入在线表格并贴图")
    add_xlsx_args(imp)
    imp.set_defaults(func=_cmd_xlsx_import)

    return p


def _client_from(args) -> Client:
    app_id, app_secret = resolve_credentials(args.app_id, args.app_secret, args.env_file)
    return Client(app_id, app_secret, base_url=args.base_url)


def _cmd_meta(args) -> int:
    with _client_from(args) as fs:
        print(json.dumps(fs.sheet_meta(args.table), ensure_ascii=False, indent=2))
    return 0


def _cmd_read(args) -> int:
    with _client_from(args) as fs:
        print(json.dumps(fs.read_range(args.table, args.range), ensure_ascii=False))
    return 0


def _cmd_write(args) -> int:
    values = json.loads(args.file.read_text())
    with _client_from(args) as fs:
        fs.write_range(args.table, args.range, values)
    print(f"已写入 {len(values)} 行到 {args.range}")
    return 0


def _cmd_upload_image(args) -> int:
    row, col = parse_cell(args.cell)
    rng = Range.cell(args.sheet, row=row, column=col)
    image = args.path.read_bytes()
    with _client_from(args) as fs:
        fs.upload_image(args.table, rng, image, name=args.name)
    print(f"已贴图 {args.path}（{len(image)} 字节）到 {rng}")
    return 0


def _cmd_xlsx_import(args) -> int:
    # openpyxl 是可选依赖（feishu-kit[xlsx]）：import 留在真正要用它的函数里，
    # 缺依赖时给一句人话，别让 sheet 之外的东西受连累，也别冒成 traceback。
    try:
        from . import xlsx
    except ModuleNotFoundError as e:
        # import 的是 openpyxl 及其子模块（如 openpyxl.utils），名字要对前缀
        if not (e.name or "").startswith("openpyxl"):
            raise
        print(
            "缺少可选依赖 openpyxl，请安装 feishu-kit[xlsx]（或 pip install openpyxl）",
            file=sys.stderr,
        )
        return 2
    return xlsx.run(args)


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return 2
    try:
        return func(args)
    except ValueError as e:
        print(f"参数错误: {e}", file=sys.stderr)
        return 2
    except FeishuError as e:
        print(f"错误: {e}", file=sys.stderr)
        return 2
    except FileNotFoundError as e:
        print(f"文件不存在: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
