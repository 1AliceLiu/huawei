# lane-flow / radar-events 查询统计（2026-12-16 16:00:00–16:01:00）

查询接口（生产 API，区间 `[start,end)`，北京时间）：

- `/api/traffic/lane-flow?start=2026-12-16T16:00:00+08:00&end=2026-12-16T16:01:00+08:00`
- `/api/traffic/radar-events?start=2026-12-16T16:00:00+08:00&end=2026-12-16T16:01:00+08:00`

原始响应：`lane-flow.json`、`radar-events.json`（同目录）。

## 数量汇总

- lane-flow：1 条流量统计事件，包含 4 条车道记录（lane1～lane4 各 1 条），车道车辆数合计 4。
- radar-events：11 条事件，全部为 `trafficSmallDisplacement`（车辆缓行）；超速 0 条，交通事故 0 条。
- 合计：12 条顶层事件；按车道统计记录与雷达事件明细合计 15 条（4 条车道记录 + 11 条雷达事件）。

## lane-flow 明细（事件时间 2026/12/16 16:00:27，deviceId=2653，channel=0）

| 车道 | vehicles | averageSpeed | averageLength | timeOccupyRatio | spaceOccupyRatio | spaceHeadway | timeHeadway | density | jamStateName |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| lane1 | 0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 通畅 |
| lane2 | 1 | 27.36 | 6.0 | 2.3 | 12.0 | 0.0 | 0.0 | 0.0 | 通畅 |
| lane3 | 0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 通畅 |
| lane4 | 3 | 39.024002 | 18.0 | 7.168333 | 0.0 | 206.89224 | 19.086 | 0.0 | 通畅 |

## radar-events 汇总

- 类型：车辆缓行 11 条（100%）。
- 事件时间范围：`2026/12/16 16:00:00` ～ `2026/12/16 16:00:43`。
- 接收时间范围：`2026-12-16 16:00:01.491` ～ `2026-12-16 16:00:44.582`。
- 按秒分布：16:00:00=2、16:00:01=1、16:00:02=3、16:00:04=1、16:00:06=1、16:00:39=2、16:00:43=1。
- 按车道：lane1=2、lane2=1、lane3=2、lane4=6。
- 车速：最小 0、最大 27 km/h、平均 15.09 km/h。
- 行驶方向：全部 `Approach`。
- 车型：Unknown 3、Taxi 2、SaloonCar 2、PassengerCar 1、Bus 1、Police 1、MidPassengerCar 1。
- 车身颜色：Unknown 3、White 3、Green 2、Black 2、Darkorange 1。
- 车辆大小：小型车 8、其他 3。
- 车牌：仅 1 条有车牌 `<REDACTED_PLATE_3>`（Hongkong / Yellow），其余为空。
- 特殊项：2 条缓行事件车速为 0（lane1，16:00:02 与 16:00:04）；16:00:39 有 1 条 Police 车辆缓行（lane4，速度 2）。
