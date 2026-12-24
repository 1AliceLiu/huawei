# 车辆与道路事件查询 API 接入说明

更新日期：2026-12-24

本说明包含以下查询接口，与现有车辆查询 API（`cameras`、`counts`、`events`）共用同一个入口和同一个 Token：

- `GET /api/traffic/holo-objects`：按小时、按时间段查询全息 `VehicleInOut` 车辆目标流，返回 `objects` 中固定 27 个目标字段；若对象已有确认/继承的车型分类结果，`carType` 替换为分类车型名（字符串）并额外返回 `originalCarType` 原数值；车型分类替换结果相对原始全息帧约有 **1–2 秒延迟**。
- `GET /api/traffic/lane-flow`：按小时、按时间段、按车道查询交通流量统计（每车道 9 个字段）。
- `GET /api/traffic/events`：默认返回超速、交通事故事件，并提供累计及指定时间段的事件数量（不再返回车辆缓行）；传入 `after`/`limit`/`camera_id` 时保留逐车过线分页兼容模式。
- `GET /api/traffic/radar-events`：按小时、按时间段查询超速、交通事故事件（每事件 27 个字段；已取消车辆缓行）。
- `GET /api/traffic/counts`：新增 `camera_name` 查询参数；`radar1`（lane-flow `deviceId=2653`）返回每车道小时统计 `laneFlow`，每 15 分钟刷新并随 webhook 推送。

不传 `start`/`end` 时，`pcu`、`veh/h`、`pcu/h`、`v/c`、`laneFlow.veh`、`laneFlow.pcu` 统一按过去 1 小时滚动窗口计算（截至最近一个已结束的 15 分钟整点，每 15 分钟更新）；传 `start`/`end` 时按查询窗口/间隔计算。

## 1. 接入方式

公网服务地址（必须包含端口 `10000`）：

```text
Base URL: https://supervisor-cx5200-v5.tailb2db87.ts.net:10000
Authorization: Bearer <单独提供的访问 Token>
```

