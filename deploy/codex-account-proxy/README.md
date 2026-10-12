# 服务器独立 Codex 账号代理

> 当前 QQ 默认入口已回退为 MiMo/low，经 opencode-proxy 调用。官方账号代理保留为独立、可选组件，不是 QQ 当前默认路线；不应直接运行下文的切换流程。参见[故障与回滚记录](reply-repair-20261010.md)。

服务器直接使用管理员电脑中的一个代理节点连接官方 Codex。电脑只提供初次导入的节点资料和登录缓存；运行期间不经过电脑，不依赖 Windows、WSL、SSH 反向隧道或桌面桥接。

```
codex-official（独立 ChatGPT 登录）
  → 127.0.0.1:17891（有密码的 HTTP CONNECT）
  → 服务器 mihomo → TLS 代理节点 → 官方 Codex
```

## 使用

服务器管理员运行 `codex-official`；非交互任务使用 `codex-official exec ...`。登录状态用 `codex-official login status` 查看。

`codex-official` 使用独立目录 `/root/.codex-official`。全局 `codex` 安装不替换；QQ 的两个 HAPI runner 可以通过独立 drop-in 使用同一新版 CLI，仍保留各自 `qq-opencode` 目录、工作区及权限。代理环境变量只设置给官方入口及其子进程，不写入系统全局环境。

| 位置 | 用途 |
| --- | --- |
| `/opt/codex-egress/mihomo` | 固定版本代理内核 |
| `/etc/codex-egress/config.json` | 节点、认证、白名单，root 0600 |
| `/etc/codex-egress/client.json` | 本机代理密码，root 0600 |
| `/root/.codex-official/auth.json` | 官方登录缓存，root 0600 |
| `/opt/codex-official-cli` | 独立 CLI，通过 runner 环境显式选择 |
| `codex-egress.service` | 开机启动、异常重启的低权限服务 |

## QQ 群聊与私聊接入

```
QQ → 管理员 / 公共 HAPI runner（各自权限）
   → 按执行范围认证的 provider relay :6196
   → 回环官方账号适配服务 127.0.0.1:6197
   → 独立代理 :17891 → 官方 Codex
```

