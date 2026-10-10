# 服务器独立 Codex 账号代理

服务器直接使用管理员电脑中的一个代理节点连接官方 Codex。电脑只提供初次导入的节点资料和登录缓存；运行期间不经过电脑，不依赖 Windows、WSL、SSH 反向隧道或桌面桥接。

```
codex-official（独立 ChatGPT 登录）
  → 127.0.0.1:17891（有密码的 HTTP CONNECT）
  → 服务器 mihomo → TLS 代理节点 → 官方 Codex
```

## 使用

服务器管理员运行 `codex-official`；非交互任务使用 `codex-official exec ...`。登录状态用 `codex-official login status` 查看。

原有 `codex`、QQ 管理员/公共执行器及其 `qq-opencode` 配置不修改。此入口默认使用独立目录 `/root/.codex-official`，模型和推理强度从该目录的 `config.toml` 读取。代理环境变量只设置给该入口及其子进程，不写入系统全局环境。

| 位置 | 用途 |
| --- | --- |
| `/opt/codex-egress/mihomo` | 固定版本代理内核 |
| `/etc/codex-egress/config.json` | 节点、认证、白名单，root 0600 |
| `/etc/codex-egress/client.json` | 本机代理密码，root 0600 |
| `/root/.codex-official/auth.json` | 官方登录缓存，root 0600 |
| `/opt/codex-official-cli` | 独立 CLI，不覆盖机器人依赖 |
| `codex-egress.service` | 开机启动、异常重启的低权限服务 |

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

一键停用：`sudo /opt/codex-egress/rollback.sh`。它停用代理自启和服务，禁用独立 CLI 包装入口，保留受保护的账号缓存及配置供管理员恢复或明确删除，不修改 QQ 服务和原 Codex。

恢复时执行 `chmod 755 /usr/local/bin/codex-official`、`systemctl enable --now codex-egress.service`，再重新验证。服务自启已经配置，但真实服务器重启应另选维护窗口验证。
