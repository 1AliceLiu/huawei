# 车辆统计查询 API 接入说明

更新日期：2026-12-09。本版新增 `veh/h`、`pcu/h`、`v/c` 和可配置 `intervals`；`total`、`pcu`、`counts` 的原有口径不变。已于 2026-12-09 上线。

## 0. 本版变更

- `camera_name` 使用现场真实名称 `T2762` 等；`camera_id` 不变，筛选仍用 `camera_id`。
- 新增 `veh/h`、`pcu/h`、`v/c`，取最后一个完整统计间隔；默认 15 分钟。
- 新增 `intervals` 参数，可把间隔改为 1 分钟–24 小时；带 `start`/`end` 时返回逐间隔序列。
- `total`、`pcu`、`counts` 仍是查询窗口累计统计，实时更新。
- webhook 推送也包含 `veh/h`、`pcu/h`、`v/c`；其他推送逻辑不变。

## 1. 接入方式

客户系统直接通过 HTTPS GET 查询现有 gateway，无需重新封装 API。

```text
Base URL: https://supervisor-cx5200-v5.tailb2db87.ts.net:10000
Authorization: Bearer <TOKEN>
```

地址必须包含端口 `10000`。Token 由服务提供方单独交付，沿用现有有效凭据，不写入 URL。返回数据为 JSON。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/traffic/cameras` | 获取摄像头 ID、名称和运行状态 |
| GET | `/api/traffic/counts` | 查询每个摄像头的车辆总数及各类别数量 |
| GET | `/api/traffic/events` | 分页查询逐车过线明细 |

建议调用顺序：获取摄像头列表 → 查询统计 → 按需分页拉取明细。

## 2. 时间与统计口径

- 范围查询时 `start`、`end` 必须同时提供，使用带时区的 ISO 8601；北京时间写成 `2026-12-02T00:00:00+08:00`。不带 `start/end` 时按累计口径查询。
- 查询依据为车辆过线时间 `crossed_at`，区间为左闭右开 `[start, end)`，包含开始时刻、不包含结束时刻。
- 查询北京时间12月1日、2日两天：`start=2026-12-01T00:00:00+08:00`，`end=2026-12-03T00:00:00+08:00`。
- URL 中的 `+` 必须编码为 `%2B`。使用客户端的参数编码器，或下方 `curl --data-urlencode` 示例，可自动处理。
- 响应的 `crossed_at`、`counting_since`、`updated_at`、`generated_at` 使用 UTC（`+00:00`）；显示北京时间时转换为 `+08:00`。`window` 回显传入的带时区边界。
- 时间可带最多6位小数秒；现有事件以毫秒记录。`start` 必须早于 `end`。

每条明细代表一个摄像头记录的一次车辆过线事件。同一辆车经过多个摄像头时，每路分别计数；明细不包含车牌、图片或跨摄像头车辆身份识别。

## 3. 摄像头列表

```http
GET /api/traffic/cameras
Authorization: Bearer <TOKEN>
```

以下示例省略运行诊断字段：

```json
{
  "cameras": [
    {"camera_id": "example-camera-id", "camera_name": "T2751", "status": "active"}
  ]
}
```

`camera_id` 是筛选参数使用的标识，必须取自本接口；不能直接使用 `camera_name`（如 `T2751`）。`status=active` 表示当前处理有效标定下的视频帧，其他状态可能表示等待视频、视频中断或标定异常；状态不证明整个历史窗口的数据完整。

### 3.1 摄像头名称

| camera_name | 设施 |
|---|---|
| T2762、T2763 | 高速 Dual 3-lane |
| T2761、T2760、T2743、T2750、T2751、T2981 | 红绿灯进口道，2 车道 |
| T2744、T2748 | 红绿灯进口道，3 车道 |
| T3151、T3150、T3149、T2756 | 回环路两车道入口 |

`camera_name` 用于展示和对账；筛选、关联事件时仍使用 `camera_id`。

## 4. 每个摄像头的总数与分类统计

```http
GET /api/traffic/counts?start=2026-12-02T00:00:00%2B08:00&end=2026-12-03T00:00:00%2B08:00
Authorization: Bearer <TOKEN>
```

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| start / end | 范围查询时成对提供 | 时间规则见第2节 |
| camera_id | 否 | 不传则返回全部当前配置摄像头；传入则只返回指定摄像头 |
| interval / intervals | 否 | 支持 `Nmin`、`Nm`、`Nh` 或裸分钟数，范围 1 分钟–24 小时；默认 15 分钟；可单独使用；与 `start`/`end` 一起时返回 `intervals[]` 序列 |

示例只展示一个摄像头、两个类别；实际返回全部配置类别，数量可为0，可能包含历史类别。`total`/`pcu` 是查询窗口累计值；`veh/h`、`pcu/h`、`v/c` 是最后一个完整间隔的值（默认 15 分钟，可由 `intervals` 修改）：

```json
{
  "type": "vehicle_counts",
  "scope": "range",
  "window": {"start": "2026-12-02T00:00:00+08:00", "end": "2026-12-03T00:00:00+08:00"},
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
| cameras[].total | 该摄像头在指定窗口内的累计车辆数，等于各类别 `count` 之和 |
| cameras[].pcu | 该摄像头在指定窗口内的整数 PCU，按该 cam 的系数集对 `counts` 加权求和；未配置系数的 cam 返回 0 并输出 warning |
| cameras[].veh/h | 最后一个完整间隔的车辆小时流率 |
| cameras[].pcu/h | 最后一个完整间隔的 PCU 小时流率 |
| cameras[].v/c | `pcu/h / 内部容量`，保留 3 位小数；仅已配置容量的 cam 返回 |
| cameras[].intervals[] | 仅传 `intervals` 时：按指定间隔分桶的序列 |
| intervals[].start / end / duration_s / partial | 桶起止、实际统计秒数、是否为不完整桶 |
| intervals[].total / pcu / veh/h / pcu/h / v/c | 桶内车辆数、PCU、小时流率和负荷度 |
| cameras[].counts[] | `class_id`、`class_name`、该类别车辆数 `count` |
| cameras[].counting_since / updated_at | 窗口内最早 / 最近一条已记录过线时间；无记录时为 `null`，不表示采集覆盖边界 |
| cameras[].revision | 该摄像头窗口内最大 `event_id`，无记录时为0 |
| revision | 本次返回所有摄像头的最大 `revision`，不是车辆数量 |
| scope / window | `range` 表示范围统计，`window` 表示查询边界 |
| generated_at | 本次响应生成时间 |

`veh/h`、`pcu/h`、`v/c` 始终按最后一个完整间隔计算，不随查询窗口长度变化；间隔宽度由 `intervals` 指定，默认 15 分钟。`total`、`pcu`、`counts` 仍按查询窗口统计。未配置容量的 cam 不返回这三个字段，并在启动时输出 `[vc] WARNING missing capacity mapping`。

无匹配事件的摄像头仍返回，总数、分类数量和 `pcu` 均为0。查询 API 和 webhook 推送都包含 `veh/h`、`pcu/h`、`v/c`；查询 API 按 `intervals` 指定间隔更新，webhook 默认按 15 分钟更新；其他计数更新逻辑不变。每次结果是完整统计快照，保存时覆盖对应“窗口 + 摄像头”的值，不能把重复查询结果再次相加；不同窗口的 `revision` 不用于比较结果新旧。

### 4.1 可配置间隔粒度

```http
GET /api/traffic/counts?start=2026-12-09T10:00:00%2B08:00&end=2026-12-09T10:30:00%2B08:00&intervals=30min
Authorization: Bearer <TOKEN>
```

- `intervals` 支持 `Nmin`、`Nm`、`Nh` 或裸分钟数，范围 1 分钟–24 小时；`interval` 是等价别名。
- 默认间隔为 15 分钟；`intervals=15min` 与不传时的指标口径一致。
- 不带 `start`/`end` 时，例如 `GET /api/traffic/counts?intervals=5min`，返回最后一个完整 5 分钟间隔的 `veh/h`、`pcu/h`、`v/c`，`intervals[]` 只含这 1 个桶。
- 带 `start`/`end` 时，在指定时间段内按 `intervals` 指定的宽度分桶；15 分钟一整天 96 个桶，30 分钟 48 个，1 小时 24 个；空桶也返回，`total=0`、`veh/h=0`、`pcu/h=0`。
- 桶按 UTC 时间轴对齐；香港是 UTC+8，整分钟间隔与本地时刻对齐。
- 每个桶返回 `total`（车辆数）、`pcu`、`veh/h`、`pcu/h`、`v/c`，以及实际 `duration_s`。
- `veh/h = total × 3600 / duration_s`；`pcu/h` 同理。
- 首尾不完整桶 `partial=true`，按实际 `duration_s` 归一化，不按固定间隔硬乘。
- 带 `intervals` 时，camera 顶层的 `veh/h`、`pcu/h`、`v/c` 是最后一个完整间隔的值；`intervals[]` 是区间内逐间隔序列。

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

**不带 start/end 的原累计查询仍可使用：** `GET /api/traffic/counts`。当前生产返回 `scope="since_cutover"`、`baseline="2026-12-03T02:19:21+00:00"`，即从北京时间2026-12-03 10:19:21起累计，不按天清零。范围查询可读取基线之前仍保留的事件；请按 `scope` 区分两种结果。

### 4.2 `v/c` 口径

```text
v/c = pcu/h / 内部容量
```

- `v/c` 是负荷度/饱和度，不是百分比字段；`1.05` 表示 105%，即需求比容量高约 5%。
- `v/c` 的间隔宽度由 `intervals` 指定，默认 15 分钟。
- 内部容量由服务方按道路类型和摄像头配置，不在响应中返回。

| v/c | 运行含义 |
|---:|---|
| ≤ 0.70 | 余量充足 |
| 0.70–0.85 | 可接受 |
| 0.85–1.00 | 接近饱和 |
| 1.00–1.20 | 达到/超过容量，持续排队 |
| > 1.20 | 明显超饱和 |

1 分钟等短间隔的 `v/c` 波动较大，适合观察短时峰值；判断持续拥堵应看 15 分钟或更长的连续桶。

## 5. 逐车明细与分页

```http
GET /api/traffic/events?start=2026-12-02T00:00:00%2B08:00&end=2026-12-03T00:00:00%2B08:00&after=0&limit=1000
Authorization: Bearer <TOKEN>
```

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| start / end | 范围查询时成对提供 | 时间规则见第2节 |
| camera_id | 否 | 只返回指定摄像头；不传则返回库中全部匹配事件 |
| after | 否 | 非负整数，默认0；只返回 `event_id > after` 的记录，最大9223372036854775807 |
| limit | 否 | 每页数量，1–1000，默认100 |

以下示例省略辅助跟踪字段：

```json
{
  "scope": "range",
  "window": {"start": "2026-12-02T00:00:00+08:00", "end": "2026-12-03T00:00:00+08:00"},
  "generated_at": "2026-12-03T08:00:00.000+00:00",
  "events": [{
    "event_id": 123,
    "camera_id": "example-camera-id",
    "camera_name": "T2751",
    "sequence": 42,
    "crossed_at": "2026-12-02T01:00:00.000+00:00",
    "class_id": 8,
    "class_name": "Private Car"
  }],
  "next_after": 123,
  "has_more": false
}
```

`event_id` 是当前事件库内全局递增的入库编号，用于游标与去重；`sequence` 是单个摄像头的事件序号。`crossed_at` 是过线时间，上例对应北京时间12月2日09:00。事件还可能包含 `track_id`、`tracking_epoch`、`crossing_x`、`crossing_y`、`video_time_s`、`predicted` 等辅助字段；跟踪编号不能用作跨摄像头或永久车辆标识。

1. 第一页用 `after=0`，处理并可靠保存本页事件后，保存返回的 `next_after`。
2. `has_more=true` 时继续请求，把 `after` 改为上一页的 `next_after`；保持相同 `start/end/camera_id`。
3. `has_more=false` 表示本次查询时已读完；空结果为 `events=[]`，`next_after` 保持传入值。
4. 请求失败可用原游标重试，消费端按 `event_id` 去重。切换窗口或摄像头条件时使用独立游标，新查询从0开始。

结果按 `event_id` 升序，跨摄像头不保证过线时间全局排序。不带时间参数时保留原增量分页行为，不限制过线时间。历史已停用摄像头的事件可能出现在未筛选的明细中；统计接口只列出当前配置摄像头，逐路对账时使用同一 `camera_id`。

## 6. 调用示例

下例为 Bash / Linux / macOS 的 curl 写法；`TOKEN` 替换为单独收到的凭据。Windows 可使用 `curl.exe` 并将命令写成一行。

```bash
BASE='https://supervisor-cx5200-v5.tailb2db87.ts.net:10000'
TOKEN='<TOKEN>'

curl --fail-with-body --max-time 30 --get "$BASE/api/traffic/counts" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'start=2026-12-02T00:00:00+08:00' \
  --data-urlencode 'end=2026-12-03T00:00:00+08:00'

curl --fail-with-body --max-time 30 --get "$BASE/api/traffic/counts" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'start=2026-12-02T00:00:00+08:00' \
  --data-urlencode 'end=2026-12-03T00:00:00+08:00' \
  --data-urlencode 'intervals=15min'

curl --fail-with-body --max-time 30 --get "$BASE/api/traffic/events" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'start=2026-12-02T00:00:00+08:00' \
  --data-urlencode 'end=2026-12-03T00:00:00+08:00' \
  --data-urlencode 'after=0' --data-urlencode 'limit=1000'
```

只查一路时再加 `--data-urlencode 'camera_id=<实际camera_id>'`。

## 7. 类别、错误与数据边界

当前模型类别如下；客户端以响应中的 `class_id/class_name` 为准，并兼容增加的类别及辅助字段。

| class_id | class_name | class_id | class_name |
| --- | --- | --- | --- |
| 0 | Coach | 6 | Motorcycle |
| 1 | Franchised Bus | 7 | PLB GMB |
| 2 | HGV | 8 | Private Car |
| 3 | LGV | 9 | Taxi |
| 4 | Light Bus | 10 | Van |
| 5 | MGV | 11 | Container |

无法确定类别的事件可能返回 `class_id=-1`、`class_name="Unknown"`。

| HTTP 状态码 | 处理方式 |
| --- | --- |
| 200 | 成功，空窗口也返回200及零统计 / 空数组 |
| 400 | 检查时间、分页参数、重复或未知参数；修正后重试 |
| 401 | 缺少或无效 Token，检查 `Authorization: Bearer ...` |
| 404 | 摄像头或路径不存在，重新获取摄像头列表并检查路径 |
| 503 | 事件服务或存储暂不可用，稍后重试 |
| 502 / 504 | 网关上游连接失败或超时，稍后重试；大窗口可拆成不重叠的小窗口 |

API 错误体为 `{"error":"说明"}`；网关错误可能为其他格式，先判断 HTTP 状态码再解析正文。所有接口仅使用 GET，禁止缓存查询结果；客户端不应假定实时数据永久不变。

当前生产事件库最早记录为北京时间 **2026-12-01 17:20:40**。更早窗口返回0仅表示当前库没有记录，不证明当时没有车辆；各摄像头的实际采集起点、中断情况可能不同。本次未补齐历史数据。

正在采集或仍有事件延迟入库的窗口可能继续变化。统计请求与多页明细请求之间没有固定快照保证；若需对账，使用同一已结束窗口、同一摄像头，并在数据稳定后重新查询。本次查询 API 增加 `veh/h`、`pcu/h`、`v/c` 和 `intervals`；webhook 推送也包含前三个指标，其他推送行为不变。

## 8. 推送（如服务方启用）

服务方配置 webhook 后，会向接收地址 POST 累计统计快照。推送结构与 `/api/traffic/counts` 的基础结构一致，但：

- 不包含 `pcu`。
- 包含 `veh/h`、`pcu/h`、`v/c`，默认按 15 分钟更新。
- 其他计数变化仍按原逻辑触发推送。
- 同一 `revision` 可能因 15 分钟指标更新而重发；接收方在核心计数未变时应接受并覆盖这三个指标，不要仅因 `revision` 相同就拒绝。
- 接收方按摄像头保存快照时直接覆盖，不能把累计值再次相加。
