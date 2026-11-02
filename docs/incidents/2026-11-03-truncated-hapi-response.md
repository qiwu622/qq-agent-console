# 2026-11-03 HAPI 响应截断与双向通道故障扩散

## 证据

- 北京时间 11 月 2 日 23:40:11，管理员任务 `ac43a0e251c5` 报 `ClientPayloadError`，内含 `TransferEncodingError: 400 / Not enough data to satisfy transfer length header`。这里的 400 是客户端 HTTP 流解析异常，不是一次已经确认的模型 HTTP 400 拒绝。
- 同时刻 `qq-work-aws.service` 出现 `Broken pipe`。此前修复覆盖了连接异常和读取超时，但 `ClientPayloadError` 不属于 `ClientConnectionError`，因此收到部分响应后断线仍会立即终止任务。
- 原服务将四个本地转发和两个反向转发放在同一个 SSH 进程中，启用 `ExitOnForwardFailure=yes`。日志反复出现反向 6190 端口绑定失败，导致整个连接退出，连带中断 HAPI 查询。上一轮配置的保活仍在，保活无法保证网络不再断开。
- 原请求有 16 次工具执行记录。失败后的内部续接没有再次提交模型任务，但不同错误使用同一个 `blocked:任务:原消息行` 回复编号，触发“相同 reply_id 不能更换内容”，覆盖了账本中更有用的原因。
- 断联后的原轮次仍停在一个未批准的 `CodexBash` 请求，超过十分钟没有新进展。此次只中断已精确核对的悬挂轮次，未批准、重放或删除历史操作。原用户工作不能据此标为完成。

## 修复

- 在原有两个只读轮询中捕获 `ClientPayloadError`，沿用最多 90 秒的恢复窗口和原会话，完整读回状态及消息后继续。不会重发任务、重试工具审批或放宽鉴权错误处理。
- 系统受阻通知的回复编号增加通知内容的 SHA-256 摘要。同一通知仍持久去重；同一原始请求的不同失败原因可以分别记录。未放宽发件箱对不确定发送结果和编号内容一致性的检查。
- 将 SSH 拆为独立进程：`qq-work-aws.service` 保留 HAPI/原本本地转发；新 `qq-work-return-aws.service` 承担工具及模型回传。反向端口冲突不再使查询通道退出。两条连接仍使用原认证、主机密钥验证、专用身份、转发白名单和 systemd 隔离。
- 新增纯配置生成器 `deploy/qq-reliability/split_work_link.py`，从有效服务配置生成最小覆盖，检查预期端口与身份，不内嵌凭据。

## 验收和上线

- 使用真实 aiohttp 及本地 TCP 服务复现 chunked HTTP 200 响应被截断，验证出现真实 `ClientPayloadError` 后读到原最终结果，任务只提交一次。此用例没有模型或 QQ 调用。
- 使用模拟 QQ 发件端复现同一原始消息二次受阻导致的回复编号冲突。修复后两个不同错误均正常落账，原任务保留最新受阻原因。
- 本地和服务器隔离环境各通过 42 项相关测试：40 项运行/回复回归、1 项通道配置检查、1 项真实 HTTP 截断检查。新服务通过 systemd 配置验证。
- 取得维护租约并确认空闲后，备份代码、配置和数据库快照；仅向生产旧版插件移植相关方法，热加载插件。数据库快照只用于取证，不回写。
- 在反向服务尚未启动时，管理员及公共 HAPI 已认证并成功查询。这验证了控制通道独立性。
- 从美国服务器确认两个反向监听由新 SSH 会话持有，6190 健康请求返回 200，6196 返回预期认证拦截 401。后者只证明通道及认证入口可达，未冒充真实模型生成成功。
- 上线后从实际 AstrBot 容器分别做管理员/公共三轮只读验收，六次均成功；两条 SSH 服务 PID 稳定、重启计数均为 0，QQ connected/online/good 正常，维护租约已释放。
- 模型及桥接配置未变，Nginx 配置摘要/PID 未变，未改火影。没有 QQ 测试消息、真实模型调用或历史任务重放。短时连通验收不能证明跨境网络长期稳定。

## 证据和回滚

- 阿里云证据目录：`/root/qq-payload-recovery-20261103/`，包含测试、配置摘要、`deployment.json`、`orphan-cleanup.json`、`return-verification.json`、`post-deploy-verification.json` 及 `backup/`。
- 回滚应先取得维护租约并确认空闲，恢复备份的 `main.py` 和 `bridge_runtime.py`；停用新增的 `qq-work-return-aws.service`，只移除本次新增的该 unit 和 `qq-work-aws.service.d/60-forward-only.conf`，daemon-reload 后重启原合并通道并热加载插件。原 SSH 保活设置不在本次回滚范围。
- 不覆盖任务数据库，不重放已中断的工作，不把连接恢复等同于原任务完成。长时间网络不可达仍会明确受阻。
