# 实时车辆类别事件 API

[车辆统计查询 API 接入说明](traffic_api_customer.md)


## 按北京时间查询车辆统计与明细

可在 `/api/traffic/counts` 和 `/api/traffic/events` 中成对增加 `start`、`end`。不带这两个参数时，原累计 `total`/`counts` 统计、事件分页和推送累计快照行为保持不变；但 `pcu`、`veh/h`、`pcu/h`、`v/c` 和 `laneFlow` 的 `veh`/`pcu` 统一使用过去 1 小时滚动窗口（截至最近已结束的 15 分钟整点，每 15 分钟更新）。当前生产累计统计使用 `scope: "since_cutover"` 及原计数基线。

时间必须是带时区的 ISO 8601。北京时间使用 `+08:00`，URL 中的 `+` 必须编码为 `%2B`；也可由客户端的 query 参数编码器自动编码。服务端统一转 UTC，按过线时间 `crossed_at` 查询左闭右开区间 `[start,end)`。

```text
GET /api/traffic/counts?start=2026-12-01T00:00:00%2B08:00&end=2026-12-03T00:00:00%2B08:00
GET /api/traffic/events?start=2026-12-01T09:00:00%2B08:00&end=2026-12-01T13:00:00%2B08:00&after=0&limit=1000
Authorization: Bearer <原token>
```

第一例表示北京时间12月1日、2日两天，结束日期为12月3日零时。`counts` 支持 `camera_id`、`camera_name` 筛选（例如 `T2751`、`radar1`）。`events` 默认返回超速、交通事故事件及累计数量（见下方），只有传 `after`/`limit`/`camera_id` 时才进入逐车过线分页兼容模式（此时按 `camera_id` 筛选）。

`counts` 返回当前配置中每个cam在窗口内的累计车辆数 `total`，以及各类别数量 `counts`；无数据cam仍返回0。范围统计查询完整 `events` 表，不受累计统计切点限制，不读 `vehicle_counts` 汇总表。响应增加：

```json
{
  "type": "vehicle_counts",
  "scope": "range",
  "window": {"start": "2026-12-01T09:00:00+08:00", "end": "2026-12-01T13:00:00+08:00"},
  "generated_at": "2026-12-03T07:00:00.000+00:00",
  "revision": 123,
  "cameras": [{
    "camera_id": "...", "camera_name": "245", "total": 2, "pcu": 2,
    "counts": [{"class_id": 8, "class_name": "Private Car", "count": 2}]
  }]
}
```

每个 camera 还返回整数 `pcu`：不传 `start`/`end` 时按过去 1 小时滚动窗口（截至最近已结束的 15 分钟整点，每 15 分钟更新）内分类车辆数按该 cam 系数集加权求和、四舍五入到整数；传范围时按该窗口 counts 加权。已配置容量的 cam 同时返回 `veh/h`、`pcu/h` 和 `v/c`（`pcu/h / 内部容量`，保留 3 位小数）：不传 `start`/`end` 时这三个指标使用同一过去 1 小时滚动窗口（`veh/h` 等于窗口内车辆数、`pcu/h` 等于窗口内 PCU）；传范围时取范围内最后一个完整间隔。未配置容量时不返回这三个字段。例如：

```json
{"pcu": 850, "veh/h": 480, "pcu/h": 540, "v/c": 0.318}
```

`pcu`、`veh/h`、`pcu/h`、`v/c` 出现在查询 API 和 webhook 推送；不传时间参数和推送时统一使用过去 1 小时滚动窗口、每 15 分钟更新；显式范围查询按范围统计/最后一个完整间隔。`total`/`counts` 累计快照逻辑不变。系数集与映射见 [pcu_calculation_rules.md](pcu_calculation_rules.md)，容量映射见 [camera_capacity_mapping.md](camera_capacity_mapping.md)。未配置系数的 cam 返回 `pcu: 0` 并输出 `[pcu] WARNING` 日志；未配置容量的 cam 输出 `[vc] WARNING`。

