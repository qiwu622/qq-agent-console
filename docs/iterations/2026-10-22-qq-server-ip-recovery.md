# 2026-10-22 QQ 执行链路恢复

## 原因与现场

美国服务器公网地址由 `3.21.71.95` 改为用户确认的 `18.117.50.14`。阿里云上的 QQ SSH 隧道仍指向旧地址，反复超时重启：qq-work-aws 约 3675 次、qq-models-aws 约 4886 次、qq-opencode2api-aws 约 3676 次。进程短暂显示 running 不代表隧道已连通。

两台服务器均能通过正确地址登录，CPU/内存未见耗尽；阿里云磁盘占用 85%，美国服务器 30%。QQ 传输通道本身在线，故障集中在跨服务器执行连接。WorkBuddy 另有一条 400/11128 日志，不能据此把本次全部故障归因于上游风控。

## 修复

- 备份到阿里云 `/root/qq-ip-recovery-20261022/`。
- 更新 qq-work-aws、qq-models-aws、qq-opencode2api-aws 及未启用的 qq-models-shadow 单元目标地址。
- 保留严格 SSH 主机验证，使用旧地址作为 HostKeyAlias 核对原有主机密钥；没有关闭身份校验或盲信新服务器。
- 重启三个原本启用的 QQ 隧道；shadow 继续 inactive。未修改 Vertex 独立隧道、火影、模型配置或任务数据库。

## 验证

- 管理员/公共 HAPI 认证和会话查询恢复，3006、3007、6191、18791 端口可达。
- QQ transport: connected/online/good 均为 true；运维网关 primary/napcat 均连接。
- 通过实际 AstrBot bridge runtime 创建两个临时会话和临时账本，分别使用 server-admin 和 qq-public 执行器，调用现有 WorkBuddy intl / deepseek-v4.1-flash / high 配置。
- 两项均得到带随机标记的答案和匹配终止事件，模型配置版本仍为 8；测试会话清理成功。
- 复查三个隧道 PID 稳定，重启计数未再增长。验收证据保存于备份目录 acceptance.json。
- 无 QQ 测试消息、历史操作重放或真实用户任务数据覆盖。

## 后续边界

这次确认恢复的是 QQ 通信与执行链路，不代表解决了 WorkBuddy 所有渠道校验/账号风控问题。美国服务器其他服务可能仍有旧地址配置，未在 QQ 修复中扩展修改。后续更换公网地址应同步更新隧道目标；可单独规划固定公网地址以避免再次漂移。

回滚：恢复备份的四个 systemd 单元、daemon-reload，并重启原三个活动服务；这只适用于旧地址重新有效的情况，不应在新地址正常时盲目回滚。
