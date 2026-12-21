# 任务状态：lane-flow 字段含义核对（2026-12-21）

## 当前目标
- 确认 `GET /api/traffic/lane-flow?hour=2026-12-16-15&lane=2` 中 `averageLength`、`spaceOccupyRatio` 含义。

## 已完成工作
- 只读核对 `dahua_radar.py` 透传字段定义、`大华事件透传接口文档-接收方-V4.md`、`docs/traffic_api_customer.md` 以及 `dahua-radar/2026-12-16/raw-events-2026-12-16-15.jsonl` 中 lane2 实际事件。

## 已验证结论
- `averageLength` 在文档中标注“平均车长 米”，但实际设备值随车辆数累加，为统计周期内该车道被统计车辆的车长总和（总车长，米）；单车平均长度需用 `averageLength / vehicles`。例：15:30:27 lane2 vehicles=3, largeVehicles=1, smallVehicles=2, averageLength=25.0（13m 大车 + 2×6m 小车）；15:08:27 vehicles=2, averageLength=12.0（2×6m）；10:40:01 lane4 vehicles=10, averageLength=92.0。
- `spaceOccupyRatio` 是当前车道（lane2）该条统计记录的空间占有率，设备侧上报、本地 API 仅透传；数值按百分比理解（示例 12.0、17.5、24.0、25.0），不是整条道路或单车指标；即使有车也可能为 0，需结合 vehicles/timeOccupyRatio 等使用。

## 已排除方向/未验证项
- 未找到设备侧 `spaceOccupyRatio` 精确采样公式；文档仅说明字段名，本地实现不重算。

## 关键文件与运行状态
- 只读数据源：`dahua-radar/2026-12-16/raw-events-2026-12-16-15.jsonl`；无代码/数据改动。

## 下一步/待决事项
- 无；如需要 API 文档可在后续任务中修正 `averageLength` 说明。
