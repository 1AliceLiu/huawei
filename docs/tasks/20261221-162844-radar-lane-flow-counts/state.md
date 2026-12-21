# 任务状态：radar lane-flow 小时统计并入 counts（2026-12-21）

## 1. 当前目标与授权边界
- 从 lane-flow 数据提取每车道 `averageSpeed`、`averageLength`、`spaceOccupyRatio`、`jamStateName`，生成小时统计。
- 来源 cam 命名为 `radar1`（lane-flow `deviceId=2653`），加入 `/api/traffic/counts`，支持按 `camera_name` 查询和 `start`/`end` 时间段查询。
- 每 15 分钟刷新小时统计并随现有 counts webhook 推送；仅改仓库代码与文档，未部署生产、未改运行配置/数据。

## 2. 已完成工作
- `dahua_radar.py`：新增 lane-flow 小时聚合、`2653 -> radar1` 命名、camera 合并/字段附加函数；lane-flow 解析/查询/小时统计按源数据实际出现的 `laneN` 动态生成，不再固定 `lane1`～`lane4`（`lane` 参数接受任意正整数）。
- `traffic_api.py`：`/api/traffic/counts` 新增 `camera_name` 筛选并附加 `laneFlow`；未带范围时取当前香港小时截至最近 15 分钟整点，带范围时按小时分桶。
- `traffic_push.py` / `realtime_web.py`：webhook 快照附加 `laneFlow`，缓存按 15 分钟窗口刷新。
- `scripts/receive_traffic_counts.py`：同 `revision` 下允许 `laneFlow` 随 15 分钟指标覆盖。
- `/api/traffic/events` 默认改为超速/交通事故事件并返回 `overspeed`、`accident` 累计数量，支持 `start`/`end` 时间段累计；传 `after`/`limit`/`camera_id` 时保留原逐车过线分页兼容模式。
- 取消车辆缓行上报：`RADAR_EVENT_TYPE_ALIASES` 移除 `trafficSmallDisplacement`/`slow` 等别名，`/api/traffic/events` 与 `/api/traffic/radar-events` 不再返回车辆缓行，`event_type=slow` 返回 400；radar 事件解析增加按文件 mtime/size 缓存。
- 文档更新：`README.md`、`docker/README.md`、`docs/traffic_api.md`、`docs/traffic_api_customer.md`。

## 3. 已验证结论
- 新增 `tests/test_lane_flow_stats.py` 6 项测试通过（聚合公式、radar1 命名、动态 lane1/lane5、15 分钟窗口、时间段分桶、API 按 camera_name 查询、webhook 15 分钟刷新）。
- `test_traffic_*.py` 60 项、`test_ingest_push.py` 24 项测试通过；新增 lane-flow 动态车道（lane5）、`/api/traffic/events` 超速/交通事故累计与时间段、radar-events 去掉车辆缓行用例。
- 真实样本 `dahua-radar/2026-12-16/raw-events-2026-12-16-15.jsonl` 聚合成功，按源数据输出 lane1~4。
- 本地只读扫描全部已归档 raw-events：超速 108、交通事故 184；首次 all-time 扫描 11.34s，缓存后 0.011s。
- 证据日志：`logs/2026-12-21/20261221-162844-radar-lane-flow-counts-test-001.log`～`...-test-010.log`。

## 4. 已排除方向/未验证项
- 全量测试 182 项中仅 `test_shadow_override_preserves_other_camera_refresh` 因当前环境缺 `gi` 模块失败，与本改动无关；其余通过。
- 未在容器内重新构建/部署，故 production API 仍未包含本次改动。

## 5. 关键文件与运行状态
- 修改文件：`dahua_radar.py`、`traffic_api.py`、`traffic_push.py`、`realtime_web.py`、`scripts/receive_traffic_counts.py`、`README.md`、`docker/README.md`、`docs/traffic_api.md`、`docs/traffic_api_customer.md`。
- 新增测试：`tests/test_lane_flow_stats.py`。
- 生产容器未变更；最近核验时间 2026-12-21 16:29 HKT。

## 6. 下一步/待决事项
- 如需上线：按生产变更流程重新 build/up worker，并配置 `COUNTS_WEBHOOK_URL` 后验证推送。
- 如需要 `averageLength * spaceOccupyRatio` 乘积字段或不同小时聚合口径，需用户确认后调整。
