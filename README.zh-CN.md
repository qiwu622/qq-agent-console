# QQ Agent Console

**在 QQ 中交给 Agent 任务，在一个面板里管理对话、模型与执行过程。**

[English](README.md) · **简体中文**

QQ Agent Console 将 QQ 群聊、私聊接入 Agent 执行环境，并提供一个用于查看任务、配置模型和管理运行状态的 Web 控制台。项目包含 AstrBot 桥接插件、持久化任务账本、管理 API 和 React 前端。

你可以在 QQ 中发起请求，在执行过程中补充图片或指令，再到面板查看任务进度和结果。**模型服务商、模型和 Harness（Agent 执行器）分别配置**，目前已接入 **Codex、Claude Code 和 DeepSeek Harness（DSH）**。

> **当前定位：** 自托管 QQ Agent 集成项目。新增[独立运行入口（预览版）](docs/standalone.md)：直接接 OneBot，无需安装 AstrBot；已有 AstrBot 用户继续使用插件入口。两种方式共用对话、插入和记忆逻辑，均需 QQ 登录组件、模型 API 和对应执行服务。新实例有独立初始化命令，旧服务器脚本仍含部署假设，不能作为通用安装器直接运行。

[本地预览](#本地预览) · [主要功能](#主要功能) · [执行器支持情况](#执行器支持情况) · [部署接入](#部署接入) · [测试与验收](#测试与验收)

## 主要功能

### 执行过程中，也能继续对话

- **消息先保存，再执行：** 收件箱持久化保存消息和附件，群聊可以在已有任务执行时继续提交请求。
- **多人请求保持归属：** 任务、图片、权限和答复绑定发送人及原始消息，支持分别引用回复。
- **主动等待补充：** Agent 可通过 `qq_watch_followups` 监听同一发送人的后续消息，包括不再 @ 机器人的补图。默认最多五分钟、十二条，并可补收监听开启前已经到达的后续消息。
- **管理员与公共任务分开调度：** 两类任务各有一个执行槽，群聊长任务不会占用管理员执行槽。
- **明确区分进度和完成：** 过程回复、等待补充、受阻和最终结果分别记录；发出一句文字或连接断开，都不会单独作为任务完成的依据。
- **随时查询任务：** “机器人帮助”“我的任务”“任务详情 编号”等指令直接读取任务记录，长任务执行中也可使用；查询不占补图额度，任务完成与 QQ 最终回复回执分别展示。[聊天指令](docs/chat-commands.md)

### 可搜索的对话记忆与附件保存

每个群和私聊维护独立记忆：近期对话、较早摘录、相关历史和用户明确保存的资料。Agent 可按需调用 `qq_memory_search`、`qq_memory_read` 回查来源；明确要求遗忘时，排除本人的记忆来源并保留执行审计。压缩采用本地摘录，不额外调用摘要模型。普通闲聊保留收发记录，但不计入工作任务列表。[设计与边界](docs/adr/0002-conversation-memory.md)

收到的 QQ 附件链接后台尝试转存；已保存副本可用新会话凭据重新读取，不因旧链接过期或收到其他文件而被删除。单文件保存上限为 100MiB，可用磁盘少于 1GiB 时停止新增副本并记录原因。已经丢失的历史文件不自动恢复。模型处理另受执行器限制，当前 HAPI 自动上传仍上限 50MiB，详见[验收与边界](docs/iterations/attachment-size-100m.md)。

### 日常管理集中在一个面板

界面默认使用**白色日间模式**，可切换为**赛博朋克夜间模式**。正文与导航独立滚动，顶部栏保持可见；窄屏弹窗的操作按钮可正常触达，任务筛选可随导航和刷新保留。

| 页面 | 可以查看或管理的内容 |
|---|---|
| 工作台 | 未结束任务（含等待补充与受阻）、待处理事项、分别检测的组件健康状态 |
| 任务 | 任务状态、进度、结果、附件、实际记录的执行耗时及当前可用操作 |
| 会话 | 群聊与私聊记录，以及关联任务 |
| 设备与执行器 | 执行节点、已登记的 Codex 桌面对话监控、续接与通知回执 |
| 模型与行为 | 服务商连接、模型列表、能力验证及带版本历史的管理员/公共执行配置 |
| 记忆与资料 | 已保存的信息、作用范围、版本编辑，以及断网后新增/修改/删除结果核对 |
| 系统 | QQ 登录与扫码恢复、组件检测、诊断信息和管理操作审计 |

QQ 账号登录、OneBot 消息连接和电脑桥接分别检测，并显示观测时间。未知或离线连接不会因为进程存在就显示正常。配置好 QQ 登录管理入口后，管理员可在需要登录时查看或刷新二维码；已有离线会话不会被自动替换成另一个账号。

任务详情在有真实记录时展示等待调度、准备执行、执行、首个可见输出和 QQ 送达耗时。缺少记录时保留“尚无记录”，多人共享执行轮次会明确标注。首个可见输出不是模型首 token，执行器提交次数也不等于模型 API 调用次数。

任务列表、打开的任务详情和模型回执会自动更新，后台标签页暂停查询；刷新暂时失败时保留已有数据，模型草稿不会被覆盖。送达状态只依据最终答复的有效消息回执，进度短答不会被当作最终送达。失败说明区分断流、限流、认证异常和执行停滞，模型页展示最近一次确认的配置版本与时间。

工作台与设备页在可见时每十五秒更新，支持手动刷新。读取失败会保留上次数据、显示刷新时间并标明状态待核对；三十秒读取超时后可手动重试。任务总数与当前展示数量分别显示，点击“查看全部未结束任务”保留对应筛选。

### 常用聊天指令

群聊先 @机器人，私聊直接发送。状态查询不调用模型，也不会被当作补充材料或审批答案。

| 输入 | 行为 |
|---|---|
| `机器人帮助` / `/bot help` | 查看支持的指令 |
| `我的任务` / `最近任务 2` | 查询当前窗口自己的未完成任务，或翻看最近记录 |
| `任务详情 编号` | 分别查看任务进展、结果和 QQ 最终送达回执 |
| `取消当前任务` / `取消任务 编号` | 取消自己在当前窗口的目标，不影响其他人；在途操作结束前显示取消待确认 |
| `当前模型` / `/bot model` | 查看新轮次配置与最近一次执行端确认 |
| `继续任务 编号 补充内容` | 继续自己的明确目标；多项未完成时不猜测归属 |
| `新任务：具体目标` | 提出新目标，不清空群里其他人的上下文 |
| `桌面监控状态` / `停止桌面监控` | 管理员私聊查询或停止已登记监控 |
| `课表状态` / `/bot timetable` | 管理员私聊查询今天的课表安排、后台状态与送达确认 |

桌面监控需明确指定对话；网络失败续接需单独授权。只有电脑确认同一轮次因网络失败结束、没有活动轮次或待审批时才尝试续接，每条登记最多三次、间隔至少一分钟。断线本身、正常结束和主动停止不会触发；回执不明不重发。监控期间申请临时亮屏，全部监控结束后释放；面板中的亮屏租约遥测尚未接入，仍显示未知。

课表查询不会补发、重放或向群聊暴露配置；旧发送目标的回执不会当成当前目标已收到。详见[聊天指令与状态说明](docs/chat-commands.md)及[课表配置](docs/timetables.md)。

### 服务商、模型、执行器分别选择

| 概念 | 负责配置什么 |
|---|---|
| **服务商 Provider** | 网站地址、API 地址、接口协议和凭据 |
| **模型 Model** | 从服务商拉取或手动填写的模型 ID |
| **执行器 Harness** | 负责组织执行轮次、调用工具的 Agent 运行程序 |
| **执行配置 Profile** | 为管理员或公共任务选择服务商、模型、执行器及推理等级 |

在「模型与行为」中添加服务商，测试连接并拉取模型列表，再选择模型 ID，或手动填写模型 ID，最后保存兼容的执行配置。**网站地址用于说明服务商；模型发现连接的是 API，不是抓取网站页面。**

模型发现支持 OpenAI 兼容、Anthropic 和 Gemini 的模型列表接口；自定义协议需要手填模型 ID。能够拉取模型列表，并不等于所有执行器都能使用该服务商。

选择新组合前，面板分别验证对应推理接口的**文字、真实工具调用与结果续接、四张独立图片**。文字与工具必须通过；图片结果单独展示，失败时不会将该组合视为支持看图。测试只使用合成输入，不发送 QQ 历史，也不给模型可执行的 QQ 工具。**接口能力验证不代表真实 Harness 已验收**，实际任务使用什么配置，以执行端回执为准。

配置变更在**下一轮任务**生效，运行中的任务继续使用启动时的配置。Codex 通过不可变的 Responses 路由记录所选服务商、模型与凭据快照；配置历史支持为后续任务恢复旧版本，不重放已有任务。安装方式、协议范围及回退边界见[模型验证与服务商切换](docs/provider-switching.md)。

## 系统结构

```mermaid
flowchart LR
    QQ[QQ 群聊与私聊] --> Bot[AstrBot 桥接插件]
    Bot <--> Ledger[(收件箱、任务与回执)]
    UI[Web 管理面板] --> API[管理 API]
    API --> Ledger
    API --> Profiles[服务商与执行配置]
    Profiles --> Bot
    Bot --> HAPI[HAPI / Codex]
    HAPI --> Relay[不可变 Responses 路由]
    Relay --> Upstream[Responses 模型接口]
    Bot --> Native[原生执行服务]
    Native --> Claude[Claude Code]
    Native --> DSH[DeepSeek Harness]
    HAPI <--> Tools[按任务授权的 QQ 工具]
    Claude <--> Tools
    DSH <--> Tools
    Tools --> Bot
    Tools -. 经授权的桌面操作 .-> PC[可选 Windows / WSL 桥接]
```

QQ 机器人与面板读取同一份任务账本。执行器结束、任务完成和 QQ 消息送达分别确认；中断的外部操作不会自动重放。

原生执行器以动态系统用户运行，使用独立临时目录，通过绑定当前任务的凭据访问 QQ 工具。已保存的服务商密钥不会回传浏览器。可选的桌面能力使用独立认证桥接，并继续受管理员权限约束。

## 执行器支持情况

下表说明当前适配器边界及已有验收记录。Claude Code、DSH 的下列结果来自 **2026-09-21**，不代表所有上游模型都具备相同能力，也不代替后续部署的独立验收。

| 执行器 | 服务商要求 | 已验证内容 | 当前边界 |
|---|---|---|---|
| **Codex** | 经 QQ 专用不可变路由接入的 OpenAI 兼容 Responses 接口 | 原有 QQ 执行链、模型与推理等级确认；仓库已提供路由实现和回归覆盖 | 需先部署路由服务；仅有模型列表或 Chat Completions 接口并不足够，上线前须验证实际服务商与执行器组合 |
| **Claude Code** | Anthropic 兼容 API | 使用 `glm-5.3-flash` 验证私聊、四人交错插入、四张独立图片 | 图片能力须按实际服务商与模型组合单独验证并启用 |
| **DeepSeek Harness** | 兼容 DeepSeek 的 Chat Completions API，包含其推理字段 | 使用 `deepseek-v4-pro` 验证私聊和四人交错插入 | 当前测试链路不支持图片，该链路未启用图片处理 |

原生适配验收使用 Claude Code **2.1.161** 和 DSH **0.1.0-rc.8**。DSH 的依赖版本已保存在 [runtime 锁文件](infra/native_harness/runtime/package-lock.json)中。

原生 Claude Code、DSH 工作进程目前开放对话和经授权的 QQ 工具，未开放直接操作宿主机 Shell、文件系统，也未开放工作进程临时目录文件的直接导出。切换执行器不会迁移原生 CLI 会话；上下文延续依赖 QQ 任务与对话记录。本版本未实现电脑电源控制。

具体配置见[原生执行服务说明](infra/native_harness/README.md)，测试范围见[验收记录](docs/native-harness-acceptance.md)。

## 本地预览

**需要：** Node.js 22+ 和 npm。仅查看前端不需要 QQ 凭据，也不需要启动机器人。

在仓库根目录执行：

```sh
cd web/admin
npm ci
npm run dev -- --host 127.0.0.1
```

打开 **[http://127.0.0.1:5173/?mode=demo](http://127.0.0.1:5173/?mode=demo)**。如果端口已被占用，以 Vite 输出的端口为准。

`?mode=demo` 会明确启用演示数据，不会连接你的 QQ 账号。不带该参数时，面板调用真实 API；接口故障不会让页面悄悄切换成演示结果。

在 `web/admin` 执行 `npm run build` 可构建生产前端，产物位于 `web/admin/dist/`。静态资源使用相对路径，可部署到 `/` 或 `/qq-admin/` 等子路径。

## 部署接入

### 1. 准备机器人和执行环境

完整接入需要：

- Python **3.12+**、Node.js **22+**，以及已经正常连接 QQ/OneBot 的 AstrBot。
- [QQ 桥接插件](plugin/astrbot_plugin_codex_qq_bridge/)，以及仓库内的 [HAPI 连接器分支](reference/astrbot_plugin_hapi_connector/)。
- 为 Codex 路由配置分别用于管理员和公共任务的 HAPI 执行环境。
- 原生 Claude Code、DSH 执行服务使用 Linux **systemd**，需支持 `DynamicUser` 与 `LoadCredential`。
- 用于管理面板的 HTTPS 反向代理；仅在需要桌面接入时配置 Windows/WSL。

在 AstrBot 中依据[插件配置结构](plugin/astrbot_plugin_codex_qq_bridge/_conf_schema.json)设置桥接。请替换现有部署遗留的管理员 QQ、目录、节点名称和接口地址。只有配置的管理员在**私聊窗口**中才能进入管理员执行通道，群聊始终使用公共权限。

额外的 QQ 平台工具由单独安装的 QQ Tools 插件提供，仓库不包含该插件源码，详见[第三方说明](THIRD_PARTY_NOTICES.md)。

### 2. 配置管理 API

使用独立 Python 环境，在仓库根目录安装依赖：

```sh
python -m pip install -r requirements-dev.txt
```

通过 `QQ_PANEL_CONFIG` 指定一个仅供服务读取的 JSON 配置文件，按实际 AstrBot 安装位置修改以下示例：

```json
{
  "stateDir": "/var/lib/astrbot/plugin_data/astrbot_plugin_codex_qq_bridge/admin-panel",
  "bridgeDb": "/var/lib/astrbot/plugin_data/astrbot_plugin_codex_qq_bridge/bridge.db",
  "bridgeConfig": "/var/lib/astrbot/config/astrbot_plugin_codex_qq_bridge_config.json",
  "origin": "https://console.example.com",
  "authUrl": "http://127.0.0.1:6185/api/auth/login",
  "nativeProviderId": "production-codex",
  "nativeHarnesses": [],
  "runtimeEnabled": true,
  "port": 6193
}
```

`bridgeDb` 必须指向机器人真实使用的任务账本。`stateDir` 保持为示例中的同级 `admin-panel` 目录，机器人会从这里读取执行配置。`origin` 填写前端实际访问的协议、域名和端口，不带页面路径。容器内的回环地址指向容器自身，请据此调整内部接口地址。

首次接入时，使用 [`initialize(config, codex_home=...)`](infra/admin_panel/bootstrap.py)，传入目标节点的 Codex 配置目录，导入已有服务商并创建管理员、公共任务两份配置，然后保存函数返回的配置。它会把本机凭据导入加密存储，不打印凭据；**这是 Python 初始化函数，不是直接执行模块就会生效的命令行安装器。**

以 Linux 为例，在仓库根目录启动 API：

```sh
export QQ_PANEL_CONFIG=/etc/qq-agent-admin/config.json
python -m infra.admin_panel.app
```

默认监听 `127.0.0.1:6193`。通过反向代理，在**同一个 HTTPS 源站**提供前端静态文件和 **`/admin/api/v1`**。面板复用 AstrBot 管理员身份认证，并签发独立会话、校验 CSRF。当前 Vite 配置没有开发 API 代理；独立预览使用演示模式，前后端联调需要配置同源代理。

要从面板切换 Codex 使用的服务商，还需部署专用的 [Responses 路由及版本化配置交接](docs/provider-switching.md)，仅安装管理面板不会自动启用该通道。QQ 登录管理和组件检测也需要配置对应内网入口，尚未接入的项目明确显示未知或未配置。

### 3. 启用其他执行器

按照[原生执行服务说明](infra/native_harness/README.md)安装 CLI，配置带认证的执行服务、任务授权 Unix Socket 和机器人连接。先完成隔离验收，再将执行器加入 `nativeHarnesses`，或启用某个模型的图片能力。

[`deploy_native_harness.py`](scripts/deploy_native_harness.py)记录了现有部署的备份、空闲检查、验收门槛和回滚流程。换服务器使用前需要调整路径，它不是新服务器的自动安装器。

## 测试与验收

在仓库根目录执行 Python 回归检查：

```sh
python -m pip install -r requirements-dev.txt
python scripts/check.py
```

在 `web/admin` 中检查前端：

```sh
npm ci
npm run typecheck
npm run build
```

浏览器回归脚本为 [`panel-regression.cjs`](web/admin/qa/panel-regression.cjs)。在测试环境安装 Playwright 并启动前端后，将 `PANEL_URL` 指向测试页面；如需使用其他目录安装的 Playwright，再设置 `PLAYWRIGHT_MODULE`，通过 Node 运行该脚本。

**2026-10-13 的迭代验收：** 统一插件隔离检查 140 项、管理 API 85 项、完整浏览器回归 126 项通过；补细超时场景后，相关 12 项浏览器检查再次通过，类型检查与生产构建通过。覆盖聊天归属、查询与续接、监控恢复、课表回执以及页面刷新。测试使用隔离数据库和模拟 QQ 发送端，不发送 QQ 测试消息，不重放历史任务。发布版本、备份、回滚与具体证据见[六小时迭代记录](docs/iterations/2026-10-13-six-hours.md)。

**2026-10-12 更新通过 45 项浏览器回归、47 个 Python 测试文件和生产构建**，覆盖桌面/手机滚动、日夜主题、弹窗操作、筛选与浏览器返回、离线状态展示、能力验证、历史版本恢复、二维码、后台暂停刷新、失败后保留数据和编辑草稿保护。浏览器测试使用本地演示数据及拦截的 API 响应，**不能代替真实 QQ 送达验收**。管理员、公共 MiMo 执行环境另有六项隔离测试通过，没有发送 QQ 消息；具体范围和发布检查见[本轮更新记录](deploy/panel-reliability/iteration-20261012.md)。

已有[验收记录](docs/native-harness-acceptance.md)覆盖 **33 个通过的 Python 测试文件**、**20 人 / 50 条消息交错模拟**，以及真实 Claude Code、DSH 经 QQ 处理流程执行的测试。集成测试使用的是**记录发送内容的模拟 QQ 发送端**，没有向真实用户发消息；因此，真实模型与工具调用已验证，不把它表述为真实 QQ 投递验证。

2026-09-22 增加固定日期课表排程及旧会话参数错误恢复，Python 回归测试共 **34 个文件通过**。
课表的配置、发送回执和停用方式见[课表通知说明](docs/timetables.md)。

## 可选 OpenCode 模型代理

支持在服务器内部部署 opencode-proxy，并通过 Responses 兼容层供 Codex 使用。包括模型发现、流式回复、命名空间工具与图片输入，保留旧服务商配置用于回滚。

安装步骤、当前验证范围及限制见 [OpenCode 代理部署说明](deploy/opencode-proxy/README.md)。2026-10-07 验证了 MiMo 的真实 Codex / MCP 调用和四图输入；Muse Spark 在当前服务器返回地区限制。免费额度和模型可用性取决于上游。新增验证后，Python 回归测试共 **35 个文件通过**，接口转换测试 **10 项通过**。

## 目录结构

```text
plugin/astrbot_plugin_codex_qq_bridge/     QQ 消息路由、收件箱、任务与授权工具
infra/admin_panel/                       管理 API、凭据加密存储与执行配置
infra/native_harness/                    隔离的 Claude Code / DSH 执行服务
web/admin/                               React + TypeScript + Vite 管理面板
deploy/qq-pc-worker/                      可选 Windows / WSL 桌面接入
reference/astrbot_plugin_hapi_connector/  HAPI 连接器分支
tests/                                  Python 回归测试
scripts/                                源码导出、部署与验收工具
docs/                                   架构决策与验收记录
```

## 常见问题

| 现象 | 检查方向 |
|---|---|
| 本地预览要求登录或提示 API 错误 | 只看前端时使用 `?mode=demo`；真实模式检查同源 API 代理 |
| 已安装执行器，但面板仍显示不可用 | 检查执行服务连接和启用状态；仅找到 CLI 文件不足以证明适配已接通 |
| 服务在运行，但 QQ 不回复 | 分别检查账号登录和 OneBot 状态回执；仅在需要登录时使用已配置的扫码恢复入口 |
| 拉取模型列表失败 | 检查 API 地址、协议、凭据及模型列表接口；服务商不提供该接口时可手填模型 ID |
| 已发现模型，却无法切换使用 | 查看文字、工具、图片的逐项验证结果及 Harness 协议限制；发现名称并不代表可执行 |
| 保存配置后，正在运行的任务没有改变 | 新配置从下一轮生效；可检查配置的实际运行状态 |
| 图片任务一直未完成 | 检查具体服务商、模型组合的图片能力，以及每张附件的读取回执 |
| 重启后任务变成受阻 | 先核对已记录结果和工具回执，再继续任务；中断的外部操作不会自动重放 |

## 凭据与许可证

聊天记录、数据库、API Key、SSH 私钥、`auth.json`、`vault.key` 和运行时连接文件不应提交到 Git。服务商凭据加密保存；加密密钥需要与数据库分开保护和备份。管理面板通过 HTTPS 提供服务，内部工具接口和执行服务保持私网访问。

仓库内 HAPI 连接器分支保留 **AGPL-3.0** 许可证。QQ Tools、Claude Code 和 DSH 是分别安装的依赖，适用各自的条款。本仓库尚未为自有代码指定新的许可证，分发前请阅读 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
