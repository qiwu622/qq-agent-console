# 模型验证与安全切换

## 状态含义

模型发现仅说明 `/models` 返回了名称。`POST /admin/api/v1/model-validations` 发起独立接口验证：文字随机码、真实工具调用与随机工具结果续接、四张原生 PNG 图片的颜色和顺序。模型只会获得合成验证数据，不会获得 QQ 历史或可执行的 QQ 工具。图像失败单独显示；文本和工具必须都通过才能选择新组合。

验证携带 `providerId / modelId / harnessId / reasoningEffort / enableReasoning / requestId`，返回 202 和验证 ID；`GET /model-validations/{id}` 读取结果。每项的 `durationMs` 是整个请求耗时，不是纯生成 token 速度。`level=provider_endpoint` 和 `executorStatus=not_verified` 表示并未启动实际 Harness。真正执行后的 profile 回执才表示新配置已用于任务。

一次只执行一项验证。相同 requestId 不重复发起；相同 requestId 搭配不同配置返回 409。服务重启将未完成验证标为 interrupted，不重放请求。服务商地址、协议、凭据、模型、Harness 或推理配置变化都会使旧验证不再匹配。

提交响应丢失时，面板通过 `GET /model-validations/by-request/{requestId}` 找回原验证；查询不启动新模型调用。同一页面、同一草稿再次验证时优先核对原编号，轮询断网或等待上限不会生成新编号。已明确失败或中断的验证可重新发起；换模型/Harness 草稿使用新编号。未知验证不能触发配置保存，也不能显示为模型能力已失败。

## 服务商保存与断网核对

服务商的 POST/PUT 保存支持 `requestId`。同一编号与完全相同的请求返回首次保存结果，不会重复新建或覆盖后来修改；同编号换参数返回 409。保存凭据与配置在同一 SQLite 事务提交，重启后仍可通过 `GET /admin/api/v1/provider-saves/{requestId}` 核对。凭据不包含 API Key，请求指纹使用带密钥的摘要。

面板遇到断网、服务端错误或响应解析失败时先查询凭据。查不到不等于失败：保留当前草稿并显示“保存结果尚未确认”，可以只核对结果，或显式用原编号重试同一保存。密钥仅保留在当前页面内存中；页面关闭不自动重发请求。旧客户端未带 `requestId` 的保存仍兼容，但没有此项去重保证。

## 模型配置保存与断网核对

普通配置保存、服务商绑定、Harness 切换和历史恢复统一携带 `requestId`。配置、历史、路由快照和保存凭据在同一 SQLite 事务提交；重复提交原编号与原参数只返回第一次保存结果，不再增加版本或创建路由。同编号换配置、目标或操作返回 409；版本冲突不会留下孤立路由。旧客户端不带编号的请求仍兼容。

`GET /admin/api/v1/profile-saves/{requestId}` 需要登录，只读取原保存结果和当前配置版本，不发布配置、不调用模型。后续已存在新版本时，面板明确显示“原请求已保存，但当前配置后来有变化”，不将旧保存结果当作当前配置。保存后发布失败仍显示“已保存，尚未发布”，可单独重试发布。

保存响应断线、解析失败或等待超过 30 秒时，面板先查原凭据。查无记录也不能证明原请求失败；“核对配置保存”只读查询，“重试原保存”先查询，确实查无记录时才使用原编号和原参数再次提交，不重新验证模型或保存服务商。重试被拒绝也不会丢掉此前尚未确认的请求。只有初次明确的参数/权限拒绝且查询无保存凭据时，才返回表单修改。

待核对记录按面板实例保存在当前标签页的 `sessionStorage`，仅含选择项、版本和原请求编号，不含 API Key。刷新或页面切换后恢复核对入口，不自动提交；浏览器禁用存储时仅当前页面保留。“结束本地核对”只清除本地记录，不取消、撤销或重放已经发出的请求。

## Codex 模型路由

HAPI 当前只支持设置 model，不支持逐会话设置 Provider。独立 `infra.admin_panel.provider_relay` 将随机的 `qqroute_<32hex>` 当作运行时 model ID。这个 ID 对应不可变的真实 Provider、Model、API 地址和加密凭据快照。QQ 任务只拿路由编号，不拿上游密钥；每个 scope 有独立的网关凭据，公共执行器不能使用管理员路由。

网关只支持 `/v1/responses`，不会把 Anthropic 或未经验证的 Chat-only 入口假称兼容。现有 opencode-proxy 的 Responses 适配器继续负责其 Chat/Responses 转换。网关不跟随重定向、不重试请求、不执行工具，只有真实上游终止事件才能到达执行器。流中断保持中断，不能生成假的 completed。

保存配置仅创建新路由，不改旧路由；进行中的任务保留启动时的路由。修改服务商凭据不会改写已存在路由，必须完成新验证并保存模型配置才能应用。旧凭据可能保留在加密的历史快照中，以便进行中任务继续和明确回退。

## 服务端安装

由管理员在维护窗口部署；先确认没有正在执行的 QQ 任务。电脑电源控制不涉及本变更。