`official_adapter.py` 固定使用 `gpt-6-astra`、`high` 和 Fast 请求参数 `priority`。这是 CLI 0.162.1 的 `service_tier="fast"` 实际序列化值。上游仍决定实际服务等级；审计中的 `tier` 是请求值，`returnedTier` 是回执值。回执为 `default` 时不能宣称实际加速，也不保证固定 1.5 倍。[官方速度说明](https://learn.chatgpt.com/docs/agent-configuration/speed)

适配服务只提供认证后的健康检查、模型列表和 Responses 接口；不开放任意转发地址，不重试推理请求，不跟随跳转。每条工具调用和 namespace 保留原样；只有合法的完成事件和正常流结束才会交付完成结果。官方接口省略 Content-Type 时仍严格解析事件，HTML、截断和错误不能被当成完成。

流读取空闲上限默认 240 秒，可用 `upstreamReadTimeout` 调整到 15–270 秒；连接 30 秒、总请求 1800 秒分别约束不同阶段。已开始的流遇上游连接故障或读取超时，会交付安全的 `response.failed`，不会冒充完成。审计仅保留固定错误类别、事件数、字节数及最后事件耗时，不记录提示词、工具参数或推理内容。

Codex 客户端也有独立的流重试。维护租约持有者排空任务后，可运行 `disable_qq_stream_retries.py apply --lease-owner OWNER`，仅将两个 QQ 配置的活动 provider 的 `stream_max_retries` 设为 `0`，避免结果不明时客户端重新请求。脚本保留其它配置并生成独立私有备份，不重启进程。已有空闲会话需归档并确认进程退出，下次恢复时才读取新配置；保留会话绑定与历史，不归档执行中的会话。

OAuth 和代理密码始终保留在 root 私有目录。QQ 执行器只持有自身范围的 relay 凭据；面板保险库保存独立适配服务令牌。`oauth_refresh.py` 在到期前通过官方 app-server 续期，失败冷却且不重放用户任务。适配服务仅运行一个实例，由 systemd 重启恢复。

已有代理及登录后，依次操作：

1. `python3 install_adapter.py STAGE` 安装适配服务源码和 unit；备份到 `/root/qq-official-backups`，不修改 QQ 默认模型。
2. `python3 upgrade_qq_runners.py --check`；然后 `--apply`，使用部署租约等待闲置后更新独立 CLI 路径。新 QQ 消息持久保存，旧任务不被强杀。
3. `python3 select_official_profiles.py stage`，使用现有面板验证文字、工具续接、四张原生图片，生成暂存配置；尚不切换默认项。
4. 在 AstrBot 内用 `deploy/panel-reliability/verify_runtime.py --profiles STAGED --scopes admin public --cases direct tools identity` 测试真实 HAPI、权限和 MCP，保留结果。`identity` 使用实际管理员/群聊完整提示词方法和隔离历史，核对回答与本轮已确认的模型配置一致，不应为查询当前模型额外调用工具。此测试不发送 QQ 消息，不能替代真实送达验收。
5. 将四项通过结果与 `acceptance-binding.json` 的暂存哈希、验证 ID、路由 fingerprint 绑定，写入 `runtime-acceptance.json`；运行 `publish_qq_official.py`，它在部署租约下排空任务、备份并打开两份 CLI 配置的原生 Fast，调用 `select_official_profiles.py publish` 切换两份默认配置。发布失败核对已提交状态，避免响应丢失造成单边切换。
6. 真实 QQ 新消息到来后，分别核对任务、实际配置回执和发送回执。隔离执行成功不等于 QQ 消息已送达。

配置和验证记录在 `/root/qq-official-cutover`；不入库。面板中的原有服务商保留，历史未完成消息不批量重放。回退用 `rollback_qq_official.py` 在排空后恢复原选择及两份原生 Fast 配置，不覆盖任务数据库；后续发生其他配置变更时拒绝盲目覆盖。CLI 本身保留新版，不自动降级或重启 runner。

若随后关闭过流重试，回滚应按配置修改的逆序执行：先在维护租约下用 `disable_qq_stream_retries.py rollback BACKUP --lease-owner OWNER` 恢复该层，再使用旧切换回滚。任一文件与备份记录不符时会拒绝覆盖，不应手动绕过检查。

## 安全边界

- 只监听 IPv4 回环地址；不开放公网端口、管理面板、SOCKS、TUN 或 DNS 监听。
- 回环连接也必须认证，`skip-auth-prefixes` 为空。其他普通服务器账号无法读取配置或登录缓存；root 与同 UID 的进程仍属于可信边界。
- 仅精确放行 `chatgpt.com`、`auth.openai.com`、`api.openai.com`、`ab.chatgpt.com` 的 TCP 443，其余 `MATCH,REJECT`，没有直连回退。
- 节点采用 VLESS/WebSocket/TLS，校验证书，官方 HTTPS 也校验证书；不解密官方 HTTPS。
- systemd 使用 `DynamicUser` 与 `LoadCredential`。源配置保存在 root 的 0700 目录，服务通过私有凭据目录读取。
- 不导入整份订阅、订阅 URL、本机控制口令、路由规则、脚本或任意插件。仅迁移选定节点所需的字段。
- 不把登录缓存、节点 UUID、代理密码、实际配置、完整模型日志或发行二进制提交到仓库。

节点可能有流量、并发或有效期限制；电脑关机不影响服务，但订阅/节点失效时仍需更新服务器节点。当前采用固定节点快照，不会自动同步电脑的节点切换或订阅更新。这里没有验证或宣称全系统 DNS 零泄漏。

## 安装与维护

1. 从 [mihomo 官方发行页](https://github.com/MetaCubeX/mihomo/releases) 下载固定 Linux 架构版本，并核对官方 asset 的 SHA-256。
2. 独立安装所需 Codex CLI，例如 `npm install --prefix /opt/codex-official-cli --ignore-scripts --no-audit --no-fund @openai/codex@0.162.1`。不要全局覆盖 QQ 当前使用的版本。本机 npm CLI 与桌面内置 CLI 可能不同，迁移时应核实真正运行客户端的版本。
3. `build_config.py` 接受 stdin JSON：`nodes` 为明确选中的节点数组，`token` 为至少 32 字符的随机 URL-safe 密码，可选 `port` 默认 17891。stdout 含凭据，必须直接传入 SSH 或受保护的文件，不能打印到终端/日志。
4. 配置生成器只支持服务器 IPv4 出口；IPv6 字面节点会明确拒绝。域名节点应另行核验在服务器上的解析结果。随机 TLS 指纹会移除，使用原生 TLS，证书校验保持开启。
5. `install_server.py` 是首次安装工具，拒绝覆盖已有目录。先将已验证的内核压缩包放到 `/root/data/tmp/mihomo-codex-egress-upload.gz`，通过 SSH stdin 提供 JSON：`config`、`token`、`compressed_sha256`、`unit`、`wrapper`、`rollback`。后三项是本目录对应源码文本。此入口只供可信管理员使用。
6. 根据 [Codex 官方认证文档](https://learn.chatgpt.com/docs/auth)，可以在可信本机登录后，经 SSH 将 `auth.json` 复制到服务器独立 Codex 目录；目录 0700、文件 0600。也可以使用 `codex-official login --device-auth` 重新登录。凭据不进入命令参数、QQ 或仓库。
7. 运行 `python3 verify_server.py`；它验证认证、目标限制、TLS、服务状态及普通用户文件权限，失败返回非零。随后必须完成一次真实 `codex-official exec`，只检查 `login status` 不代表模型可用。

若官方增加必要域名，核实来源后最小增补，不改成全域代理。变更节点先验证新配置、再重启服务；不要通过关闭证书校验修复连接。

## 测试与回滚

配置构建器回归测试：

```sh
python -m unittest discover -s deploy/codex-account-proxy/tests -v
```

QQ 已接入时，先恢复原 QQ 模型选择、确认旧链路可用，再停用 `qq-official-adapter.service`。随后可运行 `sudo /opt/codex-egress/rollback.sh` 停用代理自启和服务、禁用独立 CLI 包装入口。它保留受保护的账号缓存及配置，不自动恢复 QQ 配置；不能把单独停代理当作完整的 QQ 回滚。

恢复时执行 `chmod 755 /usr/local/bin/codex-official`、`systemctl enable --now codex-egress.service`，再重新验证。服务自启已经配置，但真实服务器重启应另选维护窗口验证。
