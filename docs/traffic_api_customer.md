# 车辆统计查询 API 接入说明

更新日期：2026-12-03。适用于已上线的北京时间范围查询接口。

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

- `start`、`end` 必须同时提供，使用带时区的 ISO 8601；北京时间写成 `2026-12-02T00:00:00+08:00`。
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
    {"camera_id": "example-camera-id", "camera_name": "245", "status": "active"}
  ]
}
```

`camera_id` 是筛选参数使用的标识，必须取自本接口；不能直接使用 `camera_name`（如 `245`）。`status=active` 表示当前处理有效标定下的视频帧，其他状态可能表示等待视频、视频中断或标定异常；状态不证明整个历史窗口的数据完整。

## 4. 每个摄像头的总数与分类统计

```http
GET /api/traffic/counts?start=2026-12-02T00:00:00%2B08:00&end=2026-12-03T00:00:00%2B08:00
Authorization: Bearer <TOKEN>
```

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| start / end | 范围查询时成对提供 | 时间规则见第2节 |
| camera_id | 否 | 不传则返回全部当前配置摄像头；传入则只返回指定摄像头 |

示例只展示一个摄像头、两个类别；实际返回全部配置类别，数量可为0，可能包含历史类别：

```json
{
  "type": "vehicle_counts",
  "scope": "range",
  "window": {"start": "2026-12-02T00:00:00+08:00", "end": "2026-12-03T00:00:00+08:00"},
  "generated_at": "2026-12-03T08:00:00.000+00:00",
  "revision": 123,
  "cameras": [{
    "camera_id": "example-camera-id",
    "camera_name": "245",
    "revision": 123,
    "counting_since": "2026-12-02T01:00:00.000+00:00",
    "updated_at": "2026-12-02T01:01:00.000+00:00",
    "total": 2,
    "counts": [
      {"class_id": 8, "class_name": "Private Car", "count": 1},
      {"class_id": 9, "class_name": "Taxi", "count": 1}
    ]
  }]
}
```

| 字段 | 含义 |
| --- | --- |
| cameras[].total | 该摄像头在指定窗口内的累计车辆数，等于各类别 `count` 之和 |
| cameras[].counts[] | `class_id`、`class_name`、该类别车辆数 `count` |
| cameras[].counting_since / updated_at | 窗口内最早 / 最近一条已记录过线时间；无记录时为 `null`，不表示采集覆盖边界 |
| cameras[].revision | 该摄像头窗口内最大 `event_id`，无记录时为0 |
| revision | 本次返回所有摄像头的最大 `revision`，不是车辆数量 |
| scope / window | `range` 表示范围统计，`window` 表示查询边界 |
| generated_at | 本次响应生成时间 |

无匹配事件的摄像头仍返回，总数和分类数量为0。每次结果是完整统计快照，保存时覆盖对应“窗口 + 摄像头”的值，不能把重复查询结果再次相加；不同窗口的 `revision` 不用于比较结果新旧。

**不带 start/end 的原累计查询仍可使用：** `GET /api/traffic/counts`。当前生产返回 `scope="since_cutover"`、`baseline="2026-12-03T02:19:21+00:00"`，即从北京时间2026-12-03 10:19:21起累计，不按天清零。范围查询可读取基线之前仍保留的事件；请按 `scope` 区分两种结果。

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
    "camera_name": "245",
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

正在采集或仍有事件延迟入库的窗口可能继续变化。统计请求与多页明细请求之间没有固定快照保证；若需对账，使用同一已结束窗口、同一摄像头，并在数据稳定后重新查询。本次只增加主动查询，原有推送保持原行为。
