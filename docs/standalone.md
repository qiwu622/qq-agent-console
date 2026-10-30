# 独立运行 QQ Agent（预览版）

这一入口不安装、不启动 AstrBot。QQ 消息通过 OneBot v11 正向 WebSocket 进入同一个对话核心，仍使用自己配置的模型 API 和 Harness。AstrBot 插件入口保留，两个入口不同时接管同一个 QQ 账号。

当前链路：`NapCat/兼容 OneBot → 独立宿主 → 共用对话核心 → 隔离 Harness → 模型 API`。
管理面板直接读取同一任务账本；默认管理员密码经 scrypt 存储，API Key 进入已有的加密凭据库。

## 已接入与边界

| 能力 | 独立入口 |
|---|---|
| 群聊 @、私聊、引用、多人归属 | 使用同一消息处理与权限逻辑 |
| 执行中插入、先回复补充、取消自己目标 | 共用原有轮次确认和送达回执 |
| 对话记忆、附件持久保存 | 共用原始记录；单文件最大 100 MiB |
| 管理面板 | 本地管理员登录、模型配置、会话和任务；保留日夜主题 |
| Claude Code / DSH | 独立配置生成器提供原生 broker 配置；需要安装 CLI 和 Linux systemd 沙箱 |
| Codex / HAPI | 核心仍支持；需按原有 HAPI/Responses 中继文档另配执行节点和工作区服务，初始化向导暂不自动安装 |
| AstrBot QQ Tools / 第三方插件工具 | 仅 AstrBot 入口可发现；独立入口不会虚构这些工具可用 |
| 收藏表情、课表 | 使用同一逻辑；收藏依赖 NapCat 扩展 API；课表需另配文件 |
| 桌面控制、QQ 扫码管理 | 可选；未配置时不启用、不宣称在线 |

独立运行不意味着无需 QQ 客户端、模型 API 或执行器。原生工作进程只有受任务授权约束的 QQ MCP 工具，没有任意主机 shell。识图必须按具体模型/执行器验证后启用。

## 1. 准备代码与依赖

推荐 Linux + systemd。Windows 可以启动宿主、面板及运行模拟测试，当前原生 Harness 沙箱依赖 Linux。

把代码放在普通执行账号可读取的目录，例如 `/opt/qq-agent`。在仓库根目录：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm --prefix web/admin ci
npm --prefix web/admin run build
```

安装 NapCat 或其他兼容 OneBot v11 的 QQ 登录组件，启用**正向 WebSocket 通用接口**（API 与事件在同一连接），并使用数组消息格式。设置至少 16 字符的访问令牌。宿主默认只接受本机明文 `ws://`，远程连接使用 `wss://` 或安全隧道。