`intervals` 支持 `Nmin`、`Nm`、`Nh` 或裸分钟数（1 分钟–24 小时，默认 15 分钟），`interval` 是等价别名。可单独使用，也可与 `start`/`end` 一起使用。不带时间范围时在最近 1 小时滚动窗口内按该间隔分桶（默认 15 分钟返回 4 个桶），camera 顶层 `veh/h`、`pcu/h`、`v/c` 是整 1 小时滚动窗口的值；带时间范围时在指定时间段内按该间隔分桶，camera 顶层为范围内最后一个完整间隔的值。15 分钟一整天 96 个桶，30 分钟 48 个，1 小时 24 个；空桶也会返回 0。每个桶包含 `start`、`end`、`duration_s`、`partial`、`total`、`pcu`、`veh/h`、`pcu/h`、`v/c`。`veh/h` / `pcu/h` 按桶的实际 `duration_s` 归一化，首尾不完整桶不会被硬乘。

`counts` 的 `camera_name=radar1` 可查询大华 `lane-flow` 来源 cam（`deviceId=2653` 映射为 `radar1`），匹配到的 camera 对象增加 `laneFlow`：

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

- `lanes` 的键按源数据实际出现的 `laneN` 动态提供（不固定为 `lane1`～`lane4`，不补齐缺失车道）。
- 不带 `start`/`end` 时返回**过去 1 小时滚动窗口**，窗口截至最近一个已结束的 15 分钟整点（如 16:20 返回 15:15–16:15），每 15 分钟更新一次。
- 带 `start`/`end` 时按 `[start,end)` 内每小时分桶，返回覆盖的每个小时（含空小时），`start`/`end` 为与查询范围或整点小时的实际重叠窗口。
- 每车道小时口径：`veh` 为窗口内该车道 `vehicles` 累计车辆数（整数）；`averageSpeed` 按 `vehicles` 加权平均；`averageLength` 为小时总车长 / 总车辆数（设备 `averageLength` 实际为单车长累计值）；`spaceOccupyRatio` 为样本算术平均；`jamStateName` 取出现次数最多状态，平局按 `拥堵` > `未知` > `通畅`。
- 每车道 `pcu` 取自同一窗口该车道全息 `VehicleInOut` 的车辆分类结果（按 `objectId` 去重、分类替换后的 `carType`），使用现有 PCU 系数集加权并四舍五入（`radar1` 使用 Urban Standard / Ave）；未分类或无有效车道车辆不计。无范围查询与 `laneFlow` 一样使用过去 1 小时滚动窗口（截至最近已结束的 15 分钟整点，每 15 分钟刷新）；范围查询按小时桶计算。
- webhook 推送同样携带 `laneFlow`，按 15 分钟窗口刷新；同一 `revision` 下只更新 `laneFlow`/15 分钟指标时接收方应覆盖，不拒绝。

其他已有cam字段继续保留。`revision` 是返回cam在该窗口内的最大事件ID，无匹配事件为0；范围响应不带累计 `baseline`。`window` 回显客户端带时区的边界，`generated_at` 使用UTC。

`GET /api/traffic/events` 默认只读取大华透传的超速（`trafficOverspeed`）和交通事故（`trafficAccident`）事件，车辆缓行不再上报/返回。不带时间参数时统计全部已归档小时；支持 `start`/`end` 时间段、`hour`、`event_time`、`event_type`（`overspeed`/`accident`，`slow` 返回 400）。响应包含 `scope`、`event_type`、`count`、`overspeed`、`accident` 和 `events`；范围查询还包含 `start`、`end`、`window`、`generated_at`，其中 `overspeed`/`accident` 为当前窗口内两类事件的累计数量，`count` 为按 `event_type` 筛选后的 `events` 条数。事件结构同 `/api/traffic/radar-events`。

