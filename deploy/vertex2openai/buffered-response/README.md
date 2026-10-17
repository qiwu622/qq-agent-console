# Vertex：首个完整结果交付

2026-10-17 用户要求将真流式改为非流式，并明确“先出完整结果的先交付”。保留现有 8 路，每路非流式生成；首个正文非空且候选正常 STOP 的结果胜出，其他请求关闭。半截输出、MAX_TOKENS、空答复和错误不会提前胜出；若没有完整结果则如实返回失败。

客户端 `stream=false` 收到完整 JSON。客户端 `stream=true` 为兼容酒馆仍收到 SSE，但正文只在完整结果已到达后发送，等待期间只有空心跳，不交付半截正文。这不保证上游永远不发生限流，也不会绕过客户端指定的输出长度。

## 最小修改

生产并发包装器原本 `prefer_true_streaming=True`，覆盖控制台 `fake_streaming` 设置。本目录补丁将它改为 False，让现有控制台设置生效；通过认证设置 API 仅将 `fake_streaming` 改为 true。

- 部署前镜像：`vertex2openai:racelen-20261016`，ID `sha256:b025ec13feffebab578709c582fb9dc0a1292b9653194a81c5233cf2c9837940`。
- 部署后镜像：`vertex2openai:buffered-20261017`，ID `sha256:8ce0f62543c8e992c3961102b114408d49a5ec737914d11e4343df71295fb62e`。
- `/app/express_race.py` 修改前 SHA-256：`3d2c1bb5b56bce916d0687229110e24700e4b7808486faf93fc4541082680c16`。
- 修改后 SHA-256：`80b41b817ae0db96d00e32b42cbaf16d772fd4e513f6cbce2c8c946445dd90bd`。

请针对上述生产基线应用 `respect-buffered-setting.patch`；不要用较早的 20 路源码覆盖现有动态路数版本。构建仅替换这一份 Python 文件，保留其他已部署修复。

## 验收

`test_vertex_buffered_mode.py` 在实际依赖镜像、无网络、临时状态目录内运行。修改前失败、修改后以下四项通过：

1. 首个候选长度截断时不泄漏正文；等完整候选完成后才发送内容。
2. 全部 429 时没有正文、没有假成功结束，也不启动第二轮并发。
3. 完整结果出现即取消慢节点，不等待全部节点结束。
4. 非流式客户端得到正常 STOP 的完整 JSON。

测试只使用模拟上游。生产发布前检查没有活动并发组；仅重建 Vertex 容器。密钥、节点池及其他设置哈希保持一致，QQ、火影和酒馆未修改。

北京时间 2026-10-17 10:56 只做一次真实 HTTPS Argon 调用：客户端请求 SSE，实际竞速记录 mode=nonstream、8 次尝试、1 次成功，胜出 lane=2。完整答案包含 `391` 和 `VERTEX_ARGON_COMPLETE`，finish_reason=stop 且有 [DONE]；首正文 8.06 秒、总计 8.17 秒。验收后活动组和活动请求均为零。

## 部署记录与回滚

服务器源码、测试和验收保存在 `/opt/vertex2openai/releases/buffered-20261017/`。私有备份位于 `/opt/vertex2openai/private/backups/buffered-20261017/`，包含部署前 compose 和运行状态，不进入 Git。

回滚时恢复备份中的 compose，重建 Vertex 容器，再通过认证设置 API 将 `fake_streaming` 恢复为 false。不要整体覆盖当前 `web_state.json`，以免丢失用户之后的修改。节点池和其他服务无需重启。
