# feishu-kit

飞书开放平台电子表格客户端：鉴权、读区间、批量写、往单元格贴图。
只依赖 `aiohttp`，可被任意 Python 项目安装引用，也可当命令行工具单独使用。

## 安装

```bash
# 本机路径（改成 editable 就是改本仓库的这份代码）
uv add /path/to/pla/feishu_kit

# 或从 git 仓库的某个子目录
uv add "git+ssh://git@host/pla.git#subdirectory=feishu_kit"

# 本仓库自用：已是 uv workspace 成员，[tool.uv.sources] 里声明为 workspace+editable，
# 不需要再 uv add，改 feishu_kit/ 下的代码即刻生效
```

需要 xlsx 导入能力时加附加依赖：`uv add "feishu-kit[xlsx]"`。

## 用法

### 同步

```python
from feishu_kit import Client
from feishu_kit.models import Range

with Client(app_id=APP_ID, app_secret=APP_SECRET) as fs:
    rows = fs.read_range("Gfc...", "IiRzvw!A1:K101")
    fs.write_range(
        "Gfc...",
        Range.box("IiRzvw", first_col="A", last_col="J", first_row=2, last_row=101),
        matrix,
    )
    fs.upload_image("Gfc...", Range.cell("IiRzvw", row=30, column="K"), png_bytes)
```

### 异步

```python
from feishu_kit import AsyncClient

async with AsyncClient(app_id=APP_ID, app_secret=APP_SECRET) as fs:
    rows = await fs.read_range("Gfc...", "IiRzvw!A1:K101")
```

### 只用零件

不需要 `Client` / `AsyncClient` 门面时，可以直接拿零件：

```python
from feishu_kit import AsyncSheet, FeishuToken, RetryPolicy
```

### 构造范围：坐标一律具名

`Range.box` 的四个坐标与 `Range.cell` 的 `row` / `column` 都是 **keyword-only**：

```python
Range.box("Sheet1", first_col="A", last_col="J", first_row=2, last_row=101)  # "Sheet1!A2:J101"
Range.cell("Sheet1", row=30, column="K")                                      # "Sheet1!K30:K30"
```

原因值得写下来：`box` 的参数序是「两列在前、两行在后」，而 `Range` 的字段序是
「列、行、列、行」——两者**交错**。允许位置传参时，按字段序书写不会报错，只会
静默拼出一个垃圾范围串，而接口照样返回成功。本类型存在的全部理由就是让范围串
错不了，所以干脆不给位置传参的机会。`cell` 同理：`row` 是 int、`column` 是 str，
写反了只会得到 `"Sheet1!2K:2K"` 这样的东西，不会抛异常。

## 凭据

- **库不读环境变量，也不内置任何默认值。** `app_id` / `app_secret` 必须显式传入。
- **CLI** 从环境变量 `FEISHU_APP_ID` / `FEISHU_APP_SECRET` 读取，或用 `--env-file`
  指定一个 `.env` 文件（只支持 `KEY=VALUE` 与 `#` 注释）。
- 优先级：`--app-id`/`--app-secret` > 环境变量 > `--env-file`。

## 命令行

```bash
feishu-kit sheet meta   <table>
feishu-kit sheet read   <table> <range>
feishu-kit sheet write  <table> <range> --file data.json
feishu-kit sheet upload-image <table> --sheet IiRzvw --cell K30 --path a.png

feishu-kit xlsx import <file.xlsx> --table <token> --sheet <tab-id>
```

`--table` 是表格 token，`--sheet` 是 URL 里 `sheet=` 后面的 tab id。

### xlsx import 的行为约定

1. 本地表第 1 行为表头，数据从第 2 行起；在线表的行号与本地一致。
2. 数据行只写 A..本地最后一列（不含图片列），**绝不整列清空图片列**，因此中断后重跑不会丢已贴的图。
   表头拆成两笔写：本地表头写 `A1..<本地最后一列>1`（正好本地列数那么多格），新列表头
   单独写图片列那一格。范围宽度不跟图片列的位置走，图片列是否紧挨着最后一列都写不错位。
3. 单行失败把真实原因写进该行图片列（前缀 `❌`）后继续，不写笼统标签、不留空、不中止整批。
   接口错误原样带 `HTTP <status>, code=<code>, msg=<msg>`，本地问题（文件不存在等）写本地原因。
4. 本地本就没有图片的行，图片列留空——那是「没有」而非失败。
5. 目标表里已有**非本程序写入的内容**则拒绝写入，需 `--force`；判据只看将被覆盖的区间。
   若该区间是上次本程序自己写的（A1 仍是本地表头）则直接续跑，不需要 `--force`。
6. 写入行数必须与声明范围严格相符，不符即中止，防止错位覆盖。

## 异常与重试

```
FeishuError                 基类
├── FeishuAuthError         拿不到 token / 凭据无效
├── FeishuAPIError          接口返回 code != 0，带 .code / .msg / .http_status
└── FeishuTransportError    网络错误、超时、连接中断
```

- **重试**：网络错误、超时、HTTP 429、可重试的 5xx（500/502/503/504），以及**飞书自己的
  限流错误码**（`RATE_LIMIT_CODES`，实测 `code=90217` / `msg=too many request`）。
  退避为指数 + 抖动（±50%）：多台机器共用同一个文档时，固定节拍重试会互相挤成共振。
  `RetryPolicy.max_retries` 是「总共发几次请求」而非「重试几次」：默认 3 即最多发 3 次（含首次）。
- **不重试**：HTTP 4xx 其余状态、其余业务 code——重试改变不了结果。
- 限流的特殊之处：它走的是 **HTTP 200/400 + 业务 code**，不是 HTTP 429。只按状态码判
  可重试等于一次限流就零重试（调用方看到的是一行写了一半就断在那里）。故限流码单独列为
  一类；重试耗尽后抛 `FeishuTransportError`，消息里保留飞书原始 `code` / `msg`。
- token 在每次请求前自动取用，临近过期（提前 10 分钟）自动刷新；但接口在请求中途
  判定 token 失效时不会自动重取重试，会原样抛 `FeishuAPIError`。
- 超时与重试次数通过 `RetryPolicy` 覆盖（读 30s / 写 60s / 贴图 90s）。

## 限制

**同步 `Client` 不能在运行中的事件循环里使用**：它内部持有一个常驻事件循环
（`asyncio.new_event_loop()` + `run_until_complete`），借此做到「不重复建连」，
也因此不能在已有事件循环里调用。
在异步环境里请改用 `AsyncClient`；误用时抛的是 `FeishuError` 并带有明确提示，
不是裸的 `RuntimeError`。

## 这个包不包含什么

抖音/头条抓取、Playwright 截图、程序到期校验、通知（群机器人 / 企业微信）——
这些与飞书表格是不同层次的事情，留在各自的调用方里。包只做飞书本身。
