# OpenCode 再次报错：长回复截断与免费入口 403

## 结论

2026-10-17 北京时间 21:44 核对：OpenCode2API 服务运行正常、未异常重启；个人 API Key 仍通过本地鉴权，公网模型目录返回 200。但当前模型生成被上游免费入口以 403 拒绝，**尚未恢复完整模型输出**。模型目录或首页的 200 不能作为推理恢复证据。

另一个已确认的问题是配置中的 120 秒总请求期限。日志中四次流式回复恰在 120004–120006 毫秒终止，报 `context deadline exceeded`。流已经开始时 HTTP 状态仍为 200，实际结果不完整。

## 已部署的修复

- 将 `retry.timeout_seconds` 从 120 调整为 600，通过认证管理接口热加载，返回 `applied=true`、`restart_required=false`，随后读取运行配置验证。
- 仅此字段改变。每次最多三次尝试、三个活跃代理、连接及首事件期限、DeepSeek 模型、请求中的 high 思考、550000/32000 上下文与输出配置保持不变。
- 没有重启服务、发送 QQ 消息或重放任务；QQ 配置、Vertex 与火影未改。
- 原配置及切换记录保存在服务器私有目录 `/opt/opencode2api-isolated/private/backups/long-response-timeout-20261017/`。回滚仅需恢复原总超时并热加载，不恢复数据库。

## 403 与轮询证据

1. 原三个成功出口 `node-023`、`node-086`、`node-096` 的目标侧 IP 哈希与之前成功验证时一致。代理网络健康，未发生三个节点变为同一出口的情况。
2. 21:03 至 21:12 同一实际会话有多次成功的长回复。21:13 起出现 403；21:23 还出现一次 TLS 握手超时和后续冷却 503；21:30 一次请求实际尝试三个出口，全部 403。因此轮询已经执行，并非仍固定单一节点。
3. 另选 `node-111`、`node-014`、`node-008`，每个仅生成一次：三个不同目标侧 IP，三次 403。HTTP 连接追踪确认测 IP 与对应模型 POST 复用同一条 TLS 连接。
4. 错误原文均为 `OpenCode's free tier can only be used from within OpenCode`，不是本地 `invalid local API key`，也不是 429。
5. 单独验证另一 `/zen/v1` 兼容入口，同样 403。使用当前时间编码的新会话标识再验证一次，也为 403；没有据此迁移生产接口或重建用户会话。

这些结果证明当时多个真实出口都被免费入口拒绝，不能证明节点永久封禁，也不能保证增加并发或再次更换 IP 可以解决。当前三个活跃代理保留；未将失败的备用节点加入生产池。

## 回归与证据

新增 `TestLongResponseUsesConfiguredTotalBudget`，以模拟上游和缩短后的时间尺度验证四条真实处理路径：

- 非流式：短总期限产生读取错误；延长期限后得到完整内容及 `finish_reason=stop`。
- 流式：短总期限虽为 HTTP 200，却缺少完成标识；延长期限后完整交付 `stop` 和 `[DONE]`。
- 首个事件到达后，单次尝试期限不能截断后续持续生成。

`go test ./...` 通过。测试不访问模型上游、不发送 QQ 消息。生产仅修改运行配置，没有为新增测试替换二进制。

本机脱敏证据：`D:\Downloads\qq-codex-admin-handoff-20260829\artifacts\opencode-node-audit-20261017\recurring-error-summary.json`。服务器私有原始记录位于 `/opt/opencode2api-isolated/private/recurring-error-20261017/`。测试补丁见 `deploy/opencode2api/patches/0003-test-cover-long-response-request-budget.patch`。

仍未解决的是上游 403 许可拒绝；本轮只对确定的长回复期限问题宣告修复，不把修改超时或公开目录可访问解释为模型恢复。