不需要为独立宿主安装 AstrBot。OneBot 标准接口约定见[官方 WebSocket 文档](https://github.com/botuniverse/onebot-11/blob/master/communication/ws.md)；文件上传、收藏等扩展以实际 QQ 客户端支持为准。

## 2. 创建全新实例

建议创建专用 `qqagent` 系统账号，并让其拥有 `/var/lib/qq-agent`。以这个账号在源码目录运行（替换 QQ 号、接口和模型名称）：

```sh
.venv/bin/python -m infra.standalone init \
  --directory /var/lib/qq-agent \
  --admin-qq YOUR_ADMIN_QQ \
  --bot-qq YOUR_BOT_QQ \
  --onebot-url ws://127.0.0.1:3001 \
  --api-base https://your-provider.example/v1 \
  --model YOUR_MODEL_ID \
  --harness deepseek-harness \
  --origin http://127.0.0.1:6193
```

OneBot 令牌、面板密码和模型 API Key 通过终端隐藏输入，不放入命令行参数或日志。密码至少 12 字符。初始化拒绝覆盖非空目录；重复执行不会清空任务或覆盖配置。

生成 `standalone.json`（QQ 连接）、`bridge.json`（对话设置）、`panel.json`（面板/本地认证）、`native.json`（隔离执行器），以及 `data/` 下的账本与加密凭据。不要提交或分享整个实例目录。只在接 HTTPS 反向代理时把 `panel.json` 的 `origin` 改为准确的公开源站，同时将 `secureCookies` 设为 `true`。

## 3. 安装执行器和任务工具入口

按[原生 Harness 说明](../infra/native_harness/README.md)安装所选 CLI、Node 和所需依赖；核对生成的 `native.json` 中程序路径。**模型名称和接口可配置，不保证任意 OpenAI 兼容接口都支持所选 Harness 的工具与推理字段。**

创建 `qqcodex` 系统用户与组，用于 Unix Socket 代理；不要复用个人桌面配置。

示例 systemd 文件位于 [deploy/standalone](../deploy/standalone/)，假设源码在 `/opt/qq-agent`、实例在 `/var/lib/qq-agent`：

```sh
sudo cp infra/qq-context-unix.socket /etc/systemd/system/
sudo cp deploy/standalone/qq-context-unix.service /etc/systemd/system/
sudo cp deploy/standalone/qq-agent.service /etc/systemd/system/
sudo cp deploy/standalone/qq-agent-native.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now qq-context-unix.socket qq-agent-native qq-agent
```

先确认没有其他实例占用 6190/6193/6194 或 `/run/qq-context/context.sock`。现有生产服务器不能直接套用这组默认端口。主服务以 `qqagent` 运行，broker 需要创建 systemd 沙箱的权限；模型工作进程使用动态 UID。接口只监听回环地址。不要将 6190/6194 或 OneBot 控制接口公开到互联网。

也可先前台检查和启动宿主：

```sh
.venv/bin/python -m infra.standalone check --config /var/lib/qq-agent/standalone.json
.venv/bin/python -m infra.standalone run --config /var/lib/qq-agent/standalone.json
```

`check` 仅检查配置和导入，不声称 QQ 登录、模型或 Harness 已通过实测。面板入口为 `http://127.0.0.1:6193/qq-admin/`。前端未构建会明确返回 503 提示；生产 HTTPS 反向代理同时转发 `/qq-admin/` 和 `/admin/api/v1/` 到 6193。

## 4. 附件、恢复与维护

- 图片与文件 URL 转入现有附件归档逻辑。只接受 HTTP(S) 下载链接，QQ 事件携带的本地文件路径不会直接读取。
- 带 `file_id` 的文件尝试通过私聊/群文件下载 API 获取链接；群文件上传通知归一化为消息。未取得下载地址会保留“附件未读取”记录，不能当作已处理。
- 输出普通文件需要 QQ 进程能访问 `outbox_host_dir` 指定的共享目录；默认同机同路径。图片可通过 Base64 传给 OneBot。Native CLI 产物上传仍有原有传输边界，不把执行器路径直接当文件发送。
- OneBot 自动重连；请求一旦发出而回执丢失，不盲目重发。收到的事件先落盘，运行中断的目标沿用受阻恢复，不自动重做工具。
- 同一个数据目录有进程锁；第二个宿主会拒绝启动。不要同时让 AstrBot 和独立宿主处理同一账号，否则可能重复答复。
- 账号身份从 `get_login_info` 核对；不匹配时不消费消息。元事件、正在输入及打开聊天窗口的通知不触发模型。
- 修改密码前停止主服务，运行 `python -m infra.standalone password --config ...`，再启动。原会话同时撤销。

更新代码前停止独立服务并备份配置、凭据密钥和 SQLite 一致快照。更新不重新运行 `init`；回滚程序时保留新产生的账本记录，不恢复旧数据库。AstrBot 生产实例的迁移属于单独的停机切换操作，此版本没有自动搬迁或覆盖其数据。

## 验证范围

运行 `python tests/test_standalone.py` 验证真实宿主、SQLite、HTTP、WebSocket 和共用核心，QQ 接收端及原生 worker 是本机模拟服务；测试不发真实 QQ 消息、不调用真实付费模型。覆盖同轮插入、提前回复、去重、群私聊隔离、四图保存读取、本地认证/CSRF、连接中断、重启不重放、重复实例拒绝。

这证明独立接入链路；不能代替指定 QQ 客户端和真实模型的上线验收。现有 AstrBot 实例继续运行，公开发布前还需完成许可证选择、完整历史脱敏、CI 和干净 Linux 部署验收。