- 客户机器只需能访问 TCP 10000 端口，无需 VPN。
- 公网入口使用 Let's Encrypt 公共证书，调用方保持默认 TLS 校验即可，不需要安装自签名证书。
- Token 通过私密渠道单独交付，不写入 URL、公开文档或代码库。
- 所有查询接口仅使用 HTTPS GET，返回 UTF-8 JSON。
- 内网地址 `https://192.168.1.25:18090` 仅供同网段调试使用，客户统一使用上方公网地址。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/traffic/cameras` | 摄像头标识、名称和运行状态 |
| GET | `/api/traffic/counts` | 视频检测车辆总数、分类数量、流率与饱和度 |
| GET | `/api/traffic/events` | 超速、交通事故事件及累计数量（指定时间段可查范围累计） |
| GET | `/api/traffic/lane-flow` | 查询指定小时、指定车道的交通流量统计 |
| GET | `/api/traffic/radar-events` | 查询指定小时的超速、交通事故事件 |
| GET | `/api/traffic/holo-objects` | 查询指定小时/时间段的雷视全息车辆目标流（仅 `objects` 固定字段） |

**数据口径区分：** `counts` 和 `events` 来自本项目视频检测过线数据；`lane-flow`、`radar-events` 和 `holo-objects` 来自大华雷达事件透传数据（`source=DHNSS`）。两套数据来源不同，统计口径不能直接相加或互相替代。

### 1.1 当前大华透传数据配置

当前大华雷达/透传侧已启用以下检测与统计项（配置由设备及提供方维护，后续可能调整，实际以 API 返回为准）：

| 项目 | 查询接口 | 事件/数据类型 | 当前规则/说明 |
| --- | --- | --- | --- |
| 超速 | `GET /api/traffic/radar-events?event_type=overspeed` | `trafficOverspeed`（`0x106`） | 超速阈值 **80 km/h**；事件中 `speedUpperLimit=80` |
| 交通事故 | `GET /api/traffic/radar-events?event_type=accident` | `trafficAccident`（`0x16`） | 设备/雷达识别到交通事故时推送 |
| 车道流量 | `GET /api/traffic/lane-flow` | `trafficFlowState`（`0x119`） | 按源数据实际车道 `laneN` 动态提供车道流量统计（每车道 9 个字段） |
| 全息车辆目标流 | `GET /api/traffic/holo-objects` | `type="holo"` / `VehicleInOut` | 雷视一体机实时目标流，设备周期约 300ms/帧；返回 `objects` 目标字段，命中分类结果时 `carType` 替换并附带 `originalCarType`，分类替换结果延迟约 1–2 秒，不含 `stats` |

> 事件查询仅返回设备已触发且提供方已解析的数据；未达到上述规则、设备端规则未启用或提供方未解析的行为不会出现在对应事件查询中。车辆正常行驶若未触发超速/事故规则，只会体现在 `lane-flow` 汇总统计中，不会生成事件记录。

## 2. 通用约定

- 请求和响应均为 JSON；`Content-Type: application/json`。
- 错误响应体通常为 `{"error":"说明"}`；先判断 HTTP 状态码，再解析正文。
- 所有查询接口只读，禁止缓存结果，客户端不应假定实时数据永久不变。
- URL 中含空格、`+`、中文等字符时，必须做 URL 编码。使用 `curl --data-urlencode` 或客户端参数编码器可自动处理。

| HTTP 状态码 | 说明 |
| --- | --- |
| 200 | 成功；空窗口、空小时返回 200 及空数组 / 零统计 |
| 400 | 参数格式错误、重复或未知参数 |
| 401 | 缺少或无效 Token |
| 404 | 摄像头或路径不存在 |
| 503 | 服务或数据存储暂不可用 |
| 502 / 504 | 网关上游连接失败或超时，可稍后重试 |

## 3. 时间与查询口径

### 3.1 `counts` / `events`（视频过线数据）

- 范围查询时 `start`、`end` 必须成对提供，使用带时区的 ISO 8601；北京时间写作 `2026-12-02T00:00:00+08:00`。
- 查询依据为过线时间 `crossed_at`，区间为左闭右开 `[start, end)`。
- URL 中的 `+` 必须编码为 `%2B`。
- 响应中的 `crossed_at`、`counting_since`、`updated_at`、`generated_at` 为 UTC（`+00:00`）；显示北京时间时转换为 `+08:00`。
- 时间可带最多 6 位小数秒；`start` 必须早于 `end`。
- 不带 `start`/`end` 的 `counts` 查询仍按累计口径返回。

### 3.2 `lane-flow` / `radar-events` / `holo-objects`（大华透传数据）

这三个接口按**小时文件**查询：

| 参数 | 格式 | 说明 |
| --- | --- | --- |
| `hour` | `YYYY-MM-DD-HH` | 查询指定小时，例如 `2026-12-16-15` 表示 15:00–15:59 |
| `start` / `end` | 带时区的 ISO 8601 | 成对提供，按 `[start, end)` 跨小时查询，例如 `2026-12-16T10:00:00+08:00`；不能与 `hour`/`event_time` 混用 |
| `event_time` | `YYYY-MM-DD HH:MM:SS` 或 `YYYY/MM/DD HH:MM:SS` | 可选，按事件时间精确到秒过滤；省略 `hour` 时可由 `event_time` 自动推导小时 |
| `event_type` | `overspeed` / `accident` | 仅 `radar-events` 使用，见第 8 节 |

- `start`、`end` 的时间规则与 `counts`/`events` 一致：必须带时区、`start < end`，区间为左闭右开 `[start, end)`；URL 中的 `+` 编码为 `%2B`。事件时间按北京时间（UTC+8）壁钟时间与该区间比较。
- 按 `start`/`end` 查询时会自动读取覆盖该时段的所有小时文件，结果按事件时间升序返回；响应中使用 `start`/`end` 字段。
- 小时归属优先使用设备事件时间 `event.eventTime`（全息目标流使用顶层 `eventTime`）；缺失或非法时使用服务端 `receivedAt`；两者都无效时使用服务器 UTC 时间。
- 设备时间按字段原值作为本地壁钟时间（北京时区）解析，不进行 UTC 换算。
- 时间字符串兼容 `-` 和 `/` 两种日期分隔符，也兼容 `2026-12-16 15:00:00` 与 `2026/12/16 15:00:00`。
- **晚到事件**会直接追加到其事件时间对应的过去小时文件；因此当前小时或刚刚过去的小时结果可能继续变化，需要稳定结果时请在时间窗口结束后再查询。车型分类替换结果相对原始全息帧约有 **1–2 秒延迟**，查询最近 1–2 秒的数据时可能尚未包含替换结果，建议稍后重查或轮询。
- 查询的小时数据不存在时返回 `200` 且 `count=0`，不视为错误。
- 目前只覆盖已按小时归档的数据；更早的整日文件不参与小时查询。

## 4. 摄像头列表

```http
GET /api/traffic/cameras
Authorization: Bearer <TOKEN>
```

响应的 `cameras` 数组包含摄像头标识和运行状态（以下示例省略部分诊断字段）：

```json
{
  "cameras": [{
    "camera_id": "example-camera-id",
    "camera_name": "T2751",
    "status": "active",
    "last_frame_age_s": 0.2,
    "pending_events": 0
  }]
}
```

`camera_id` 是事件接口和视频统计的稳定标识；`counts` 同时支持 `camera_name` 筛选（如 `T2751`、`radar1`），`events` 仍使用 `camera_id`。`status=active` 表示当前有有效标定并处理视频帧，其他状态可能表示等待视频、视频中断或标定异常；状态不证明历史窗口数据完整。

### 4.1 摄像头名称

| camera_name | 设施 |
| --- | --- |
| T2762、T2763 | 高速 Dual 3-lane |
| T2761、T2760、T2743、T2750、T2751、T2981 | 红绿灯进口道，2 车道 |
| T2744、T2748 | 红绿灯进口道，3 车道 |
| T3151、T3150、T3149、T2756 | 回环路两车道入口 |
| radar1 | 大华雷达 lane-flow 来源（`deviceId=2653`） |

`camera_name` 用于展示和对账，`counts` 可按 `camera_name` 筛选；`events` 仍使用 `camera_id`。

## 5. 每摄像头车辆统计

```http
GET /api/traffic/counts?start=2026-12-02T00:00:00%2B08:00&end=2026-12-03T00:00:00%2B08:00
Authorization: Bearer <TOKEN>
```

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `start` / `end` | 范围查询时成对提供 | 时间规则见第 3.1 节 |
| `camera_id` | 否 | 不传返回全部当前配置摄像头；传入只返回指定摄像头 |
| `camera_name` | 否 | 按摄像头名称筛选，如 `T2751`、`radar1`；不存在的名称返回 404 |
| `interval` / `intervals` | 否 | `Nmin`、`Nm`、`Nh` 或裸分钟数，1 分钟–24 小时；默认 15 分钟；`interval` 是 `intervals` 的等价别名 |

示例只展示一个摄像头、两个类别；实际返回全部类别，未出现的类别数量为 `0`：

```json
{
  "type": "vehicle_counts",
  "scope": "range",
  "window": {
    "start": "2026-12-02T00:00:00+08:00",
    "end": "2026-12-03T00:00:00+08:00"
  },
  "generated_at": "2026-12-03T08:00:00.000+00:00",
  "revision": 123,
  "cameras": [{
    "camera_id": "example-camera-id",
    "camera_name": "T2751",
    "revision": 123,
    "counting_since": "2026-12-02T01:00:00.000+00:00",
    "updated_at": "2026-12-02T01:01:00.000+00:00",
    "total": 240,
    "pcu": 270,
    "veh/h": 480,
    "pcu/h": 540,
    "v/c": 0.318,
    "counts": [
      {"class_id": 8, "class_name": "Private Car", "count": 120},
      {"class_id": 9, "class_name": "Taxi", "count": 120}
    ]
  }]
}
```

| 字段 | 含义 |
| --- | --- |
| `cameras[].total` | 不传时间参数时为累计车辆数（累计快照保持不变）；传 `start`/`end` 时为窗口内累计车辆数 |
| `cameras[].pcu` | 不传时间参数时按过去 1 小时滚动窗口（截至最近已结束 15 分钟整点，每 15 分钟更新）内分类车辆数加权求和的整数 PCU；传 `start`/`end` 时为该窗口内整数 PCU；未配置系数时为 0 |
| `cameras[].veh/h` | 不传时间参数时为过去 1 小时滚动窗口内车辆数（窗口恰 1 小时，等于车辆小时流率）；传 `start`/`end` 时为该范围内最后一个完整间隔的车辆小时流率 |
| `cameras[].pcu/h` | 不传时间参数时为过去 1 小时滚动窗口内整数 PCU（等价 PCU 小时流率）；传 `start`/`end` 时为该范围内最后一个完整间隔的 PCU 小时流率 |
| `cameras[].v/c` | `pcu/h / 内部容量`，保留 3 位小数；仅已配置容量的摄像头返回 |
| `cameras[].intervals[]` | 传 `intervals` 时返回的逐间隔序列；不传 `start`/`end` 时在过去 1 小时滚动窗口内分桶，传范围时按查询范围分桶 |
| `intervals[].start` / `end` | 桶的 UTC 起止时间 |
| `intervals[].duration_s` / `partial` | 桶实际统计秒数、是否为不完整桶 |
| `intervals[].total` / `pcu` / `veh/h` / `pcu/h` / `v/c` | 桶内车辆数、PCU、小时流率、负荷度 |
| `cameras[].counts[]` | `class_id`、`class_name`、`count` |
| `cameras[].counting_since` / `updated_at` | 窗口内最早 / 最近一条已记录过线时间；无记录时为 `null` |
| `cameras[].revision` | 该摄像头窗口内最大 `event_id`，无记录为 0 |
| `revision` | 所有摄像头返回的最大 `revision`，不是车辆数量 |
| `scope` / `window` | `range` 表示范围统计；`window` 回显查询边界 |
| `generated_at` | 本次响应生成时间（UTC） |

不传 `start`/`end` 时：`total`/`counts` 保持累计快照；`pcu`、`veh/h`、`pcu/h`、`v/c` 统一按过去 1 小时滚动窗口计算（截至最近一个已结束的 15 分钟整点，如 16:20 取 15:15–16:15），每 15 分钟更新。窗口内无事件的摄像头 `pcu`、`veh/h`、`pcu/h`、`v/c` 为 `0`（`v/c` 仅已配置容量的摄像头返回）。

传 `start`/`end` 时：`total`/`counts`/`pcu` 按查询范围统计；`veh/h`、`pcu/h`、`v/c` 仍按该范围内最后一个完整间隔计算。未配置容量的摄像头不返回 `veh/h`、`pcu/h`、`v/c`。

### 5.1 可配置间隔

```http
GET /api/traffic/counts?start=2026-12-09T10:00:00%2B08:00&end=2026-12-09T10:30:00%2B08:00&intervals=30min
Authorization: Bearer <TOKEN>
```

- 默认 15 分钟；`intervals=5min`、`30m`、`1h` 或裸分钟数均可，范围 1 分钟–24 小时。
- 不带 `start`/`end` 时，`intervals` 在过去 1 小时滚动窗口内分桶（默认 15 分钟返回 4 个桶）；camera 顶层 `veh/h`、`pcu/h`、`v/c` 仍是整 1 小时滚动窗口的值。
- 带 `start`/`end` 时按间隔分桶；15 分钟一天 96 个桶，30 分钟 48 个，1 小时 24 个；空桶也返回，指标为 `0`。
- 桶按 UTC 时间轴对齐；香港为 UTC+8，整分钟间隔与本地时刻对齐。
- `veh/h = total × 3600 / duration_s`，`pcu/h` 同理；首尾不完整桶 `partial=true`，按实际 `duration_s` 归一化。
- 传 `start`/`end` 时 camera 顶层的 `veh/h`、`pcu/h`、`v/c` 是范围内最后一个完整间隔的值；`intervals[]` 是区间内逐间隔序列。不传时间参数时顶层是整 1 小时滚动窗口值，`intervals[]` 是该窗口内的细分桶。

示例（每个桶只返回汇总指标；camera 顶层 `counts` 仍是整窗口分类汇总）：

```json
{
  "cameras": [{
    "camera_name": "T2751",
    "total": 240,
    "pcu": 270,
    "veh/h": 480,
    "pcu/h": 540,
    "v/c": 0.318,
    "intervals": [{
      "start": "2026-12-09T02:00:00.000+00:00",
      "end": "2026-12-09T02:30:00.000+00:00",
      "duration_s": 1800,
      "partial": false,
      "total": 240,
      "pcu": 270,
      "veh/h": 480,
      "pcu/h": 540,
      "v/c": 0.318
    }]
  }]
}
```

### 5.2 `v/c` 口径

```text
v/c = pcu/h / 内部容量
```

`v/c` 是负荷度/饱和度，不是百分比：`1.05` 表示 105%，即需求比容量高约 5%。内部容量由服务方配置，不在响应中返回。

| `v/c` | 运行含义 |
| ---: | --- |
| ≤ 0.70 | 余量充足 |
| 0.70–0.85 | 可接受 |
| 0.85–1.00 | 接近饱和 |
| 1.00–1.20 | 达到/超过容量，持续排队 |
| > 1.20 | 明显超饱和 |

1 分钟等短间隔的 `v/c` 波动较大，判断持续拥堵应看 15 分钟或更长的连续桶。

### 5.3 lane-flow 小时统计（`radar1`）

`GET /api/traffic/counts?camera_name=radar1&start=2026-12-16T15:00:00%2B08:00&end=2026-12-16T16:00:00%2B08:00`

大华 lane-flow（`trafficFlowState`，`deviceId=2653`）来源 cam 命名为 `radar1`。匹配到的 camera 对象增加 `laneFlow`，按小时给出源数据实际出现的每条车道 `laneN` 的统计（车道数量不固定为 4，不补齐缺失车道；示例假设源数据有 `lane1`～`lane4`）：

```json
{
  "camera_name": "radar1",
  "laneFlow": {
    "device_id": "2653",
    "hours": [{
      "hour": "2026-12-16-15",
      "start": "2026-12-16T15:00:00+08:00",
      "end": "2026-12-16T16:00:00+08:00",
      "lanes": {
        "lane1": {"veh": 4, "pcu": 4, "averageSpeed": 55.0, "averageLength": 9.0,
                  "spaceOccupyRatio": 15.0, "jamStateName": "通畅"},
        "lane2": {"veh": 0, "pcu": 0, "averageSpeed": 0.0, "averageLength": 0.0,
                  "spaceOccupyRatio": 0.0, "jamStateName": "未知"},
        "lane3": {"veh": 0, "pcu": 0, "averageSpeed": 0.0, "averageLength": 0.0,
                  "spaceOccupyRatio": 0.0, "jamStateName": "未知"},
        "lane4": {"veh": 0, "pcu": 0, "averageSpeed": 0.0, "averageLength": 0.0,
                  "spaceOccupyRatio": 0.0, "jamStateName": "未知"}
      }
    }]
  }
}
```

- 不带 `start`/`end` 时返回**过去 1 小时滚动窗口**，窗口截至最近一个已结束的 15 分钟整点（如 16:20 返回 15:15–16:15），每 15 分钟更新一次；webhook 也按该窗口每 15 分钟推送。
- 指定 `start`/`end` 时按 `[start,end)` 分小时返回覆盖的每个小时（含空小时），`start`/`end` 为与整点小时或查询范围的重叠窗口。
- 每车道小时口径：`veh` 为窗口内该车道 `vehicles` 累计车辆数（整数）；`averageSpeed` 按 `vehicles` 加权平均；`averageLength` 为小时总车长 / 总车辆数（设备 `averageLength` 为车长累计值）；`spaceOccupyRatio` 为样本算术平均；`jamStateName` 取出现次数最多状态，平局按 `拥堵` > `未知` > `通畅`。
- 每车道 `pcu` 口径：读取同一小时窗口内该车道的全息 `VehicleInOut` 车辆目标（按 `objectId` 去重为一辆车，按 `roadwayNumber`/物理车道映射到 `laneN`），取分类结果替换后的 `carType` 车型（确认/继承分类），按现有 PCU 规则 `Σ(车辆数 × 系数)` 加权并用 `int(total + 0.5)` 四舍五入为整数；`radar1` 使用现有 Urban Standard（Ave）系数集。未分类/无车道车辆不参与 PCU；同一车辆跨帧只计一次。

## 6. 超速、交通事故事件与累计数量

```http
GET /api/traffic/events
GET /api/traffic/events?start=2026-12-16T15:00:00%2B08:00&end=2026-12-16T17:00:00%2B08:00
GET /api/traffic/events?hour=2026-12-16-16&event_type=accident
Authorization: Bearer <TOKEN>
```

仅返回超速（`trafficOverspeed`）和交通事故（`trafficAccident`）两类事件，车辆缓行不再上报，也不返回交通流量统计等其他类型。

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `start` / `end` | 否（成对提供） | 带时区的 ISO 8601，按 `[start,end)` 查询并返回该时间段的累计事件数 |
| `hour` | 否 | `YYYY-MM-DD-HH`，查询指定小时 |
| `event_time` | 否 | 精确到秒，兼容 `-` 和 `/`；省略 `hour` 时自动推导小时 |
| `event_type` | 否 | `overspeed`（超速）或 `accident`（交通事故）；省略返回两类事件 |

不带时间参数时统计口径为全部已归档小时（all-time）；带 `start`/`end` 时为该时间段内累计数值。响应字段：

```json
{
  "scope": "range",
  "start": "2026-12-16T15:00:00+08:00",
  "end": "2026-12-16T17:00:00+08:00",
  "window": {"start": "2026-12-16T15:00:00+08:00", "end": "2026-12-16T17:00:00+08:00"},
  "generated_at": "2026-12-16T17:00:05.000+00:00",
  "event_type": null,
  "count": 1,
  "overspeed": 0,
  "accident": 1,
  "events": [{
    "eventName": "交通事故",
    "eventTypeString": "trafficAccident",
    "event": {"eventType": 22, "eventName": "交通事故", "eventTime": "2026/12/16 16:10:10"},
    "imageUrl": ""
  }]
}
```

- `overspeed`、`accident` 是统计窗口内两种事件各自的累计数量；`count` 是当前 `event_type` 筛选后返回的 `events` 条数。
- `events` 结构、`event` 的 27 个字段及 `imageUrl` 见第 8 节；按事件时间升序，不包含车辆缓行事件。
- 不传 `start`/`end` 且不传 `hour`/`event_time` 时 `scope="all_time"`；传小时时 `scope="hour"`；传时间段时 `scope="range"`。
- 时间参数规则与 `radar-events` 一致，非法或未知参数返回 400。晚到事件会追加到对应小时文件，当前小时结果可能继续变化。

### 6.1 兼容逐车过线分页

传 `after`、`limit` 或 `camera_id` 时保留原逐车过线明细分页接口（视频检测数据，与超速/交通事故统计口径不同）：

```http
GET /api/traffic/events?start=2026-12-02T00:00:00%2B08:00&end=2026-12-03T00:00:00%2B08:00&after=0&limit=1000
```

参数：`camera_id`、`after`（默认 0）、`limit`（1–1000，默认 100）、成对 `start`/`end`。响应保留 `scope/window/generated_at/events/next_after/has_more`，每辆车一条过线记录（`event_id`、`camera_id`、`camera_name`、`sequence`、`crossed_at`、`class_id`、`class_name` 等）及原游标分页流程，不返回超速/交通事故累计数量。

## 7. 分车道交通流量统计

```http
GET /api/traffic/lane-flow?hour=2026-12-16-15&lane=2
Authorization: Bearer <TOKEN>
```

数据来自大华透传的 `交通流量统计` 事件（`alarmType=281` / `alarmTypeHex=0x119`，`eventTypeString=trafficFlowState`），按小时归档后查询。

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `hour` | 是（或由 `event_time` 推导，或改用 `start`/`end`） | `YYYY-MM-DD-HH`，如 `2026-12-16-15` |
| `start` / `end` | 否（成对提供） | 带时区的 ISO 8601，按 `[start, end)` 跨小时查询；不能与 `hour`/`event_time` 混用 |
| `lane` | 否 | 正整数；不传返回源数据实际出现的所有 `laneN` 键（不固定为 1～4） |
| `event_time` | 否 | 兼容 `YYYY-MM-DD HH:MM:SS` 和 `YYYY/MM/DD HH:MM:SS`；精确匹配事件时间 |

```json
{
  "hour": "2026-12-16-15",
  "lane": 2,
  "event_time": null,
  "count": 1,
  "events": [{
    "eventTime": "2026/12/16 15:00:27",
    "deviceId": "2653",
    "channel": 0,
    "trafficFlow": {
      "eventTime": "2026/12/16 15:00:27",
      "lane2": [{
        "vehicles": 3,
        "averageSpeed": 44.28,
        "averageLength": 22.0,
        "timeOccupyRatio": 4.503333,
        "spaceOccupyRatio": 0.0,
        "spaceHeadway": 119.8389,
        "timeHeadway": 9.743,
        "density": 0.0,
        "jamStateName": "通畅"
      }]
    }
  }]
}
```

**每个车道查询字段固定为 9 个：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `vehicles` | int | 通过车辆总数 |
| `averageSpeed` | float | 平均车速 km/h |
| `averageLength` | float | 平均车长 米 |
| `timeOccupyRatio` | float | 时间占有率 |
| `spaceOccupyRatio` | float | 空间占有率 |
| `spaceHeadway` | float | 车头间距 米/辆 |
| `timeHeadway` | float | 车头时距 秒/辆 |
| `density` | float | 车辆密度 辆/km |
| `jamStateName` | string | 道路拥挤状况名称：`未知` / `通畅` / `拥堵` |

- 传 `lane` 时，`trafficFlow` 只包含对应 `laneN` 键，事件源数据没有该车道时该事件不返回；不传时包含 `eventTime` 和源数据实际出现的 `laneN` 键，不固定补齐 `lane1`～`lane4`。
- 一个事件在同一车道可能包含多条统计记录，按服务端返回顺序排列，不会合并或覆盖。
- 按时间段查询示例：`GET /api/traffic/lane-flow?start=2026-12-16T15:00:00%2B08:00&end=2026-12-16T17:00:00%2B08:00&lane=2`，响应为 `{"start","end","lane","count","events":[...]}`，`events` 按事件时间升序；结果跨多个小时文件，未分页。
- 只查询已按小时归档的数据，未分页；数据量大时建议缩短时间段或按 `hour` 查询。
- 只读查询，不会写入或修改数据。

## 8. 车辆超速、交通事故事件

```http
GET /api/traffic/radar-events?hour=2026-12-16-16&event_type=accident
Authorization: Bearer <TOKEN>
```

数据来自大华透传的超速、交通事故两类事件。车辆缓行已取消上报，不作为事件返回；交通流量统计等类型也不在本接口返回，交通流量统计请使用第 7 节 `/api/traffic/lane-flow`。响应同时提供当前统计窗口内 `overspeed`、`accident` 两类事件的累计数量。

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `hour` | 是（或由 `event_time` 推导，或改用 `start`/`end`） | `YYYY-MM-DD-HH`，如 `2026-12-16-16` |
| `start` / `end` | 否（成对提供） | 带时区的 ISO 8601，按 `[start, end)` 跨小时查询；不能与 `hour`/`event_time` 混用 |
| `event_type` | 否 | `overspeed`（超速）、`accident`（交通事故）；省略返回两类全部；`slow` 已取消并返回 400 |
| `event_time` | 否 | 兼容 `-` 和 `/`，精确匹配事件时间；省略 `hour` 时自动推导小时 |

`event_type` 同时接受以下别名：

| 取值 | 对应 `eventTypeString` | 中文名 | alarmType |
| --- | --- | --- | --- |
| `overspeed` / `trafficOverspeed` / `0x106` / `超速` | `trafficOverspeed` | 超速 | 262 / 0x106 |
| `accident` / `trafficAccident` / `0x16` / `交通事故` | `trafficAccident` | 交通事故 | 22 / 0x16 |

响应示例（交通事故）：

```json
{
  "hour": "2026-12-16-16",
  "event_type": "trafficAccident",
  "event_time": null,
  "count": 1,
  "overspeed": 0,
  "accident": 1,
  "events": [{
    "eventName": "交通事故",
    "eventTypeString": "trafficAccident",
    "event": {
      "eventType": 22,
      "eventName": "交通事故",
      "plateNumber": "",
      "plateType": "",
      "plateColor": "",
      "vehicleColor": "",
      "vehicleType": "",
      "vehicleSize": "",
      "vehicleLogo": "",
      "boundingLeft": 0,
      "boundingTop": 0,
      "boundingRight": 0,
      "boundingBottom": 0,
      "centerX": 0,
      "centerY": 0,
      "bboxSource": "",
      "speed": 0,
      "drivingDirection": "",
      "gpsLongitude": 0.0,
      "gpsLatitude": 0.0,
      "gpsAltitude": 0.0,
      "gpsSpeed": 0.0,
      "gpsBearing": 0.0,
      "lane": 1,
      "illegalPlace": "BL08CC1RAJ00187",
      "eventTime": "2026/12/16 16:10:10",
      "receiveTime": "2026-12-16 16:10:11.698"
    },
    "imageUrl": ""
  }]
}
```

**每条事件固定返回 `eventName`、`eventTypeString`、`event`、`imageUrl`；`event` 固定包含以下 27 个字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `eventType` | int | 事件类型编号 |
| `eventName` | string | 事件中文名 |
| `plateNumber` | string | 车牌号，可能为空 |
| `plateType` | string | 车牌类型（设备原始字符串） |
| `plateColor` | string | 车牌颜色（如 Blue/Yellow/White/Unknown） |
| `vehicleColor` | string | 车身颜色 |
| `vehicleType` | string | 车辆类型（设备原始字符串，如 MPV/MicroTruck） |
| `vehicleSize` | string | 车辆大小（如 小型车/其他） |
| `vehicleLogo` | string | 车标/物体类型 |
| `boundingLeft` `boundingTop` `boundingRight` `boundingBottom` | int | 检测框，归一化坐标 0–8191 |
| `centerX` `centerY` | int | 中心点，归一化坐标 0–8191 |
| `bboxSource` | string | 检测框来源：`original` / `gps-derived` / `""` |
| `speed` | int | 车速 km/h |
| `drivingDirection` | string | 行驶方向（设备原始字符串，如 Approach） |
| `gpsLongitude` `gpsLatitude` | double | 经纬度；`0.0,0.0` 表示无效 |
| `gpsAltitude` `gpsSpeed` `gpsBearing` | double | 海拔、GPS 速度、航向（通常为 0） |
| `lane` | int | 车道号 |
| `illegalPlace` | string | 违法地点/设备地址 |
| `eventTime` | string | 设备事件时间，如 `2026/12/16 16:02:32` |
| `receiveTime` | string | 服务端接收时间，如 `2026-12-16 16:02:33.286` |

补充说明：

- `imageUrl` 为相对路径；有图事件返回 `/api/traffic/radar-events/image?hour=<小时>&sha256=<消息sha256>`，无图事件为空字符串 `""`。
- 获取图片时携带同一个 `Authorization: Bearer <TOKEN>`：

```http
GET /api/traffic/radar-events/image?hour=2026-12-16-16&sha256=<sha256>
Authorization: Bearer <TOKEN>
```

返回 `Content-Type: image/jpeg`，图片上已按事件 `boundingLeft/Top/Right/Bottom` 绘制红色 BBox（坐标按 0–8192 归一化映射到有效画面区域，已排除顶部 56px OSD 时间戳条）。参数错误返回 `400`，事件或图片不存在返回 `404`。为避免范围查询响应过大，图片不在事件 JSON 中内嵌 Base64，而是通过该地址按需获取。

- 设备未上报的字段按类型返回默认值：`0`、`0.0` 或 `""`。
- `receiveTime` 位于 `event` 对象内；顶层不再重复返回 `receivedAt`。
- 两类事件各自只返回上述固定字段；`raw` 原始结构体、图片 Base64 不在查询响应中返回。
- 按时间段查询示例：`GET /api/traffic/radar-events?start=2026-12-16T15:00:00%2B08:00&end=2026-12-16T17:00:00%2B08:00&event_type=accident`，响应为 `{"start","end","event_type","count","overspeed","accident","events":[...]}`，`events` 按事件时间升序；结果跨多个小时文件，未分页。
- `overspeed`、`accident` 为当前小时/时间段窗口内两类事件的累计数量；`count` 为按 `event_type` 筛选后返回的 `events` 条数。
- 只查询已按小时归档的数据，未分页；晚到事件会追加到对应小时文件。
- 事件时间过滤使用 `event_time` 参数时，需精确到秒；路径中的空格建议使用参数编码器或 `%20`。

## 9. 全息车辆目标流（VehicleInOut）

```http
GET /api/traffic/holo-objects?hour=2026-12-17-08
Authorization: Bearer <TOKEN>
```

数据来自大华全息结构化透传的 `VehicleInOut` 实时车辆目标流（顶层 `type="holo"`、`name="VehicleInOut"`），按小时归档在 `holo-events-YYYY-MM-DD-HH.jsonl`。接口仅返回每帧的 `objects` 目标列表（固定 27 个字段），不返回 `stats`、`radarInstallAngle`、`pts`、`sequence`、`sha256` 等其他字段。

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `hour` | 是（或由 `event_time` 推导，或改用 `start`/`end`） | `YYYY-MM-DD-HH`，如 `2026-12-17-08` |
| `start` / `end` | 否（成对提供） | 带时区的 ISO 8601，按 `[start, end)` 跨小时查询；不能与 `hour`/`event_time` 混用 |
| `event_time` | 否 | 兼容 `YYYY-MM-DD HH:MM:SS` 和 `YYYY/MM/DD HH:MM:SS`；精确到秒匹配帧时间，省略 `hour` 时自动推导小时 |

响应示例（示例只展示 1 帧、1 个目标；实际一帧通常包含多个 `objects`）：

```json
{
  "hour": "2026-12-17-08",
  "event_time": null,
  "count": 1,
  "events": [{
    "eventTime": "2026-12-17 08:54:47.288",
    "deviceId": "2653",
    "channel": 0,
    "objects": [{
      "objectId": 0,
      "speed": 32,
      "objectType": "Vehicle",
      "subObject": 23,
      "lane": 2,
      "roadwayNumber": 3,
      "sensorType": 3,
      "fusionId": 0,
      "radarId": 114,
      "drivingDirections": ["", "", ""],
      "plateNumber": "",
      "plateColor": "",
      "carColor": "",
      "longitude": 114.12633803654832,
      "latitude": 22.500053641577416,
      "carType": 1,
      "virtualCoilDirection": 0,
      "distanceToStop": 0,
      "carX": 2.799999952316284,
      "carY": 340.8999938964844,
      "carAngle": 0,
      "objectInVideoLane": 0,
      "direction": 0,
      "speedX": 0,
      "speedY": -9.1,
      "headingAngle": 0,
      "bbox": {"left": 0, "top": 0, "right": 0, "bottom": 0}
    }]
  }]
}
```

**响应中的 `events[]` 每项固定包含 `eventTime`、`deviceId`、`channel`、`objects`；`objects[]` 每项固定包含以下 27 个字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `objectId` | int | 目标 ID；`0` 常见于仅雷达目标 |
| `speed` | int | 车速，单位 km/h |
| `objectType` | string | 目标类型，如 `Vehicle`、`NonMotor`、`Human` |
| `subObject` | int | 目标子类型枚举值 |
| `lane` | int | 物理车道号；`255` 表示无有效车道/非车道目标 |
| `roadwayNumber` | int | 自定义车道号 |
| `sensorType` | int | 目标来源：`2=视频`、`3=雷达`、`5=融合`（最终以设备定义为准） |
| `fusionId` | int | 雷达与视频融合目标 ID |
| `radarId` | int | 雷达目标 ID |
| `drivingDirections` | string[3] | 行驶方向字符串数组，通常第一个元素为 `Approach`/`Leave` 等 |
| `plateNumber` | string | 车牌号，未识别为 `未知` 或空 |
| `plateColor` | string | 车牌颜色 |
| `carColor` | string | 车身颜色 |
| `longitude` | double | 经度（度） |
| `latitude` | double | 纬度（度） |
| `carType` | int 或 string | 车辆类型；未分类/未替换时为设备原枚举值（int），有确认或继承分类结果时为车型名字符串，原值见 `originalCarType` |
| `originalCarType` | int | 仅 `carType` 被分类结果替换时返回，保存设备原枚举值 |
| `virtualCoilDirection` | int | 车辆驶入/驶出虚拟线圈状态枚举值 |
| `distanceToStop` | double | 距停车线距离（米） |
| `carX` | double | 相对设备/车道中心的横向坐标 X（米） |
| `carY` | double | 相对设备/车道中心的纵向坐标 Y（米） |
| `carAngle` | double | 车辆角度 |
| `objectInVideoLane` | int | 是否在视频车道内：`0=未知`、`1=不在`、`2=在` |
| `direction` | int | 实际行驶方向：`0=未知`、`1=直行`、`2=左转`、`3=右转`、`4=掉头` |
| `speedX` | float | 横向速度（m/s） |
| `speedY` | float | 纵向速度（m/s） |
| `headingAngle` | double | 航向角（度） |
| `bbox` | object | 车身包围盒：`{left, top, right, bottom}`，0–8191 相对坐标 |

补充说明：

- 单小时/`event_time` 查询响应为 `{"hour","event_time","count","events"}`；`start`/`end` 时间段查询响应为 `{"start","end","count","events"}`，`events` 按事件时间升序。`count` 为帧数（`events` 数组长度），不是目标总数；`objects.length` 也只是该帧的目标条目数，不等于独立目标数（见 9.1）。
- 按时间段查询示例（推荐使用秒级/短时间段，数据量较大）：`GET /api/traffic/holo-objects?start=2026-12-17T08:54:47%2B08:00&end=2026-12-17T08:54:50%2B08:00`。
- `objects` 是完整快照，不是增量；同一目标可能因来源不同在同一帧中出现多条（例如 `sensorType=5` 融合与 `sensorType=2` 视频），如需统计独立目标请自行按 `objectId`/`radarId`/`fusionId` 去重。
- 车型分类结果来自生产 `classifier` 服务（2653、按设备/通道/序列/对象下标对齐）；未命中、时钟未校准或证据不足的对象保留原始数值 `carType`，不会编造分类值。
- 车型分类替换结果相对原始全息帧约有 **1–2 秒延迟**（分类服务需等待视频预测确认）；查询当前小时或未封口小时时，晚到的分类替换结果会继续追加，建议对最近 1–2 秒窗口稍后重查或轮询。
- 分类结果替换时，追踪同一辆车通过 `radar_vhc_id` 和 `camera_vhc_id` 同时定位（对应接口返回的 `radarId` 和 `objectId`）；若 `radar_vhc_id` 为 `0`，则依赖 `camera_vhc_id` 定位并继承同一车辆的分类结果。
- 全息流约每 300ms 一帧，单小时数据量很大且接口未分页；查询较大的小时或时间段会返回很大的 JSON，建议按秒或短时间段查询。
- 接口只查询已按小时归档的全息文件（`holo-events-YYYY-MM-DD-HH.jsonl`）；更早未单独归档的数据不在本接口返回。晚到帧会追加到对应小时文件；空小时返回 `200` 且 `count=0`。
- 设备未上报的字段按类型返回默认值：`0`、`0.0`、`""`、`["","",""]` 或 `{"left":0,"top":0,"right":0,"bottom":0}`。

### 9.1 `objectNum` 与 `objects` 的关系

`objectNum: 45` 表示**这一帧快照**中 `objects` 数组有 45 条目标记录，**不表示**“这一秒记录了 45 个目标”。

以 `eventTime = 2026-12-17 08:54:47.288` 的一帧为例：

- 该 `eventTime` 是一个瞬间帧的时间；全息帧约每 300ms 推送一次，1 秒约 3 帧。
- `objectNum = 45` 与 `len(objects) = 45` 一致，表示 SDK 在该帧上报了 45 条目标条目。
- 这 45 条目标条目不等于 45 辆独立目标：
  - 18 个非零 `objectId`，每个目标同时以 `sensorType=5`（融合）和 `sensorType=2`（视频）各上报一次，共 36 条；
  - 另有 9 条 `objectId=0`、`sensorType=3` 的纯雷达目标，按不同 `radarId` 区分；
  - 因此这一帧实际约 **27 个不同目标实例**（18 个视频/融合目标 + 9 个纯雷达目标），不是 45 个。
- `objects` 是整帧全量快照，不是增量；统计“每秒/每分钟有多少目标”时，需要按帧内唯一目标去重（并结合时间顺序跟踪），不能直接累加每帧的 `objectNum` 或 `objects.length`。

> 本接口响应不包含 `objectNum` 字段；`events[].objects.length` 对应原始帧 `objectNum` 的条目数（正常帧两者一致）。`count` 是帧数，不是目标数。

## 10. 调用示例

以下示例适用于 Bash / Linux / macOS；`TOKEN` 替换为单独收到的凭据。

```bash
BASE='https://supervisor-cx5200-v5.tailb2db87.ts.net:10000'
TOKEN='<TOKEN>'

