# OpenCode2API 多出口切换和冷却状态修复

## 根因

2026-10-16 北京时间约 20:50，单个备用出口也开始返回 429。该出口进入冷却后，新请求无可选出口，网关将 `no healthy anonymous proxies available` 转为 502。表现为先限流，再连续“网关错误”。同一时段服务没有重启，服务器负载和可用内存正常。

原程序已具备单次请求依次尝试其他出口的逻辑，但生产配置只有一个出口。另外，匿名节点将上游 Retry-After 截断到最多 120 秒，可能在上游长时间限流期间反复探测。

## 修复

- 新增两个已有认证私网出口，分别在一次性、仅本机监听的实例里验证 DeepSeek/high 完整输出，再热加载为三个代理路由。没有修改 Vertex 节点分组、公开端口、现有密钥或 QQ 模型配置。
- 请求遇到 429 时，沿用网关逻辑尝试其他未冷却的健康出口；不并发重放请求，不重放历史 QQ 任务。
- 所有可达出口处于限流冷却时，返回 429 和剩余 Retry-After；临时服务错误冷却返回 503。保留真实连接错误的处理，避免把配额状态伪装成 502。
- 遵守上游完整 Retry-After，冷却结束后允许下一次请求重新尝试。

三个配置路由不代表三个永久独享公网 IP，也不保证共享免费额度无限可用。全部出口受限时应等待，不能假报调用成功。

## 回归和部署

源码基线 `2eda859e455a9a3c451d8dd78c25e998549aa484`，修复提交 `349e6898bd061f5f8bbd339ac716c987f8a08e17`。可复现源码补丁位于 `deploy/opencode2api/patches/`，不包含私有配置或节点凭据。

- `go test ./...` 通过；针对新增场景重复 20 次通过。
- 真实处理链模拟：Chat/Responses/Messages 三种接口首次返回 429，随后的冷却请求仍为 429 并携带约 600 秒等待时间，没有额外上游请求。
- 模拟首个出口 429、第二出口成功：同一次请求访问两个不同代理各一次，最终 200 且包含完整答案。
- 模拟 503 冷却、冷却到期恢复尝试均通过，测试不联网、不发送 QQ 消息。
- Linux 构建标识 `cooldown-349e689`，SHA-256 `5be62b98c904cfa6a2d91834b5195b7678a5469517b760e213538047f2eb5645`。
- 确认活动请求和流均为零后，仅重启 `opencode2api-isolated`。配置内容保持一致，上下文仍为 550000、输出上限 32000；QQ 管理员/公共仍为 DeepSeek/high。
- 初次部署检查将 `/v1/models` 动态 `created` 时间误当成模型变化，自动回滚；确认该字段每次读取都会变化后，改为比较全部静态字段，重新部署通过。未放宽模型能力和配置一致性检查。

最终真实输出验收：公网 HTTPS Chat 接口返回 `391`、`finish_reason=stop`，2.25 秒；管理员/公共内部 Responses 中继均返回 `391` 和 `response.completed`，分别 2.71/4.20 秒。未发送任何 QQ 测试消息，不能据此宣称实际 QQ 消息送达验收。只读 QQ 检查 connected/online/good 均为 true，延迟 4 ms。

## 备份与回滚

- 配置扩容前备份：`/opt/opencode2api-isolated/private/recurring-502-20261016/config-before-egress.json`。
- 二进制和三路配置备份：`/opt/opencode2api-isolated/private/backups/cooldown-349e689-validated/`。
- 部署源码、模型接口验收：`/opt/opencode2api-isolated/releases/cooldown-349e689-validated/`。
- 阿里云中继验收：`/root/server-stability-backups/qq-incident-20261016/relay-cooldown-acceptance.json`。
- 回滚二进制可保留三路配置；若恢复单路配置，需认识到原单路仍可能限流。私有备份含密钥，不上传 GitHub。不恢复数据库、不重放请求。

本批未修改或重启 QQ/HAPI、Vertex 和火影。
