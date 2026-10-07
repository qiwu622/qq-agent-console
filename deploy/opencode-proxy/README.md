# OpenCode 模型代理部署

此目录保存 QQ 服务器的安装、兼容、验证和回滚脚本。脚本中的路径及 Docker 网段适用于现有部署，迁移到另一台机器前需要调整。

上游为 [zkygwxf-bot/opencode-proxy](https://github.com/zkygwxf-bot/opencode-proxy)，MIT 许可证。固定使用 [v46 phone bundle](https://github.com/zkygwxf-bot/opencode-proxy/releases/tag/v46)，SHA-256：

```
adae66637631af61be3cccf1c27867dbea07b5ae4e7f73c6834ff5e57e57aae3
```

上游程序及 session.json 在安装时从发行包取得，不提交运行身份、服务密钥或聊天记录。

## 接口与运行方式

- 认证入口：`http://172.21.0.1:8788/v1`，只监听 Docker 宿主网段。
- 上游 Node 服务：`127.0.0.1:8789`；Responses 转换层：`127.0.0.1:8790`。
- `opencode-proxy.service` 与 `opencode-responses.service` 自动启动、异常退出重启；以独立低权限账号运行。
- 本机入口使用随机 Bearer 密钥，保存在 `/etc/opencode-proxy/client.json`，QQ 面板使用加密凭据库。上游免费模型无需用户 API Key。
- `/v1/chat/completions` 使用原项目；`/v1/responses` 转换为 Chat Completions，兼容 Codex 的函数、命名空间、自定义工具、图片和流式文本。
- 原项目 v46 的 `/v1/messages` 对 MiMo/LongCat 不具备反向翻译，本次不将其声明为已验证的 Claude Code 入口。

2026-10-07 实测：MiMo、LongCat 普通对话可用；Muse Spark 返回地区限制 403。QQ 默认选 `mimo-v2.6-flash-free`。模型目录包含上游声明的模型，不代表全部模型在当前地区或当前配额下可调用。不进行 IP 轮换，也不保证免费模型永久可用。

Codex 的联网搜索声明映射到原项目的 `-search` 功能；QQ 专用配置使用 `web_search = "live"`。不支持的搜索地域/域名限制会明确报错。代理不执行模型发出的本地命令，命令和 QQ 工具仍由原有 Harness 与权限系统执行。

## 验证与切换

1. 在本机运行 `node --test deploy/opencode-proxy/responses.test.mjs`。
2. 把本目录的支持文件和已核验的发行包传到服务器，执行 `python3 install.py /path/to/bundle.zip`。安装不会切换 QQ。
3. 在服务器执行 `python3 verify_live.py`，检查真实图片输入及函数调用/结果回传；用隔离的 Codex 配置验证真实命令执行。
4. 确认当前无活动任务，再执行 `python3 activate_qq.py --activate`。脚本备份配置及 SQLite 数据库，创建 QQ 专用 CODEX_HOME，再切换管理员/公共模型选择。
5. 在 AstrBot 容器中执行 `verify_qq_runtime.py`。使用当前部署的运行时代码、真实 HAPI 节点和限定窗口 MCP 读取工具；仅插入临时测试记录，不发送 QQ 消息。测试完成清除记录并撤销短期令牌。

转换层只有同时收到有效结束原因与流结束标记，才输出完成事件。断流、错误、空结果、截断工具参数都不会冒充完成；达到 token 上限返回 incomplete。工具调用直到整轮流验证通过才交给执行器，避免断流后误执行。接口为无状态接口，必须携带完整历史；不支持 previous_response_id 或服务端会话存储。

额外回归 `tests/test_hapi_spawn_timeout.py` 覆盖冷启动会话的延迟确认。会话创建等候上限为 90 秒；普通 HAPI 请求仍为 15 秒。连接超时不自动重发创建操作。

## 回滚

安装/切换时打印备份目录。执行：

```
python3 activate_qq.py --rollback /root/data/backups/qq-opencode-YYYYMMDD-HHMMSS
```

回滚恢复原模型选择及 Runner 配置，保留新的任务与原始消息；不还原整个数据库、不自动重放旧请求。恢复原连接后，可执行 `systemctl disable --now opencode-responses opencode-proxy` 停用代理。机器原有 Codex 配置始终保留，QQ 专用配置位于原 CODEX_HOME 的 `qq-opencode` 子目录。

小内存服务器应串行执行真实验收，避免同时启动完整的 AstrBot 插件栈。服务存活、模型目录成功与模型真正完成任务是不同检查项。
