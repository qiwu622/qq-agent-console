# OpenCode 请求轮询与节点检查

## 用户要求与结论

2026-10-17 用户要求按不同节点轮询，并检查失效节点。本批实现匿名请求按实际尝试轮换出口，保持同一会话的逻辑身份不变；失败后下一个请求从上一次实际选中的出口之后继续。

**最新状态（北京时间 21:44）：三个已成功出口随后均出现免费入口 403，三个另测的备用出口也被拒绝，当前尚未恢复完整模型输出。另已修复长回复在 120 秒被总期限截断的问题，将总超时热加载为 600 秒。详见 [再次报错记录](2026-10-17-opencode-recurring-errors.md)。**

北京时间 20:00 根据用户“轮询可以成功的 IP”的要求，生产活跃池收窄为 `node-023`、`node-086`、`node-096`，其余 95 个已保存出口只作备用；当时一次公网验收完整成功，详情见下方记录。

轮询已部署，但未宣称恢复稳定模型生成：隔离验收早期三次调用中两次完整返回 `391/stop`，后续最终候选两次及上线后一次模型验收仍返回 403，原始错误是 `OpenCode's free tier can only be used from within OpenCode`。不同出口确实被使用，当前证据不能将所有拒绝归因为 IP 封禁。

## 节点检查

使用临时、无宿主公开端口的 Mihomo 容器读取现有节点快照；不修改 Vertex 当前配置。检查外网出口和 OpenCode 首页，没有对 114 个节点批量生成模型答案。

- 共 114 个节点。首轮 107 个通过，7 个未通过。
- 对 7 个节点复查后，4 个恢复；最终 111 个能访问外网和 OpenCode 首页。
- 两轮均未通过：`node-025`、`node-044`、`node-069`。本轮将它们排除在新 OpenCode 池之外，保留原始节点资料。
- 根据出口 IP 哈希去重，选出 98 个不同出口观测值对应的节点。网页访问成功不等于模型推理许可通过，出口 IP 也可能由节点提供商继续动态改变。
- 本机脱敏报告：`D:\Downloads\qq-codex-admin-handoff-20260829\artifacts\opencode-node-audit-20261017\node-report-public.csv` 和同目录 JSON。报告包含节点别名、协议、检查状态、耗时及出口别名，不含凭据和原始 IP。
- 服务器私有原始记录：`/opt/opencode2api-isolated/private/node-audit-20261017/`。临时检查容器均已移除。

## 修改与测试

源码提交：`b0fabbcee82533bda2feb1ded0972325ac0b67b7`、`e80a4d32658438003bc21de39ffc159caa22f4e8`，最小源码补丁位于 `deploy/opencode2api/patches/`。

1. 匿名调用不再按会话哈希固定起始代理。原先同一会话六次均访问一个出口的失败用例，改后依次访问 0/1/2/0/1/2。
2. 每次实际选路都推进游标，避免某次失败切换至出口 B 后，下一请求再次从 B 开始。选路短锁不涵盖网络 I/O；30 个并发选择在三路中各分配 10 次。
3. 同次请求不重复访问同一出口，跳过冷却和网络不健康节点，并遵守 `retry.max_attempts`。生产上限设为 3，避免一次请求遍历 98 个出口。
4. `go test ./...` 通过，相关轮询/失败/并发测试重复 20 次通过。隔离真实执行器确认连续请求从不同出口开始。

## 部署

- 独立认证代理容器：`opencode-egress`，固定私网 `172.28.74.2`，无宿主发布端口，限制内存/CPU/权限。使用已有 Mihomo 镜像，不修改 Vertex 的节点选择和代理配置。
- 运维配置：`/opt/opencode2api-isolated/egress-pool/`。含凭据的节点配置和路由文件仅保存在 `/opt/opencode2api-isolated/private/egress-pool/`。
- 仅修改 OpenCode2API 的 `proxies` 和 `retry.max_attempts`。原 Key、DeepSeek 模型、high 请求参数及 550000 上下文保留。
- 无活动请求时备份并部署，只重启 `opencode2api-isolated`。没有发送 QQ 测试消息，没有重放历史任务，没有改动火影。
- Linux 标识：`roundrobin-e80a4d3`，二进制 SHA-256：`a9f84734c5f74692558a95ec6212fe8d139374d58ef6649879ac276c8a5332eb`。
- 发布和完整源码：`/opt/opencode2api-isolated/releases/roundrobin-e80a4d3/`。上线后的公网模型验收返回 403/1.58 秒，未标记完成。

## 实际 IP 验证与成功出口筛选

随后通过 OpenCode 自己的 `/cdn-cgi/trace` 读取出口 IP，并利用 Go HTTP 连接追踪确认每次模型 POST 与对应测 IP 请求复用同一条连接。最终有效诊断使用六个不同目标侧公网 IP，每个只生成一次：

- `node-023`、`node-086`、`node-096` 完整返回 `391`、`finish_reason=stop`，分别 1.90、1.49、2.73 秒。
- `node-099`、`node-005`、`node-055` 返回免费入口的 403 限制。
- 六次均确认同一条目标连接，避免把仅代理名称不同误认为公网出口不同。此结果证明不同出口存在不同的调用结果，不证明拒绝节点被永久封禁。
- 本机完整报告为 `artifacts/opencode-node-audit-20261017/target-ip-model-validation.json`；服务器原始证据保存在 `/opt/opencode2api-isolated/private/target-ip-validation-v2-20261017/`。临时诊断程序已移除，没有发送 QQ 消息。
- 最初诊断夹具缺少动态模型协议缓存，产生本地 400，未调用上游；补齐固定 Chat 协议声明后才产生上述六次有效模型调用，初始夹具结果不计入成功率。

按用户指示，仅将生产配置 `proxies` 改为三个已成功验证的出口，通过认证管理 API 热加载并读取运行配置核对为三路；逻辑轮询和每次最多三次尝试保持不变，其余配置逐项一致。无服务重启。

切换后只做一次公网 HTTPS 验收：HTTP 200、完整内容 `391`、`finish_reason=stop`，耗时 **3.23 秒**。未测试实际 QQ 送达，不将此结果解释为长期成功率保证。

筛选前 98 路配置备份：`/opt/opencode2api-isolated/private/backups/successful-exits-20261017/config-before.json`；同目录保存切换与公网验收结果。当前选择记录在 `/opt/opencode2api-isolated/private/egress-pool/active-successful-exits.json`。这些私有配置含凭据，不提交 Git。

## 回滚

备份 `/opt/opencode2api-isolated/private/backups/roundrobin-e80a4d3-20261017/` 包含二进制和部署前配置。恢复旧二进制和配置，再重启 OpenCode2API；随后可停用本批新增的 `opencode-egress` 容器。不要恢复任务数据库，也不要重放不确定操作。

若仅撤销三路筛选，应恢复 `successful-exits-20261017/config-before.json` 并热加载，无需回滚二进制或恢复数据库；恢复后未验证或曾返回 403 的备用出口也会重新参与轮询。

后续若继续定位模型拒绝，需要保留逐节点的上游许可结果，并区分网络失败、403 免费入口限制和 429 容量限制；不能凭首页 HTTP 200 宣称模型可用。
