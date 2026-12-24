# 热点与话术 · DeepSeek Harness 插件

**从一条原帖，到一句有依据的产品介绍。** 在「热点采集」中读到有人说，整理访谈最费时间的是反复回听、核对人名。把这条线索带进「话术写作」，选择「讲产品」，补上产品能做什么、有哪些限制，再交给当前会话起草。核对来源和措辞后，由你决定怎么用。

**1.9.0** 将原「热点采集器」与话术写作合并。继续使用这个仓库和原插件包 `@weicheng/dsh-hotspot-collector`，无需再安装第二个侧栏插件。

![在话术写作的讲产品场景中核对待选素材、独立草稿和产品限制](docs/screenshots/writing-workbench.png)

*新版插件组件由 Edge 渲染，宿主、素材、日期与产品均为模拟示例。*

## 先找证据，再写草稿

从一个场景词开始，找到人们正在讨论的原帖，再顺着评论和回复读出具体问题。采集器把来源链接、采样时间和评论上下文保存在本机。做产品调研时，可以从「考试报名」这类宽泛选题出发，把遇到同一障碍的原话归到需求地图，再打开原帖复核。热点流量地图可以按天或一段日期汇总读过的原帖、评论和来源覆盖。

你可以在 **DeepSeek Harness 桌面侧栏**操作，也可以在同机浏览器查看工作台。接入 DSH 后，Agent 能通过工具查同一批记录、读取父评论，或按选题调用宿主搜索发现新的抖音作品。[桌面插件与工具指南](integrations/dsh/hotspot-collector/README.md)

