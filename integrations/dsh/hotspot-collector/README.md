# 热点与话术 · DSH 插件与工具指南

此目录包含桌面侧栏、DSH 工具和宿主搜索适配器。先从仓库根目录安装 Python 依赖，再将本目录的绝对路径添加到 DSH 插件管理。仓库内的 `pipeline/` 提供本地服务、网页和 SQLite 存储。[安装与开发说明](../../../README.md)

## 从一条线索读到原帖

1. 在 DSH 侧栏打开「热点与话术」的「热点采集」，输入「考试报名」查已有样本，或者在对话中调用 `hotspot_find({"keyword":"考试报名","limit":3})`。刚安装时没有历史样本。
2. 如需新的抖音作品，从 DSH 工作台按选题发现候选，或给出作品链接，再选浅采或深读。服务保留实际读到的评论、父评、原帖链接和采样时间。部分成功与空结果可在批次中查看。
3. 打开「跨平台采集」，选择其他来源并搜索或刷新。从返回列表选择原帖。支持读评的来源提供采样入口；知乎和 V2EX 目前提供线索及回链。
4. 在「需求地图」中点开问题色块查看证据。「整理本来源评论」支持把已有原话归入同一问题，并保留原帖入口供人工复核。

在网页点击「使用方法」或调用 `hotspot_help({})` 查看流程。传入工具名即可查看参数、样例和操作影响，例如 `hotspot_help({"tool":"hotspot_collect"})`。[使用指南 JSON](lib/usage.json)

## 话术写作

1. 在 DSH 侧栏切到「话术写作」，挑一个场景。也可在会话里调用 `huashu_help({})` 查看七种用法，或用 `huashu_help({"scene":"sales"})` 读取「讲产品」示例。
2. 核对本机归档的来源和日期，点原帖旁的「带到写作」，再点「放入」加入当前组。补充准备写给谁、哪些事实已核实、哪些内容不能承诺。切换场景前后的草稿彼此独立，关闭面板前请自行保存。
3. 先读一遍生成的提示，确认已去除私人信息，再复制到会话。安装了对应技能的环境可使用 `/huashu`。本仓库不附带个人技能目录。若宿主没有这条命令，去掉开头的 `/huashu`，将余下要求作为普通消息发送即可。模型由当前会话提供，提交后适用其数据和计费规则。

`huashu_prepare` 用于准备写作材料。公开版不附带个人素材库、视觉模型、图片特征或表情包，空库可先用文字场景。需要抽取本机授权视频帧时才用到 PATH 中的 ffmpeg。请勿提交私人对话、图片库或凭据。

如需使用自己的表情包，请在仓库根目录下新建 `outputs/表情包库/inbox`，放入有授权的 PNG 或 GIF。用 `huashu_sticker_import` 预检文件名、来源与授权信息，人工确认范围和原图摘要后，才可设置 `approved=true` 并附预检的 SHA-256 导入。素材库保留在本机，Git 忽略 `outputs/`。

## 账号与外部来源

