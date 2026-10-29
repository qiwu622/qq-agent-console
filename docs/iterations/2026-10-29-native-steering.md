# 2026-10-29：完成运行中插入通道

## 目标与结果

承接 `c535e3c` 的工具边界提醒，本批接通 Claude Code 和 DSH 的持续输入，并保留 Codex 原有活动轮次 steer。管理员私聊、普通私聊和群聊共用原有收件箱与当前目标归属；补充引导当前执行，不另外创建一个只负责接话的模型会话。

模型、API、思考强度及 QQ 配置保持原样。没有 QQ 测试发送、历史操作重放或生产模型额度消耗。

## 实现

- 原生 broker 新增按运行编号绑定的输入接口：提交、查询回执、取消未发出的输入。写入前验证当前窗口令牌、有效期和任务归属；本地编号去重，相同编号不同正文拒绝。
- `run_inputs` 新表记录编号、正文哈希和投递状态，不保存正文或凭据。写进子进程前先记录 `dispatched`；不能用管道写成功冒充接收。
- Claude Code 使用 `stream-json` 持续输入和 `--replay-user-messages` 回执；DSH 使用 `agent.steer()`，由实际 `user/message` 事件确认下一步接收。两者都在原来的隔离进程和会话中继续。
- 插入泵通过 `NativeInputTransport` 接入新通道，保留逐条消息确认。旧版 broker 未声明能力时，仍使用已有工具边界提醒，不误投 HAPI 地址。
- 轮次结束时，未发送的输入可撤回并转交下一轮；已接收的不再重复提交；结果不确定的输入保留待核对。broker 重启不会重放管道写入。
- 桥接端新增逐消息 `steer_submitted/steer_cancelled` 持久凭据。进程在发送后、回执落盘前重启时，相关未确认消息变为明确受阻，防止被后台调度器当成普通未读消息重发。
- 额外复现并修复了内部纠正轮次替换时插入泵提前退出的问题：先核对旧轮次投递结果，再继续监听新轮次；只移交确认未读的补充。

## 验证

- 本地 43 个不同的相关用例通过：15 个原生 broker/权限/恢复测试、27 个插入/衔接/取消测试，以及 1 个先复现失败再修复通过的轮次替换回归。补丁后另重跑 3 个直接相关的已有插入测试。没有跑全量测试。
- 服务器隔离验证 18 个相关用例通过；测试使用临时数据库和模拟 QQ 发送端。
- 服务器真实 Claude Code 2.1.161、已安装 DSH 均通过一次完整验收：实际 systemd 沙箱、动态用户、真实 CLI 和 MCP；模型接口与等待工具为本地夹具，不调用付费或免费上游模型。
- 两个执行器各在首个模型请求尚未返回时插入 A，在长工具运行中插入 B，并重复发送 B。下一步模型请求同时含 A/B，B 只出现一次，两个编号都有 `invoked` 回执，完整结果正常结束。结束后插入被明确拒绝为 `cancelled`。
- 每个执行器只有两次夹具模型请求，未另起目标。另有一次先行 Claude CLI 协议探针，同样只访问本地夹具。
- 验收脚本：`scripts/verify_native_steering.py`。这证明协议和执行循环接通，不是对自然语言模型服从率或回复速度的压测。

## 发布与回滚

- 持有维护租约并核对八个运行源码基线，等待 HAPI 与原生执行器空闲，备份配置、源码、桥接数据库和原生任务数据库。
- 更新桥接四个文件及原生运行器四个文件，仅重启 `qq-agent-native` 并热更新 QQ 桥接。轮次替换补丁再单独热更新 `main.py`。
- 证据目录：`/root/qq-native-steer-20261029/`，包含两份真实执行器验收 JSON、定向测试日志、`deployment.json`、`backup/` 和 `turn-replacement/` 收尾备份。
- 回滚恢复源码并重启原生 broker、热更新桥接；保留新增表和任务数据，不回写旧数据库、不重放未知操作。
- 对应源码提交：包含本文的 `feat(qq): complete native live steering with durable receipts`。

## 行为边界

插入可以在思考或工具执行期间送入，但模型在下一步可读取输入时调整计划；已运行的同步工具不会被强杀或伪装成已撤销。工具边界通知仍作为补充提醒。运行已经结束的竞态消息继续同一目标，只有用户明确换题才建立新目标。

参考：[Claude CLI 持续输入和回执](https://code.claude.com/docs/en/cli-reference)、[Claude Streaming Input](https://code.claude.com/docs/en/agent-sdk/streaming-vs-single-mode)、[DSH Agent 输入语义](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/core/agent/README.md)。实现同时核对了服务器实际安装的 CLI 帮助和 DSH 类型声明，未升级执行器版本。