# 摄像头和车辆统计
curl --fail-with-body --max-time 30 --get "$BASE/api/traffic/cameras" \
  -H "Authorization: Bearer $TOKEN"

curl --fail-with-body --max-time 30 --get "$BASE/api/traffic/counts" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'start=2026-12-16T10:00:00+08:00' \
  --data-urlencode 'end=2026-12-16T11:00:00+08:00' \
  --data-urlencode 'intervals=15min'

# 逐车事件
curl --fail-with-body --max-time 30 --get "$BASE/api/traffic/events" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'after=0' --data-urlencode 'limit=1000'

# 分车道交通流量统计（指定小时、指定车道）
curl --fail-with-body --max-time 30 --get "$BASE/api/traffic/lane-flow" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'hour=2026-12-16-15' \
  --data-urlencode 'lane=2'

# 按时间段查询分车道交通流量统计（左闭右开 [start, end)）
curl --fail-with-body --max-time 30 --get "$BASE/api/traffic/lane-flow" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'start=2026-12-16T15:00:00+08:00' \
  --data-urlencode 'end=2026-12-16T17:00:00+08:00' \
  --data-urlencode 'lane=2'

# 雷达事件（超速/交通事故，按小时、按事件类型）
curl --fail-with-body --max-time 30 --get "$BASE/api/traffic/radar-events" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'hour=2026-12-16-16' \
  --data-urlencode 'event_type=accident'