| 来源 | 准备与支持范围 |
| --- | --- |
| 抖音 | 使用本人授权的抖音开放平台 CLI。读评需要 `video get`、`comment list`、`comment reply-list` 等命令。Windows 适配器优先选取本机 `douyin-open-cli/releases/1.0.10/unpacked` 下的可执行文件，再查常规安装目录和 PATH。选题发现使用 DSH 宿主的网页搜索。[抖音开放平台](https://developer.open-douyin.com/) |
| B 站 | 查询公开作品与评论，实际可读性以站点返回为准。 |
| 小红书、X、Reddit | 通过可选的 TikHub 通道访问。未启用时这些入口不可用。 |
| 腾讯频道 | 在本机安装并登录腾讯频道 CLI。适配器支持从 PATH 查找，也可将 `TENCENT_CHANNEL_CLI` 指向可执行文件的绝对路径。[腾讯频道社区工具](https://github.com/tencent-connect/tencent-channel-community) |
| 微博 | 连接器会核验微博账号的免费体验状态。如需仓库内独立安装，从根目录运行 `npm install --prefix pipeline/data/source-tools/weibo --no-save --no-package-lock @weibo-ai/weibo-cli@0.9.10`，再运行 `.\pipeline\data\source-tools\weibo\node_modules\.bin\weibo-cli.cmd auth login`。[微博官方接入说明](https://open.weibo.com/cli/quickstart) |
| 知乎 | 在本机为采集服务设置 `ZHIHU_ACCESS_SECRET`，设置后重新启动对应进程。搜索和热榜会先检查当前接口的免费额度。[知乎开放平台](https://developer.zhihu.com/) |
| DCloud、V2EX | 使用 GitHub 公开 Issue 接口和 V2EX 公开热榜。关键词筛选当前列表，成功结果可复用一小时。[GitHub Issues API](https://docs.github.com/en/rest/issues/issues#list-repository-issues) · [V2EX API 与使用说明](https://www.v2ex.com/p/7v9TEc53) |

**TikHub 付费通道默认关闭。** 确认愿意承担接口费用后，才向本地采集服务进程设置 `TIKHUB_ENABLED=1`，并通过 `TIKHUB_API_KEY_FILE` 指定仓库外的私有密钥文件，或提供 `TIKHUB_API_KEY`。启用后抖音可优先走该通道。用 `hotspot_budget({})` 查看本地估算，实际扣费以账号为准。撤销开关并重启对应进程即可停用。只看本地样本不需要配置这些变量。

配置通道后，仍需逐次确认费用。在 DSH 面板核对提示，使用工具时仅在用户明确授权本次付费操作后传入 `allow_paid=true`。启用 TikHub 时，直接调用本机服务的以下 POST 请求也需要本次确认，缺少 `X-Hotspot-Cost: confirmed` 时会返回 HTTP 428。

- `/api/runs` 与 `/api/topics`
- `/api/problems/sources/{platform}/{action}`，其中平台取 `xiaohongshu`、`twitter`、`reddit`，操作取 `search` 或 `read`

## 从 DSH 调用

| 工具 | 用途 |
| --- | --- |
| `huashu_help` / `huashu_prepare` | 看写作示例、准备当前会话的写作材料 |
| `hotspot_search` | 综合检索已归档的线索，可选公开源和限额来源 |
| `hotspot_budget` | 查看本机预算记录 |
| `hotspot_help` / `hotspot_find` | 看使用方法、按关键词查已有样本 |
| `hotspot_topic_search` / `hotspot_topic_read` | 发现并筛选抖音候选，按 `topic_id` 回查选题进度和证据 |
| `hotspot_collect` / `hotspot_runs` | 对指定作品发起采样、列出最近批次 |
| `hotspot_leads` / `hotspot_evidence` | 读取一个批次的精简线索或完整证据 |
| `hotspot_source_search` / `hotspot_source_read` | 按来源搜索，再给可读原帖传入同一来源返回的编号 |
| `hotspot_dcloud` / `hotspot_v2ex` | 查公开来源的缓存，按需请求刷新 |
| `hotspot_problem_batch` / `hotspot_problem_suggest` | 读待归组证据，经同意后提交归组建议 |

采集请求支持稳定的 `request_id`。遇到超时，沿用同一个请求号和相同参数查询或重试，可以取回原批次。同一个请求号配上不同采集参数，会收到 HTTP 409。查询已有报告和历史样本可在本机完成。按选题联网发现使用宿主搜索服务，按作品采样会消耗平台的接口次数。

普通采集不会启动模型。「Fast 深读」需在 DSH 内手动触发，最多向经插件核验的 DeepSeek 官方直连通道发送五条脱敏摘录和父评，结果附有原文出处。插件会检查模型与时段条件，实际价格和额度按使用者的账号计算。[DeepSeek 官方计价](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)

## 热点日报和定时任务

- `hotspot_radar_read({"mode":"daily"})` 从本地读取报告。可传北京时间日期，或用 `special` 读取已有专项报告。
- `hotspot_radar_collect({})` 可返回当天已保存的日报。如需在 DSH 发起新的日常采集，在本机向 DSH 进程提供 `HOTSPOT_RADAR_NETWORK=1` 并重启宿主。单次手动调用会使用已授权平台及公开来源，默认目标是实读 6 篇原帖，来源不足时按实际覆盖返回；重复调用复用批次。读取和采集本身无需模型。
- `hotspot_radar_publish` 将当前批次的 1–3 条研判写回本地报告，要求提供同一批实际读到的原帖链接。同样的内容可再次提交，冲突版本须人工核对。通过模型撰写研判时按自己的模型账户计费。
- `/radar?view=range` 汇总日期范围，`/radar?date=YYYY-MM-DD` 查看单日。日常/专项报告与请求回执位于 `outputs/hotspot-radar/`。主数据库默认是 `pipeline/data/workflow.sqlite3`，若启用了独立需求地图副本，也需保留 `pipeline/data/problem-map-preview.json` 及其指向的数据库。迁机请对 SQLite 做一致性备份，账号和 DSH 插件挂载在新机重新配置。

**可选的本机定时。** 安装或打开插件默认不注册日程。确需每天北京时间 07:00 自动采集并运行 DSH 研判时，先确认平台接入和模型费用。向 DSH 进程同时提供 `HOTSPOT_RADAR_NETWORK=1` 和 `HOTSPOT_RADAR_SCHEDULE=1`，再在仓库根目录运行以下 PowerShell 写入当日申请，随后重启 DSH。Windows PowerShell 和 PowerShell 7 均适用。

```powershell
$dir = New-Item -ItemType Directory -Force -Path '.\outputs\hotspot-radar-deployment'
$day = [DateTimeOffset]::UtcNow.ToOffset([TimeSpan]::FromHours(8)).ToString('yyyy-MM-dd')
$approval = @{ date = $day; action = 'enable_daily_7' } | ConvertTo-Json
[IO.File]::WriteAllText((Join-Path $dir.FullName 'approved.json'), $approval, [Text.UTF8Encoding]::new($false))
```

申请仅消费一次。默认等待下一个计划时刻；请在 DSH 日程和本地 `outputs/hotspot-radar-deployment/` 回执核对实际创建结果。暂停或删除已经建立的日程须通过 DSH 的日程管理。预算钩子只针对已绑定的晨报会话，按本地规则估算，实际费用取决于提供方。

## 从本机脚本调用

Python 服务默认监听 `127.0.0.1:18791`。下面示例仅查询已有记录，方便验证接入。

```powershell
$api = 'http://127.0.0.1:18791/api'
$keyword = [uri]::EscapeDataString('考试报名')
Invoke-RestMethod "$api/discover?q=$keyword&limit=3"
Invoke-RestMethod "$api/usage"
```

独立浏览器与 DSH 可以查看同一个本地服务。若机器已有一套采集器服务占用 18791，插件会先核对服务身份并复用它。在验证新代码时，可先用独立端口调试；要将桌面切到新的代码和数据库时再安排切换。

## 实现参考

DSH 宿主工具沿用 DeepSeek Harness 的 Cordis 插件机制。缓存更新与关键词观察的设计参考 NewsNow 和 TrendRadar。源码仓库随附本项目的适配器、界面和测试；外部宿主、各平台 CLI、服务端与平台数据由各自提供方管理。[DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) · [NewsNow](https://github.com/newsnext/newsnow) · [TrendRadar](https://github.com/sansan0/TrendRadar)
