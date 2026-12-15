#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把本地 xlsx 整表搬到飞书在线表格，并为本地截图新增一列真实图片。

与 feishu_pipeline.py 的区别：
    feishu_pipeline.py  读在线表 -> 抓图 -> 贴回在线表
    xlsx_to_feishu.py   读本地表 -> 贴到在线表（图片取自本地已存在的截图文件）

设计要点：
  - 在线行号与本地 xlsx 行号 1:1（都是第 1 行表头、数据从第 2 行开始）
  - 文本只写 A..最后一列，图片列（默认 K，--image-col 可改）逐格贴，
    绝不整列清空 -> 支持中断后重跑
  - 任何一张图失败，把「接口返回的真实 code/msg」写进该行图片列，然后继续下一行
  - 本地就没有截图的行走空着（那不是失败）
"""

import argparse
import logging
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string, get_column_letter

from .errors import FeishuAPIError, FeishuError, FeishuTransportError
from .models import Range
from .sync import Client
from .token import add_auth_args, resolve_credentials

# 参数与常量住在零成本模块里（cli.py 也要用，不能连累它 import openpyxl）；
# 这里 re-export，历史调用方 `xlsx.add_xlsx_args` / `xlsx.FAIL_PREFIX` 等照旧可用。
from .xlsx_args import FAIL_PREFIX, IMAGE_HEADER, IMAGE_SOURCE_COLUMN, add_xlsx_args

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

# 常量与 add_xlsx_args 见 xlsx_args.py（同处 import 已 re-export）


# ---------------------------------------------------------------------------
# 纯逻辑（tests/test_xlsx.py 覆盖）
# ---------------------------------------------------------------------------


def find_column(headers: list, name: str) -> int:
    """在表头中定位列名，返回 1-based 列号"""
    for idx, cell in enumerate(headers, start=1):
        if cell is not None and str(cell).strip() == name:
            return idx
    raise ValueError(f"表头中找不到列: {name}")


def has_local_image(path) -> bool:
    """该行是否给出了一个本地截图路径（URL 不算）"""
    if path is None:
        return False
    s = str(path).strip()
    return bool(s) and not s.startswith("http")


def check_image_file(path) -> Optional[str]:
    """检查本地图片是否可用。None = 可用，否则返回真实失败原因。"""
    if path is None:
        return None
    s = str(path).strip()
    if not s:
        return None
    if s.startswith("http"):
        return f"不是本地文件路径: {s}"
    p = Path(s)
    if not p.exists():
        return f"本地文件不存在: {s}"
    if not p.is_file():
        return f"不是文件: {s}"
    return None


def failure_note(reason: str) -> str:
    """失败备注。原样保留接口返回的 code/msg，不写笼统标签。"""
    return f"{FAIL_PREFIX} {reason}"


def is_failure_note(cell) -> bool:
    if cell is None:
        return False
    return str(cell).strip().startswith(FAIL_PREFIX)


def should_process(cell, has_local_image: bool, skip_existing: bool) -> bool:
    """--skip-existing 的语义：
    空 -> 处理；上次的失败备注 -> 重试；已贴成功的图 -> 跳过。
    """
    if not has_local_image:
        return False
    if not skip_existing:
        return True
    if cell is None or not str(cell).strip():
        return True
    return is_failure_note(cell)


def build_text_matrix(ws, n_cols: int) -> list:
    """把 worksheet 前 n_cols 列读成二维列表（含表头），空单元格为 None"""
    matrix = []
    for r in range(1, ws.max_row + 1):
        matrix.append([ws.cell(r, c).value for c in range(1, n_cols + 1)])
    return matrix


def assess_target(values, expected_first_header: str, region_cols: int) -> str:
    """目标表当前状态：'empty' / 'ours'（上次自己写的） / 'foreign'（别人的数据）

    只考察 region_cols 列以内的区间——那才是我方批量覆盖的范围。
    图片列在区间之外，逐格写入且有 --skip-existing 保护，
    不能因为探测时贴了一张图就把整张表判成「外来数据」。
    """
    if not values:
        return "empty"
    for row in values:
        if not row:
            continue
        for cell in row[:region_cols]:
            if cell is not None and str(cell).strip():
                first = values[0][0] if values[0] else None
                if first is not None and str(first).strip() == expected_first_header:
                    return "ours"
                return "foreign"
    return "empty"


def matrix_fits(values: list, first_row: int, last_row: int) -> bool:
    """写入的行数必须与声明范围严格相符。

    差一行就会让整段数据从错误的行开始铺开（表头被覆盖、全表错位），
    而接口照样返回成功。宁可在这里报错。
    """
    return len(values) == last_row - first_row + 1


def cell_at(values: list, row: int, col: int):
    """安全取 1-based 单元格"""
    if not values or row - 1 >= len(values):
        return None
    r = values[row - 1]
    if not r or col - 1 >= len(r):
        return None
    return r[col - 1]


# ---------------------------------------------------------------------------
# 计划
# ---------------------------------------------------------------------------


@dataclass
class RowPlan:
    row: int
    path: Optional[str]
    # 'ok'   本地文件可用，待贴图
    # 'empty' 本来就没有截图，图片列留空
    # 'bad'  有路径但文件有问题，需写失败备注
    kind: str
    reason: Optional[str] = None


def build_plan(ws, src_idx: int, last_row: int) -> list:
    plan = []
    for r in range(2, last_row + 1):
        path = ws.cell(r, src_idx).value
        if not has_local_image(path):
            plan.append(RowPlan(r, None, "empty"))
            continue
        reason = check_image_file(path)
        if reason is None:
            plan.append(RowPlan(r, str(path).strip(), "ok"))
        else:
            plan.append(RowPlan(r, str(path).strip(), "bad", reason))
    return plan


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def run_cli(argv=None, default_table=None, default_sheet=None) -> int:
    """独立脚本入口：参数平铺，不带 xlsx import 前缀。"""
    parser = argparse.ArgumentParser(
        prog="xlsx_to_feishu",
        description="把本地 xlsx 整表搬到飞书在线表格，并新增一列真实图片",
    )
    add_auth_args(parser)
    add_xlsx_args(parser)
    args = parser.parse_args(argv)

    if args.table is None:
        args.table = default_table
    if args.sheet is None:
        args.sheet = default_sheet

    try:
        return run(args)
    except FileNotFoundError as e:
        print(f"文件不存在: {e}", file=sys.stderr)
        return 2
    except FeishuError as e:
        print(f"错误: {e}", file=sys.stderr)
        return 2


def _fail(client, table, sheet_name, image_col, row, reason: str):
    """把真实失败原因写进该行图片列；返回备注写入失败时的异常（成功则 None）。

    返回值必须传给摘要：备注没写进表时，摘要里「原因已写入对应行图片列」
    那句话就是假的。只打一行日志不够——它会混在进度流里、也会被日志级别
    过滤掉，而失败清单才是操作者真正会读的地方。
    """
    note = failure_note(reason)
    try:
        client.write_range(table, Range.cell(sheet_name, row=row, column=image_col), [[note]])
        return None
    except FeishuError as e:
        logger.error(f"行 {row} 的失败备注也没写进去: {e}")
        return e


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def run(args) -> int:
    """同步流程主体。本地校验全部先做，再做需要网络的事。"""
    t0 = time.monotonic()

    if not args.table or not args.sheet:
        print("缺少 --table / --sheet", file=sys.stderr)
        return 2

    # ---- 1. 读本地 xlsx（纯本地，不需要凭据也不碰网络）------------------
    if not args.file.exists():
        logger.error(f"本地文件不存在: {args.file}")
        return 2

    wb = load_workbook(args.file, data_only=True)
    ws = wb[args.worksheet] if args.worksheet else wb.active
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    src_idx = find_column(headers, args.path_column)
    n_cols = len(headers)
    matrix = build_text_matrix(ws, n_cols)
    last_row = len(matrix)

    img_col = args.image_col.upper()
    img_col_idx = column_index_from_string(img_col)
    if img_col_idx <= n_cols:
        # 与 run_cli 的其它参数/用法错误一致：写 stderr，且在解析凭据之前
        print(
            f"图片列 {img_col} 与本地表已有列重叠（本地共 {n_cols} 列，"
            f"最后一列是 {get_column_letter(n_cols)}）。"
            f"--image-col 必须指向一个新列。",
            file=sys.stderr,
        )
        return 2

    plan = build_plan(ws, src_idx, last_row)
    n_ok = sum(1 for p in plan if p.kind == "ok")
    n_empty = sum(1 for p in plan if p.kind == "empty")
    n_bad = sum(1 for p in plan if p.kind == "bad")

    print("=" * 64)
    print(f"本地表   : {args.file}（worksheet={ws.title}）")
    print(f"          数据行 {last_row - 1} 行（第 2 行 → 第 {last_row} 行）"
          f"，{n_cols} 列")
    print(f"截图路径列: 第 {src_idx} 列（{args.path_column}）")
    print(f"目标表   : {args.table} / tab={args.sheet}")
    print(f"图片列   : {img_col}（表头「{args.header}」）")
    print(f"图片计划 : 待贴图 {n_ok}  本地文件有问题 {n_bad}  本就无截图留空 {n_empty}")
    for p in plan:
        if p.kind == "bad":
            print(f"           ⚠️  行 {p.row}: {p.reason}")

    # --dry-run 到此为止：不解析凭据、不建 Client，也就完全不碰网络
    if args.dry_run:
        # 分两类计数：kind == "bad" 的行不会贴图，只会在图片列写一条失败备注。
        # 早先把两者合并成「将贴图 N 张」，等于说了一句不实的话。
        selected = [
            p
            for p in plan
            if p.kind != "empty" and (args.only_row is None or p.row == args.only_row)
        ]
        will_paste = sum(1 for p in selected if p.kind == "ok")
        will_note = sum(1 for p in selected if p.kind == "bad")
        print("-" * 64)
        print(f"[dry-run] 将写入文本 {('A1:' + get_column_letter(n_cols) + str(last_row)) if not args.no_text else '(跳过)'}")
        print(
            f"[dry-run] 将处理 {len(selected)} 行到 {img_col} 列："
            f"贴图 {will_paste} 行，写失败备注 {will_note} 行"
        )
        print(f"[dry-run] 不实际写入，退出")
        print("=" * 64)
        return 0

    # ---- 2. 连接目标表（从这里开始才需要凭据与网络）----------------------
    app_id, app_secret = resolve_credentials(args.app_id, args.app_secret, args.env_file)

    with Client(
        app_id, app_secret, base_url=args.base_url, cache_file=args.cache_file
    ) as client:
        # 探测区间只看 A..最后一列（图片列在覆盖范围之外，不参与判断）
        probe = Range.box(
            args.sheet,
            first_col="A",
            last_col=get_column_letter(max(n_cols, 20)),
            first_row=1,
            last_row=max(last_row, 200),
        )
        existing = client.read_range(args.table, probe)

        state = assess_target(existing, str(headers[0]).strip(), n_cols)
        print(f"目标表现状: {state}")
        if state == "foreign" and not args.force:
            logger.error(
                "目标表已有非本程序写入的内容，为避免覆盖已中止。"
                "确认可以覆盖请加 --force"
            )
            return 1

        # 决定每行到底处理不处理
        todo = []
        for p in plan:
            cell = cell_at(existing, p.row, img_col_idx)
            if p.kind == "empty":
                continue
            if not should_process(cell, True, args.skip_existing):
                continue
            if args.only_row and p.row != args.only_row:
                continue
            todo.append((p, cell))

        # ---- 3. 写文本（只写 A..最后一列，绝不碰图片列）------------------
        if not args.no_text:
            # 表头拆成两笔：本地表头写 A1:<最后一列>1（正好 n_cols 个值），
            # 图片表头单独写图片列那一格。
            #
            # 两者必须解耦：曾经写成「n_cols+1 个值灌进 A1:<image_col>1」，
            # 范围宽度跟着图片列走、值个数却跟着本地列数走。本地表少于 10 列时
            # 范围比值宽，多出来的「截图」就落在第 n_cols+1 列而不是图片列，
            # 把那一格的既有内容悄悄覆盖掉；拒绝写入的探测又只看 A..最后一列，
            # 看不见这次覆盖。拆开后，图片列相邻与否都写不错。
            local_header_values = [[c if c is not None else "" for c in matrix[0]]]
            try:
                client.write_range(
                    args.table,
                    Range.box(args.sheet, first_col="A", last_col=get_column_letter(n_cols), first_row=1, last_row=1),
                    local_header_values,
                )
                client.write_range(
                    args.table,
                    Range.cell(args.sheet, row=1, column=img_col),
                    [[args.header]],
                )
            except FeishuError as e:
                logger.error(f"写入表头失败: {e}，中止")
                return 1

            if last_row > 1:
                end_col = get_column_letter(n_cols)
                # 这道门在当前推导下恒真（last_row 就是 len(matrix)），永远拦不到东西；
                # 真正防住错位的是下面 Range.box 里显式的 first_row=2。保留它是
                # spec §7.1 第 6 条的要求：将来若有人改了行数推导（例如从别处取
                # last_row），这道门会立刻把「行数与范围不符」拦下来。
                if not matrix_fits(matrix[1:], 2, last_row):
                    logger.error(
                        f"写入行数 {len(matrix[1:])} 与范围 A2:{end_col}{last_row} "
                        f"不符，中止（防错位覆盖）"
                    )
                    return 1
                try:
                    client.write_range(
                        args.table,
                        Range.box(args.sheet, first_col="A", last_col=end_col, first_row=2, last_row=last_row),
                        matrix[1:],
                    )
                except FeishuError as e:
                    logger.error(f"写入数据失败: {e}，中止")
                    return 1
            logger.info(
                f"文本已写入 A1:{get_column_letter(n_cols)}1、{img_col}1 与 "
                f"A2:{get_column_letter(n_cols)}{last_row}"
            )

        # ---- 4. 逐行贴图 -------------------------------------------------
        ok = failed = 0
        failures = []
        for i, (p, _cell) in enumerate(todo, start=1):
            if p.kind == "bad":
                # 本地检查已给出真实原因（如「本地文件不存在: <路径>」），
                # 直接写它，不必再去读一遍注定失败的文件
                reason = p.reason or "本地文件有问题"
                note_err = _fail(client, args.table, args.sheet, img_col, p.row, reason)
                failed += 1
                failures.append((p.row, reason, note_err))
                logger.error(f"[{i}/{len(todo)}] 行 {p.row} {reason}")
                continue

            try:
                data = Path(p.path).read_bytes()
            except Exception as e:
                reason = f"读取本地文件失败: {type(e).__name__}: {e}"
                note_err = _fail(client, args.table, args.sheet, img_col, p.row, reason)
                failed += 1
                failures.append((p.row, reason, note_err))
                logger.error(f"[{i}/{len(todo)}] 行 {p.row} {reason}")
                continue

            try:
                client.upload_image(
                    args.table, Range.cell(args.sheet, row=p.row, column=img_col), data
                )
                ok += 1
                logger.info(f"[{i}/{len(todo)}] 行 {p.row} 贴图成功（{len(data)//1024}KB）")
            except FeishuAPIError as e:
                reason = f"HTTP {e.http_status}, code={e.code}, msg={e.msg}"
                note_err = _fail(client, args.table, args.sheet, img_col, p.row, reason)
                failed += 1
                failures.append((p.row, reason, note_err))
                logger.error(f"[{i}/{len(todo)}] 行 {p.row} 贴图失败: {reason}")
            except FeishuTransportError as e:
                reason = str(e)
                note_err = _fail(client, args.table, args.sheet, img_col, p.row, reason)
                failed += 1
                failures.append((p.row, reason, note_err))
                logger.error(f"[{i}/{len(todo)}] 行 {p.row} 贴图失败: {reason}")

            if args.delay and i < len(todo):
                time.sleep(args.delay)

    # ---- 5. 汇报 ---------------------------------------------------------
    duration = time.monotonic() - t0
    print("=" * 64)
    print(f"完成。耗时 {duration:.1f}s")
    print(f"  贴图成功      : {ok}")
    print(f"  贴图失败(已备注): {failed}")
    print(f"  本就无截图留空 : {n_empty}")
    if n_bad:
        print(f"  本地文件有问题 : {n_bad}（见上方 ⚠️）")
    if args.skip_existing:
        print(f"  已存在图片跳过 : {len(plan) - n_empty - len(todo)}")
    if failures:
        print("-" * 64)
        print("失败明细（原因已写入对应行图片列）:")
        for row, reason, note_err in failures:
            flag = "" if note_err is None else f"  ⚠️ 备注写入也失败: {note_err}"
            print(f"  行 {row}: {reason}{flag}")
    print("=" * 64)
    return 0