**话术写作在 DSH 侧栏使用。** 可以回消息、聊热梗、写帖子或口播、讲产品、改人机腔、拆书学写。各场景分别保留当前输入，离开面板前请另存需要的草稿。可先查本地近 3 天或 7 天的素材，再挑选带入。复制提示时不会自动对外发布。独立浏览器提供采集与地图，写作入口依赖桌面宿主。[如何在没有 /huashu 命令时使用](integrations/dsh/hotspot-collector/README.md#话术写作)

## 采集与地图预览

**在采集工作台读原话。** 从左侧选一个批次，右侧可以连着读评论与回复，再沿链接回到原作品。以下三图为之前版本的浏览器演示，评论、批次和统计数字均为虚构。

![采集工作台展示报名照片上传的演示批次，以及两组评论和对应回复](docs/screenshots/collection-workbench.png)

**看哪些问题被提得最多。** 在需求占比画板里，色块面积代表提及次数。点开色块，可读对应评论和原帖；切换到「跨作者复现」可对比同一问题出现在多少位作者的作品中。

![需求占比画板按提及次数展示五个演示问题](docs/screenshots/demand-map.png)

**追踪最近一段时间实读了什么。** 热点流量地图按北京时间选择日期范围，列出本期记录、已覆盖来源和缺少采样的日期。点开日期可回查当天的原帖与评论。

![热点流量地图展示演示日期范围内的原帖、记录天数和来源覆盖](docs/screenshots/hotspot-radar.png)

## 哪些来源能做什么

默认先用综合搜索查本机记录。需要扩大范围时，公开源模式可补查 B 站、V2EX 和 DCloud，限额模式还会尝试微博与知乎。只向外部平台提交可公开的检索词。

| 来源 | 发现入口 | 可带回的材料 |
| --- | --- | --- |
| 抖音 | 从 DSH 按选题发现候选作品，或直接粘贴作品链接、ID | 通过支持读评的官方 CLI，或自行启用的 TikHub，读取评论和部分楼中楼 |
| B 站 | 搜索公开视频 | 读取可访问的评论，保留原帖链接 |
| 小红书、X、Reddit | 可选的 TikHub 连接器 | 需另行启用并配置账号，联网查询及读评可能收费 |
| 腾讯频道、微博 | 搜索帖子或博文 | 从结果选原帖后采样评论。腾讯频道可读回复。微博热搜由账号权限决定 |
| 知乎 | 搜索或热榜 | 问答、文章线索和原文链接。连接器在请求前检查该接口的免费额度 |
| DCloud | 查看 uni-app 官方 GitHub 仓库近期更新的 Issue | 问题描述、原帖与该 Issue 的评论 |
| V2EX | 查看当前社区热榜 | 话题标题、回复数和原帖链接 |

**费用与隐私。** 查本地历史无需平台账号。TikHub 默认关闭，启用后也会影响抖音采集通道。宿主搜索、付费补采和模型调用均可能消耗额度。可先用 `hotspot_budget({})` 查本地预算记录。联网采样按需触发，来源权限、剩余额度和平台返回条数会影响结果。DSH 内的「Fast 深读」是可选的模型调用，会把选中的脱敏评论摘录发送给模型，并可能产生费用。页面内的「使用方法」说明了各操作的影响。[接口与权限指南](integrations/dsh/hotspot-collector/lib/usage.json)

## Windows 快速启动

准备 Git 和 Python 3.12，在 PowerShell 运行以下命令。首次启动会创建本地 SQLite 数据库，历史列表从空白开始。

```powershell
git clone https://github.com/liu203569820-cpu/dsh-hotspot-collector.git
cd dsh-hotspot-collector
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe .\pipeline\hotspot_service.py
```

在浏览器打开[本机采集工作台](http://127.0.0.1:18791/)或[需求地图](http://127.0.0.1:18791/problems)。在第二个 PowerShell 窗口运行以下只读检查。服务准备就绪时，第一条返回 `ok=True` 和 `service=hotspot-collector`，第二条列出已有批次。

```powershell
$api = 'http://127.0.0.1:18791/api'
Invoke-RestMethod "$api/health"
Invoke-RestMethod "$api/runs"
```

如果 18791 上已经运行了另一套工作台，可给开发副本指定独立端口和数据库，再访问对应的浏览器地址。DSH 插件使用固定的 18791，此开发副本可单独用于调试。

```powershell
.\.venv\Scripts\python.exe .\pipeline\hotspot_service.py --port 18793 --db .\pipeline\data\dev.sqlite3
```

## 查看日报和区间地图

打开[本机热点流量地图](http://127.0.0.1:18791/radar?view=range)，选择日期范围。地图汇总本机记录，可包含每日采集、专项或手动采样。新装空库会显示暂无样本。查看已有数据无需联网，需求画板可能将已有证据同步到本机数据库。

如要实际采集当天日报，先安装并授权需要的来源，然后在仓库根目录手动执行下列命令。该操作会访问平台，并在 `outputs/hotspot-radar/` 写入批次、来源回执和报告。同一北京时间日期与模式使用同一批次。平台权限、限流或中途失败会体现在覆盖情况里。

```powershell
.\.venv\Scripts\python.exe .\pipeline\hotspot_radar.py --mode daily --allow-network
```

DSH 也能手动读取日报、发起日常采样、给已有原帖写研判。新安装默认关闭日报联网和定时任务；账户、历史样本和模型额度需要使用者自行配置。[宿主工具和可选定时配置](integrations/dsh/hotspot-collector/README.md#热点日报和定时任务)

## 接入 DeepSeek Harness Desktop

从仓库根目录运行 `(Resolve-Path .\integrations\dsh\hotspot-collector).Path`，复制输出的绝对路径。在 DSH 的「插件」页添加第三方插件，粘贴该路径并启用。打开侧栏的「热点与话术」，或者在 DSH 对话中调用 `hotspot_help({})`。宿主兼容范围写在插件清单的 `engines.dsh`；这套插件和 Python 服务需要保存在同一个克隆目录下。[插件清单](integrations/dsh/hotspot-collector/package.json) · [DSH 官方插件管理说明](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/client/ui-plugin-manager/README.md)

## 从旧版升级

保留原克隆目录和 SQLite 数据。更新前先停止自己启动的服务，备份数据库、采样报告和本地配置，检查 `git status`。有自定义改动时先单独保存。干净的主分支可用 `git pull --ff-only` 更新，按上方步骤更新 Python 依赖，再重新加载插件。确认侧栏同时显示「热点采集」和「话术写作」，并能查到旧批次。其他目录中运行的旧服务可能仍占用 18791，切换前请先核实服务身份。

## 开发与更新

| 要改什么 | 从哪里开始 |
| --- | --- |
| 本地 HTTP 服务、数据源与需求地图 | [pipeline](pipeline/) |
| 浏览器界面、样式和交互 | [pipeline/hotspot_ui](pipeline/hotspot_ui/) |
| 七类写作场景、素材准备和本地素材匹配 | [lib/writing](integrations/dsh/hotspot-collector/lib/writing/) |
| DSH 侧栏、工具和宿主搜索 | [integrations/dsh/hotspot-collector/lib](integrations/dsh/hotspot-collector/lib/) |

在同一个克隆目录持续开发。开始修改前用 `git switch main` 与 `git pull --ff-only` 同步，然后用 `git switch -c feature/my-change` 建分支。仓库的 Windows 测试可在根目录运行，需要 Python 3.12、Node.js 24 和已安装的 Microsoft Edge。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
$env:PLAYWRIGHT_NODEJS_PATH = (Get-Command node.exe).Source
.\.venv\Scripts\python.exe -m pytest -q pipeline/tests
node --test "integrations/dsh/hotspot-collector/test/*.test.js"
```

用 `git status` 和 `git diff` 核对改动，提交相关文件后运行 `git push -u origin HEAD`，即可在 GitHub 发起 Pull Request。GitHub Actions 会对提交运行回归测试。实际平台的登录、取数和模型额度需在自己的授权环境中验证。

数据库默认位于 `pipeline/data/workflow.sqlite3`。本地采样、账号凭据、平台 CLI 和数据库应留在使用者机器上。代码采用 Apache-2.0 许可证；各平台服务与外部工具按各自条款使用。[LICENSE](LICENSE)
