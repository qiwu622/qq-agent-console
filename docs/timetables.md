# 固定课表通知

课表由桥接插件按北京时间运行，不需要模型计算延迟秒数或创建下一次唤醒。
在桥接数据目录（`bridge.db` 所在目录）创建 `timetables.json`。配置只保存在部署环境，
不要提交个人课表、QQ 号码或聊天记录到源码仓库。

```json
[
  {
    "id": "autumn-timetable",
    "umo": "your-platform:GroupMessage:123456",
    "enabled": true,
    "start_date": "2026-09-07",
    "end_date": "2026-12-27",
    "time": "07:00",
    "overrides": {"2026-09-20": 1, "2026-10-01": null},
    "courses": [
      {"weekday": 1, "weeks": [1, 2, 3], "period": "1–2", "name": "课程名称", "location": "教学楼101"}
    ]
  }
]
```

- `start_date` 是第一教学周的周一；周次根据当天日期计算。
- `weekday` 与调课值采用周一为 0、周日为 6。上例第一项表示该星期日使用星期二课程。
- 平时周一到周五发送；`overrides` 可指定周末调课或使用 `null` 停发某天。
  学校校历须由管理员确认，不自动把国家节假日推断为学校调课。
- 时间必须写成 `HH:MM`，时区固定 UTC+8。配置每 30 秒重新读取。
- `review_from_week` 可标记形势与政策周次尚未核实；从指定周起消息明确提示该课缺项。
  补齐原始课表后添加对应课程和周次，并移除该字段。
- 关闭某项使用 `enabled: false`。配置文件不存在时不发送。

首次启用若当天已经过发送时间，只补发当天，不批量重放历史日期。
停用旧的模型链式课表唤醒后再启用本模块，避免两套任务重复发消息。

每次发送前先写入 `bridge.db` 中的 `timetable_deliveries`，以任务编号和日期为唯一键。
获得 OneBot `message_id` 后才记录 `sent`。平台未连接时先检查连接，恢复后可继续。
发送超时、缺少回执或执行中重启会记录 `uncertain`，通过当前目标的历史消息核对
本机器人发送的完整文本。未找到回执也不会盲目重发；管理员应核对 QQ 后处理。
每天的消息带有短课表编号，方便核对。发送失败不会阻断第二天的排程。

```sql
SELECT schedule_id, day, status, receipt, error, updated_at
FROM timetable_deliveries ORDER BY day DESC;
```

当前课表配置由部署管理员维护，尚无管理面板编辑界面。通知记录独立于对话任务状态；
不要把普通模型的“已完成”视为课表发送凭据。回滚时停用课表配置、恢复插件代码即可；
保留新增表与发送记录，不能用旧数据库快照覆盖运行期间新增的聊天任务。

验证：`tests/test_timetable.py` 覆盖日期、周次、调课、离线恢复、重复触发、重启和回执丢失；
`tests/test_transient_failure.py` 覆盖上游拒绝旧会话时最多一次恢复，以及已执行任务不重放。