1. 备份面板数据库、配置、QQ 专用 CODEX_HOME 的 config.toml 和启动配置。
2. 同步后端、桥接 runtime_profiles.py 及支持 runtimeModelId 的 bridge_runtime.py。
3. 创建 `/etc/qq-provider-relay/config.json`，仅 root 可读，内容结构如下（令牌需要分别随机生成，不用示例文本）：

   ```json
   {
     "stateDir": "/root/data/plugin_data/astrbot_plugin_codex_qq_bridge/admin-panel",
     "bridgeDb": "/root/data/plugin_data/astrbot_plugin_codex_qq_bridge/bridge.db",
     "host": "172.21.0.1",
     "port": 6196,
     "scopeTokens": { "admin": "独立随机值，至少24字符", "public": "另一个独立随机值，至少24字符" }
   }
   ```

4. `infra/qq-provider-relay.service` 使用当前 `/opt/qq-agent-admin/current` 和独立 deps 目录。只绑定现有 Docker 内网网关地址，不监听公网。启动服务后分别用两条 scope 凭据请求 `/health`，应准确返回 admin/public；无凭据必须 401。迁移前可为旧默认配置分别调用 `PanelState.create_route(scope, provider, modelId, fingerprint)` 创建快照，在网关配置加入 `legacyRoutes: {admin: routeId, public: routeId}`。这个兼容入口只接受对应快照的原模型名，避免 CODEX_HOME 与面板切换时间差导致旧任务拒绝；其他 literal model 仍拒绝，旧路由绝不跟随新配置改写。
5. 将两份 **QQ 专用** CODEX_HOME Provider URL 改为 `http://172.21.0.1:6196/v1`，各自配置对应 scope 的网关令牌；保留原配置备份，不修改其他任务的全局 Codex 配置。
6. 面板配置增加 `providerRelayEnabled: true` 和 `providerRelayMachines: {"admin": ["server-admin"], "public": ["qq-public"]}`；机器名称必须对应已配置本 scope 网关的 Runner。网关通过 `QQ_PROVIDER_RELAY_CONFIG` 读取独立配置；面板不需要读取网关认证令牌。先给当前组合创建快照并保存 runtimeModelId，再发布 runtime-profiles.json。桥接在选择和复用会话时同时核对模型、机器 host 和 machineId，确认机器仍在线后才提交任务。机器白名单无效或没有可用节点时明确拒绝，不回退到电脑上的旧 Provider；不要把 `pc_machine_name` 改成服务器名称，它还用于识别电脑工具入口。
7. 先以隔离、只读 HAPI 任务验证同一 scope 的两个 Provider 配置分别调用对应接口，复验旧会话仍保持旧路由；再用新的管理员和公共 QQ 任务检查真实结果及 provider/model/route 回执。仅接口探测通过不足以宣布上线成功。

首次接入网关是一次维护窗口操作；之后切换 Provider 不需要重启 Runner 或修改 CODEX_HOME。

`providerRelayMachines` 属于部署策略，模型选择请求不能改写。旧会话的机器不符合策略且已明确空闲时，只解除绑定并创建新会话；旧会话忙、等待审批或状态未知时保留并阻止新提交。执行回执与任务账本记录 `machineHost / machineId`，旧回执缺少机器证据时，面板显示待后续任务应用。隔离验收必须保留真实机器选择配置，不能强制指定某个节点后宣称已覆盖生产路径。

## 配置回退

配置写入数据库、发布到运行时、执行器确认是三个独立阶段。面板比较实际 `runtime-profiles.json` 的版本、模型、服务商、Harness、推理和部署策略；文件缺失、损坏或内容不一致时显示“已保存，尚未发布”，旧执行回执不能掩盖未发布状态。普通保存、服务商绑定、Harness 切换及历史恢复共用此结果。发布文件的 I/O 失败保留已提交版本，返回明确的 `publicationStatus`，不再把它混同为未保存。

`POST /profiles/{id}/publish` 需要认证、CSRF 和当前 `expectedVersion`，只重新发布现有配置，不增加版本、不创建路由、不调用模型、不重放任务。版本变更拒绝旧请求；响应丢失先读取当前发布状态。运行时未启用的范围明确显示未接入，不报告已发布。管理 API 启动时仅运行时文件发布失败不会阻断登录和诊断。配置保存本身的 HTTP 响应丢失通过上面的保存凭据单独核对；发布入口不自动重放保存。

`GET /profiles/{id}/history` 返回最近三十个历史配置；`POST /profiles/{id}/restore` 使用 `expectedVersion / historyVersion` 新建一个版本，并恢复历史 route 快照。该操作不会取消已有任务或重放任何消息。早于网关部署且没有快照的 Codex 历史配置不能假装还原旧凭据，需要重新验证后保存。

撤回整个网关部署时，在空闲窗口恢复备份的 QQ 专用 Provider/config、关闭 providerRelayEnabled 并恢复原模型配置。保留任务与配置历史，不恢复整个旧数据库，不批量重放未完成任务。

现有服务器的增量部署脚本位于 `deploy/panel-reliability/`，包含源文件哈希预检、SQLite 在线备份、临时派发维护租约、插件热重载和回滚。回滚会解除空闲 QQ 会话绑定，使下一次请求按恢复后的入口建立新会话；原始任务与消息记录保留。首次安装维护租约功能时仍需短暂空闲窗口，后续升级可先暂停派发并等待已有任务结束。