传 `after`/`limit`/`camera_id` 时为原逐车过线分页兼容模式：返回每辆车的一条已记录过线事件，保留原事件字段和UTC `crossed_at`，并增加同样的 `scope/window/generated_at`。`after` 为上一页的 `next_after`，`limit` 为1–1000；按 `event_id` 升序分页，`has_more` 指示是否还有结果。后续页必须保持相同时间窗口和摄像头条件。无结果返回空数组、原after和has_more=false；重试同一请求不会改写数据。实时事件仍在增长，分开的统计与明细请求不承诺跨请求固定快照。

缺少任一边界、未带时区、空值、非法日期、start不早于end、重复/未知参数均返回400。输入小数秒最多6位，超出返回400，避免解析器静默截断。事件以毫秒记录；更细的输入边界按相同 `[start,end)` 语义匹配已有毫秒事件。

数据范围仅限当前生产事件库：最早记录为北京时间2026-12-01 17:20:40。查询更早时段的0只表示库中没有记录，不代表当时没有车辆。本次不补历史、不联查旧库；旧版与新版推理结果不能直接相加。已停用cam的历史明细仍可能出现在未按camera_id筛选的events结果中，counts按当前配置cam列表返回。

范围查询使用独立只读SQLite连接，不占用实时计数的Python写锁。范围汇总可利用现有 `idx_events_crossed_at` 表达式索引；明细按event_id分页，具体索引由SQLite查询规划器选择。新库启动时使用 `CREATE INDEX IF NOT EXISTS`，保留已存在索引。

`open_preview.bat` 启动的 `realtime_web.py` 同时提供预览、标定和车辆事件接口。所有源都从 `huawei-rtsp.txt` 读取，沿用当前模型。每路摄像头独立跟踪、独立排序。一辆车通过多个摄像头时，每路分别产生事件。

生产服务从仓库 [docker/](../docker/README.md) 构建部署，使用 DeepStream/NvDCF。客户经 gateway 主动 GET 查询，沿用原 Bearer token。

- 公网入口：`https://supervisor-cx5200-v5.tailb2db87.ts.net:10000`
- 内网入口：`https://192.168.1.25:18090`
- 接口：`/api/traffic/cameras`、`/api/traffic/counts`、`/api/traffic/events`
- 请求头：`Authorization: Bearer <原token>`
- 生产计数为 `scope=since_cutover`，`baseline=2026-12-03T02:19:21+00:00`；部署重建不重置基线或事件历史。

以下跟踪与过线说明描述本地预览流程。生产保留现有分类 ROI、2 秒遮挡保留及预测计数开关，实际配置见 `docker/compose.yaml`。


## ROI 与过线规则

每帧使用检测框底边中点作为车辆落地点，计算方式为 `((x1 + x2) / 2, y2)`，随后按实际图像宽高归一化。使用点在多边形内的算法判断落地点是否处于 ROI，边界视作区域内。固定机位下，这个点通常比框中心更接近车辆所在路面位置。

实时事件需要满足全部条件。

1. 同一跟踪 ID 在终点线来车侧至少连续两次观测到落地点位于 ROI 内。离开来车侧 ROI 后重新累计。
2. 相邻观测的间隔最多为 0.5 秒。
3. 落点轨迹穿过用户绘制的有限终点线，交点位于 ROI 内。
4. 穿越方向与箭头规定的线两侧方向一致，且运动向量与箭头向量的点积为正。
5. 车辆从线的一侧超过 3 像素的位置，移动到另一侧超过 3 像素的位置。线旁的 3 像素带用于抑制位置抖动。

同一连续轨迹只记一次。检测框擦到 ROI、车辆逆向通过、跨过终点线延长线均不生成事件。过线之后恰好驶出 ROI 的车辆，只要过线交点有效，仍可生成事件。

ROI 应沿可见路面绘制，覆盖车辆到达终点线之前的一段路程。终点线应放在车身清晰、遮挡少且仍有空间观察过线后落点的位置。车身被遮挡或画面截断时，框底边可能偏离实际接地点，这些场景需要用现场视频核验。

## 最终类别的确定

