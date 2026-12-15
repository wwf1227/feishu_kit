"""xlsx 导入的参数定义与常量。

单独成模块，只为零成本导入：`add_xlsx_args` 两边都要用 —— `cli.py` 拿它挂
`xlsx import` 子命令，`xlsx.run_cli` 拿它拼独立脚本的命令行。放进 `xlsx.py`
会让 `cli.build_parser()` 被迫 import openpyxl（可选依赖），于是没装 openpyxl
的机器上连 `feishu-kit sheet ...` 都起不来；放进 `cli.py` 则反过来让 xlsx
模块依赖 CLI。与 `token.add_auth_args` 是同一个先例。

本模块**不得** import openpyxl 或任何重依赖。
"""

import argparse
from pathlib import Path

FAIL_PREFIX = "❌"

# 本地 xlsx 中存放截图路径的列名
IMAGE_SOURCE_COLUMN = "截图路径"
# 在线表新增列的默认表头
IMAGE_HEADER = "截图"


def add_xlsx_args(parser: argparse.ArgumentParser) -> None:
    """把 xlsx 导入的全部参数挂到给定 parser 上（CLI 子命令与独立脚本共用）"""
    parser.add_argument("file", type=Path, help="本地 xlsx 文件")
    parser.add_argument("--table", default=None, help="在线表格 token")
    parser.add_argument("--sheet", default=None, help="在线 tab id（URL 里 sheet= 的值）")
    parser.add_argument("--worksheet", default=None, help="本地 xlsx 的 sheet 名，默认取活动的")
    parser.add_argument("--path-column", default=IMAGE_SOURCE_COLUMN, help="本地表中存图片路径的列名")
    parser.add_argument("--image-col", default="K", help="在线表放图片的目标列，默认 K")
    parser.add_argument("--header", default=IMAGE_HEADER, help="新列表头")
    parser.add_argument("--delay", type=float, default=0.5, help="每张贴图之间的间隔秒数")
    parser.add_argument("--skip-existing", action="store_true", help="已有图的跳过；上次的失败备注重试")
    parser.add_argument("--force", action="store_true", help="目标表已有非本程序内容时也强行写入")
    parser.add_argument("--dry-run", action="store_true", help="只校验和预览，不写任何内容")
    parser.add_argument("--no-text", action="store_true", help="跳过文本写入，只贴图")
    parser.add_argument("--only-row", type=int, default=None, help="只处理本地表的某一行")
    parser.add_argument("--cache-file", default=None, help="token 缓存文件路径，缺省不落盘")