# 超速/交通事故事件及累计数量（按时间段）
curl --fail-with-body --max-time 30 --get "$BASE/api/traffic/events" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'start=2026-12-16T15:00:00+08:00' \
  --data-urlencode 'end=2026-12-16T17:00:00+08:00'

# 按精确事件时间查询（兼容 /）
curl --fail-with-body --max-time 30 --get "$BASE/api/traffic/radar-events" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'event_time=2026/12/16 16:10:10' \
  --data-urlencode 'event_type=accident'

# 按时间段查询雷达事件
curl --fail-with-body --max-time 30 --get "$BASE/api/traffic/radar-events" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'start=2026-12-16T15:00:00+08:00' \
  --data-urlencode 'end=2026-12-16T17:00:00+08:00' \
  --data-urlencode 'event_type=accident'

# 全息车辆目标流（按小时）
curl --fail-with-body --max-time 30 --get "$BASE/api/traffic/holo-objects" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'hour=2026-12-17-08'

# 全息车辆目标流（按时间段，建议短时间段）
curl --fail-with-body --max-time 30 --get "$BASE/api/traffic/holo-objects" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'start=2026-12-17T08:54:47+08:00' \
  --data-urlencode 'end=2026-12-17T08:54:50+08:00'
```

## 11. 类别与错误处理

当前视频检测模型类别（客户端以响应中的 `class_id/class_name` 为准，并兼容后续新增类别）：

| class_id | class_name | class_id | class_name |
| --- | --- | --- | --- |
| 0 | Coach | 6 | Motorcycle |
| 1 | Franchised Bus | 7 | PLB GMB |
| 2 | HGV | 8 | Private Car |
| 3 | LGV | 9 | Taxi |
| 4 | Light Bus | 10 | Van |
| 5 | MGV | 11 | Container |

无法确定类别的事件可能返回 `class_id=-1`、`class_name="Unknown"`。

- `cameras` / `counts` / `events` 为视频检测数据；`lane-flow` / `radar-events` / `holo-objects` 为大华透传数据。
- 空窗口或空小时返回 `200` 和零统计/空数组，不代表该时段一定没有车辆；摄像头实际采集起点和中断情况可能不同。
- `counts` 的统计请求与多页 `events` 请求之间没有固定快照保证；对账时使用同一已结束窗口、同一摄像头，待数据稳定后再查询。
- 当前事件库最早记录为北京时间 2026-12-01 17:20:40；更早窗口的 0 仅表示库中无记录，不代表当时无车辆。
- `lane-flow` / `radar-events` / `holo-objects` 结果来自小时文件；当前小时或未封口小时可能继续追加晚到事件。
- `holo-objects` 的车型分类替换结果相对原始全息帧约有 **1–2 秒延迟**；实时轮询时需考虑该延迟，最近 1–2 秒窗口可能稍后才出现替换结果。
- `holo-objects` 每帧约包含数十个目标、约 300ms 一帧，未分页；时间范围过大时响应体很大，建议按秒或短时间段查询。
- 1 分钟粒度的 `v/c` 波动较大；持续拥堵判断应使用 15 分钟或更长间隔。

## 12. 主动推送（如服务方启用）

服务方配置 webhook 后，会向接收地址 POST 累计车辆数量快照（与 `/api/traffic/counts` 基础结构一致）：

- 不包含 camera 级 `pcu`；包含 `veh/h`、`pcu/h`、`v/c` 和 `radar1` 的 `laneFlow` 统计（含每车道 `veh`/`pcu`），这些指标统一为过去 1 小时滚动窗口（截至最近已结束的 15 分钟整点），每 15 分钟更新；`total`/`counts` 仍为累计快照。
- 其他计数变化仍按原逻辑触发推送。
- 同一 `revision` 可能因 15 分钟指标或 `laneFlow` 更新而重发；接收方在核心计数未变时应接受并覆盖这些字段。
- 接收方按摄像头保存快照时直接覆盖，不能把累计值再次相加。
- `lane-flow`、`radar-events`、`holo-objects` 明细仍通过上述 GET 接口按小时/时间段查询。