模型仍输出逐帧类别。跟踪前对 IoU 超过 0.8 的高度重叠框做跨类别去重，保留置信度更高的框，避免同一车辆被不同类别同时计数；预览也使用去重后的框。每路使用独立的 ByteTrack 关联车辆，关联以位置和运动为依据，类别跳变可以继续累计到同一个车辆 ID。

只使用落地点处于 ROI 内、且位于终点线来车侧的检测作为分类证据。每 200 毫秒取权重最高的一次观测，各类别累计权重，最后选择总权重最大的类别。

```text
单帧权重 = 检测置信度² × sqrt(检测框面积 / 图像面积) × 边缘系数
边缘系数 = 0.25（检测框距离任一图像边缘不超过 2 像素），否则为 1
```

时间分桶限制高帧率下重复观测的影响。面积权重增强目标较大时的证据，边缘系数降低截断框的影响。权重完全相同时，采用先累计的类别。类别在几何过线时冻结，之后的类别跳变不改写已生成事件。API 始终返回最可能类别。

该权重是工程初始方案，需要使用每路人工标注的完整过线轨迹评估。验收应分别统计漏计、重复计数、顺序错误和最终类别准确率，并将结果与单帧类别及简单多数投票对照。当前实现测试覆盖规则和接口，尚无人工真值测得的准确率。

## 实时累计数量与 HTTP 推送

`GET /api/traffic/counts` 返回所有配置摄像头的各车型累计过线数量；
`GET /api/traffic/counts?camera_id=<camera_id>` 返回指定摄像头。服务器 HTTPS 入口沿用原 Bearer 鉴权。

统计口径为 `all_time`：从该事件库中第一条过线事件起累计，包含历史事件，不按天清零，服务或跟踪器重启不清零。每辆车按过线时冻结的最终类别计一次。事件及数量在同一个 SQLite 事务中写入，失败时一起回滚。启动时从事件库重建数量缓存，以兼容旧版部署写入的历史事件。

查询 API 与推送共用基础结构；查询 API 的每个 camera 额外包含整数 `pcu`。推送 payload 不带 `pcu`，但包含 `veh/h`、`pcu/h`、`v/c`，这三个字段按过去 1 小时滚动窗口（截至最近已结束 15 分钟整点）每 15 分钟更新；laneFlow 的 veh/pcu 使用同一滚动窗口。下面示例是推送结构（只展示两个类别，实际包含模型全部类别，未出现的类别为 0）：

```json
{
  "type": "vehicle_counts",
  "scope": "all_time",
  "revision": 124,
  "cameras": [
    {
      "camera_id": "example-camera-id",
      "camera_name": "T2751",
      "revision": 124,
      "counting_since": "2026-11-24T08:00:00.000+00:00",
      "updated_at": "2026-11-24T08:00:04.000+00:00",
      "total": 2,
      "veh/h": 480,
      "pcu/h": 540,
      "v/c": 0.318,
      "counts": [
        {"class_id": 8, "class_name": "Private Car", "count": 1},
        {"class_id": 9, "class_name": "Taxi", "count": 1}
      ]
    }
  ]
}
```

`revision` 是所含统计对应的最大事件 ID；每路也有独立的 `revision`。`counting_since` / `updated_at` 为最早 / 最近过线事件时间，无事件时为 `null`，数量与 revision 为 0。`total` 等于各类别数量之和。接口拒绝未知或重复查询参数；不存在的 camera_id 返回 404。

查询 API 的 counts 相机对象还包含整数 `pcu`；推送不包含 `pcu`，但包含 `veh/h`、`pcu/h`、`v/c`。推送中这三个指标按过去 1 小时滚动窗口每 15 分钟更新，其他计数更新逻辑不变。

设置环境变量 `COUNTS_WEBHOOK_URL`（或启动参数 `--counts-webhook-url`）即可启用持续 HTTP POST 推送。可选 `COUNTS_WEBHOOK_TOKEN` 作为接收方的 Bearer token；不要把 token 写入代码、命令行或提交到 Git。HTTPS 接收地址须使用系统信任的有效证书。默认不设置接收地址时不推送。

