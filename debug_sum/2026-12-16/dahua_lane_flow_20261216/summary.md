# 大华交通流量统计接入 API 推送数据

- 日期：2026-12-16
- 输入：`dahua-radar/raw-events-2026-12-16.jsonl`，`eventName="交通流量统计"`（`alarmType=0x119`），共 79 条（10:40:01–12:00:01）。
- 结构：`trafficFlow = { eventTime, lane1[], lane2[], lane3[], lane4[] }`，每个车道列表元素包含 14 个字段：
  `vehicles`、`averageSpeed`、`averageLength`、`timeOccupyRatio`、`spaceOccupyRatio`、`spaceHeadway`、`timeHeadway`、`density`、`backOfQueue`、`backOfQueueEx`、`jamStateName`、`leftVehicles`、`rightVehicles`、`straightVehicles`。
- `eventTime` 原样保留设备字符串，如 `2026/12/16 10:40:01`。

## 改动

1. `dahua_radar.py`
   - 新增 `LANE_FLOW_FIELDS` 和 `traffic_flow(payload)`：从 `event.flowStates` 按 `lane` 1–4 分组，忽略越界/非法 lane，保留字段顺序并按类型补默认值。
   - `store_event` 对 `eventName="交通流量统计"` 的记录写入顶层 `trafficFlow`（若消息已带 `trafficFlow` 则保留原值）；原 `event`/`flowStates`/`raw` 不删除、不改名。
2. `tests/test_ingest_push.py`
   - 新增按车道分组、14 字段、10:40:01 样例值、重复 lane/非法 lane 处理测试；原超速事件断言不含 `trafficFlow`。
3. `scripts/export_dahua_lane_flow.py`
   - 从任意 `raw-events-*.jsonl` 导出带 `deviceId`、`channel`、`trafficFlow` 的 JSON；支持 `--event-time` 过滤。
4. 文档
   - 新增 `大华事件透传接口文档-接收方-V4.md`：版本/改动说明、信封字段 `trafficFlow`、4.5.1 节结构/字段说明/10:40:01 完整示例、版本历史；`eventTime` 说明补充斜杠格式。
   - `docker/README.md` 链接更新为 V4，并说明 `trafficFlow` 归档字段。

## 导出数据

- 全部：`traffic-flow-2026-12-16.json`（79 条，首条 `2026/12/16 10:40:01`，末条 `2026/12/16 12:00:01`，无空车道列表）
- 单条样例：`traffic-flow-2026-12-16_10-40-01.json`
  - lane1 vehicles=0，timeOccupyRatio=1.9
  - lane2 vehicles=1，averageSpeed=41.706
  - lane3 vehicles=2，averageSpeed=38.896202，averageLength=19.0，timeOccupyRatio=3.8333335，spaceHeadway=93.38329，timeHeadway=8.643，jamStateName=通畅
  - lane4 vehicles=10，averageSpeed=26.06544

## 验证

```bash
PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -p 'test_ingest_push.py' -v
# 17 tests OK

PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -p 'test_dahua_archive.py' -q
# 7 tests OK

PYTHONPATH=. .venv/bin/python scripts/export_dahua_lane_flow.py dahua-radar/raw-events-2026-12-16.jsonl --event-time '2026/12/16 10:40:01' -o ...
# wrote 1 events
```

## 未完成 / 风险

- 未重建/部署 ingest 容器；新字段只在仓库代码和导出文件中，生产仍运行旧镜像，历史 `raw-events-2026-12-16.jsonl` 未被改写。上线需按既有流程重建 ingest 镜像。
- 若“API 推送数据”实际指客户车辆计数 webhook（`traffic_push.py`），本次未接入：该推送当前在生产未启用且数据模型为逐摄像头计数；需另行确认。
- 字段/列表结构由本次按需求定义（`trafficFlow.lane1`～`lane4`）；若客户已有固定字段名，需要同步调整。