推送线程每秒检查一次，数量变化后发送所有摄像头的**完整累计快照**；首次启用也发送当前快照。数量未变化且 15 分钟滚动指标未变化时不重复推送；进入新的 15 分钟整点后，即使累计计数未变，也会推送一次更新后的 `veh/h`、`pcu/h`、`v/c` 和 `laneFlow` 滚动窗口指标。推送在独立线程运行，不等待接收方响应即可继续模型推理。已有逐车事件 API 保持原结构。

- 接收方按摄像头保存数量，直接用新快照覆盖，**不能把累计值再次相加**。
- 同一 `revision` 可能因 15 分钟指标更新而重新推送；若核心计数未变，接收方应接受并覆盖 `veh/h`、`pcu/h`、`v/c`，不要仅因 `revision` 相同就拒绝。
- `Idempotency-Key: counts:<请求体 SHA256>` 在同一快照重试时保持一致；接收方应拒绝同一 key 对应不同内容，并忽略旧 revision，防止延迟请求回写旧数量。
- 接收方只有在可靠保存后才返回 2xx。发送端收到 2xx 后持久保存已确认摘要，重启后不会重复发送已确认且未变化的快照。
- 非 2xx、超时或连接失败自动重试，退避最多 30 秒。恢复后发送**最新完整累计值**，可能合并中间多次变化；需要逐车历史时可按 `after`/`limit` 分页消费 `/api/traffic/events` 兼容模式。
- HTTP 重定向不跟随；请求超时后接收方可能已经保存，所以不能承诺网络层恰好一次投递。

本机验证接收脚本：`python scripts/receive_traffic_counts.py --folder output/counts_receiver`，仅监听 `127.0.0.1:18106/api/traffic/counts`。`latest.json` 保存最新快照，`received.jsonl` 保留请求及回执记录；该脚本用于验证，正式交付应配置对方实际接口。

累计数量反映已入库的检测事件。当前已知的摩托车漏报仍会影响数量，这次新增统计和推送没有修改检测、跟踪或过线判定规则。

## 逐车事件接口

其他设备将下面的 `127.0.0.1` 替换为运行预览服务的机器 IP。服务默认使用现有 8000 端口，部署范围为能访问该机器的可信网络。当前 HTTP 服务无身份认证，公网接入需要在网关配置 HTTPS 和访问控制。

### 查询摄像头状态

```http
GET http://127.0.0.1:8000/api/traffic/cameras
```

响应的 `cameras` 数组包含每路的 `camera_id`、`camera_name`、`status`、`last_frame_age_s`、`tracking_resets` 和 `pending_events`。`camera_id` 沿用源和裁剪配置的稳定标识，源列表重排不会改变它。

`tracking_gaps` 统计处理帧接收时间间隔超过 0.5 秒的次数，`last_tracking_gap_s` 为最近一次间隔。短时缺帧与重置分开统计：`tracking_reset_reasons` 按原因累计实际重置次数，`last_reset_reason` 给出最近原因。原因包括 `frame_gap`（超过 2 秒）、`stream_reconnected`、`calibration_changed`、`frame_size_changed` 和 `clock_discontinuity`；服务启动不计为重置。这些运行统计在进程重启后归零。

| status | 含义 |
| --- | --- |
| active | 已处理该路有效标定下的视频帧 |
| needs_calibration | 尚未保存完整 ROI、终点线和方向 |
| waiting_for_frame | 等待首帧 |
| stream_stale | 最后处理帧的接收时间已超过 2 秒 |
| frame_size_mismatch | 当前画面宽高比与标定不匹配 |
| calibration_error | 标定文件读取失败或数据无效 |

### 增量读取车辆过线事件（兼容模式）

```http
GET http://127.0.0.1:8000/api/traffic/events?after=0&limit=100
```

示例响应如下。类别编号与当前模型的 `names` 一致。

```json
{
  "events": [
    {
      "event_id": 101,
      "camera_id": "40b362ef7d99a8085234a33c42b69e702318c280b70eb3821ddfc9f1f58cd0d7",
      "camera_name": "dahua1003240",
      "sequence": 23,
      "crossed_at": "2026-11-24T03:20:12.340+00:00",
      "class_id": 8,
      "class_name": "Private Car"
    }
  ],
  "next_after": 101,
  "has_more": false
}
```

| 字段或参数 | 契约 |
| --- | --- |
| after | 只取 `event_id > after` 的事件，默认 0 |
| limit | 每次返回 1 至 1000 条，默认 100 |
| camera_id | 可选，从摄像头状态接口取得，用于只读取一路 |
| event_id | 全局递增的入库编号，供游标和消费端去重使用 |
| sequence | 同一摄像头按过线时间排列的递增序号 |
| crossed_at | 根据相邻落点插值得到的 UTC 过线时间，采用本机解码收帧时钟 |
| next_after | 下一次请求使用的游标，空结果时保持原游标 |
| has_more | 当前页后仍有事件可读 |

接收方先处理成功当前页，再保存 `next_after`。`has_more=true` 时立即读取下一页，否则可每 0.5 秒轮询一次。重试相同游标会再次返回尚未越过游标的事件，接收方用 `event_id` 去重。更换摄像头筛选条件时，应分别保存游标。

同一摄像头按插值过线时间排序。同一毫秒的事件以内部跟踪 ID 打破平局。通常额外等待约 0.5 秒发布，以处理同帧多车和线旁防抖确认的顺序。如果更早的车辆仍停留在线旁防抖带内，后续事件等待它确认、退回或跟踪失效。`pending_events` 可用于观察等待数量。跨摄像头的 `event_id` 代表入库顺序，各摄像头的网络延迟可能不同。

无效参数返回 HTTP 400，未知摄像头或路径返回 404，事件服务或存储不可用返回 503。错误体统一为 `{"error": "说明"}`。所有接口响应均为 JSON，并禁止缓存。

## 存储与运行边界

事件保存在 `output/traffic_events.sqlite3`，采用事务写入。服务重启后已入库事件和序号继续保留。备份应使用 SQLite 备份机制，或者在服务停止后复制数据库及其 WAL 文件。

两次检测帧的接收时间间隔在 0.5 至 2 秒之间时，保留该路跟踪器和已计数标记；单车过线判定仍要求相邻观测不超过 0.5 秒，禁止跨缺帧推测过线。间隔超过 2 秒、RTSP 重连、画面尺寸变化、标定修改或接收时钟不递增时，该路重新建立跟踪，并记录原因。已确认但待排序发布的事件会在重置时保存。中断期间穿线的车辆仍可能漏计，严重遮挡或 ID 切换可能漏计或重复计数。进程被强制结束时，尚未入库的缓冲事件也可能丢失。

本机收帧时间包含上游缓冲和网络延迟。应先恢复视频连续性，再用人工标注核验顺序和类别。程序保留最新帧以控制延迟，低检测帧率也会导致过线证据不足。

2026-11-24 接入时已有完整标定的摄像头为 `dahua1003240`、`dahua1003241`、`dahua1003246`、`dahua1003294`、`dahua1003295`。`dahua1003242`、`dahua1003243`、`dahua1003252`、`dahua1003292`、`dahua1003293` 需要补齐标定。完整标定通过原有页面保存后自动生效。

模型类别为 `Coach`、`Franchised Bus`、`HGV`、`LGV`、`Light Bus`、`MGV`、`Motorcycle`、`PLB GMB`、`Private Car`、`Taxi`、`Van`、`Container`，编号依次为 0 至 11。

## 验证

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

跟踪隔离的使用依据见 [Ultralytics 跟踪文档](https://docs.ultralytics.com/modes/track/)。代码使用当前虚拟环境已安装的 ByteTrack 实现。
