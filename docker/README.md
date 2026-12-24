# 生产部署

从项目仓库构建镜像，配置、模型和持久化数据都在本目录；运行不依赖宿主机 `/opt/huawei-*`。要求 Docker Compose、NVIDIA 驱动/容器工具及首次构建所需网络。

```text
docker/
  Dockerfile / compose.yaml    构建与服务入口
  Dockerfile.ingest            外部 JSON 推送的接收镜像
  primary.txt / yolo_parser.cpp  检测配置与解析器
  nginx.conf                  网关路由
  .env                        服务器端口、GPU、原计数基线
  config/                     源列表、基础标定、覆盖标定（只读）
  models/                     engine、类别和原始权重（只读）
  private/                    原 TLS 证书、私钥和 token（只读）
  runtime/                    页面编辑的标定
  data/                       当前生产 events.sqlite3、ingest/ 推送落盘
  legacy/                     已停用旧部署的数据归档
```

## 构建与运行

已迁移服务器直接执行：

```sh
cd /home/pzq/projects/huawei/docker
docker compose config --quiet
docker compose build worker ingest
docker compose up -d --wait
docker compose ps
```

首次部署新增的接收服务前，确保落盘目录存在且 UID 10001 可写：

```sh
install -d -o 10001 -g 10001 data/ingest
install -d -o 10001 -g 10001 ../dahua-radar
```

代码已烘焙到镜像；修改源码后需要重新 build/up，单纯 restart 不会加载仓库改动。重建不会重置事件历史、标定或计数起点。

默认保留现有预览端口 18096–18098、网关 18090 和 GPU 3；服务器 `.env` 保留实际网关绑定地址。客户 API 和 token 不变。检测参数、允许预测计数和计数基线均沿用迁移前配置。

预览服务本身不校验 Bearer token，并可访问交通查询路由（含车牌、位置及图片），因此 `PREVIEW_BIND` 默认仅绑定 `127.0.0.1`，通过本机或 SSH 隧道访问。外部 API 必须经过校验 Bearer token 的 nginx 网关。已有 `.env` 中显式设置的 `PREVIEW_BIND=0.0.0.0` 不会随默认值改变；部署前应核对绑定和防火墙。本次源码合并未变更生产 `.env` 或运行服务，未核验生产端口的外部可达性。

新克隆仓库时需从安全的项目备份恢复 `.env`、config/models/private/runtime/data；这些私有配置和大文件不进入 Git。只有代码克隆不包含业务状态。不要将真实 token、私钥或 RTSP 凭据提交仓库。

## 2653 车型分类替换

`classifier` 服务与 `worker` 使用同一镜像，无对外端口，只读挂载 `models` 与 `dahua-radar`，向共享 `data/radar_classification/` 追加紧凑分类索引 `holo-classification-YYYY-MM-DD-HH.jsonl`。它 tail 当前小时全息文件，用同一 `best.pt` 在 CPU 上推理 2653 辅流并按手册状态机输出替换结果（`confirmed`/`inherited`）；`provisional`/`unknown` 不替换。

`worker` 的 `GET /api/traffic/holo-objects` 读取该索引：命中的对象 `carType` 变为分类车型名，并附带 `originalCarType` 原值；未命中或未校准的对象保持原始 27 字段与数值 `carType`。原始 `dahua-radar/` 全息文件只读不改；分类索引仅保存替换条目，避免复制整份大文件。`classifier` 健康检查看 `/data/radar_classification/status.json` 的更新时间；没有实时雷达数据时服务保持运行但不产生替换记录。

回滚：`cd docker && docker compose stop classifier`，恢复旧 `HUAWEI_IMAGE` 后仅重建 worker（`docker compose up -d --no-deps worker`）并 reload gateway；如需清除本次索引，核对后移走 `data/radar_classification/`。

## 接收外部推送

网关在 `https://supervisor-cx5200-v5.tailb2db87.ts.net:10000/api/traffic/ingest` 接收 JSON POST，与客户查询 API 共用 10000 端口和 Bearer token，只允许 POST：

```text
POST /api/traffic/ingest
Authorization: Bearer <现有访问凭证>
Content-Type: application/json
Idempotency-Key: <可选，重试时复用>
```

请求体上限 10 MiB，必须是合法 JSON；网关按 Bearer token 限速 20 r/s、burst 40、并发 20，超过返回 429。首次接收返回 201，并将解析后的 JSON 追加到 `data/ingest/YYYY-MM-DD.jsonl`（空白和键顺序可能变化），每行包含 `received_at`、`remote_addr`、`idempotency_key`、`sha256` 和 `payload`。带同一 `Idempotency-Key` 的重试返回 200 且不重复写入；同一 key 换 payload 返回 409。进程崩溃或磁盘异常窗口内仍可能重复，消费端应按 `Idempotency-Key` 去重。

该路由只负责接收和落盘，尚未定义业务校验或入库；接入方字段确认后，再补充 `ingest_push.py` 或下游消费程序。接收容器只监听 Docker 网络，只挂载 `data/ingest` 和项目根目录 `dahua-radar/`，不发布宿主机端口，外部只能经网关鉴权后访问。`remote_addr` 是网关看到的直连地址，公网经 Funnel 时不是原始公网 IP。推送与查询共用 token 意味着推送方也能查询数据；如需隔离，在 `private/token.conf` 增加独立 token 并单独交付。`data/ingest/`、`dahua-radar/` 与幂等标记不会自动清理，需按实际数据量配置轮转、归档和备份。

### 大华事件透传（DHNSS）

消息体顶层 `"source": "DHNSS"` 时按 [大华事件透传接口文档](../大华事件透传接口文档-接收方-V4.md) 接收，写入项目根目录 `dahua-radar/`（容器内挂载为 `/dahua-radar`）：

```text
dahua-radar/
  YYYY-MM-DD/raw-events-YYYY-MM-DD-HH.jsonl    告警事件：每小时一个文件，每条事件一行，保留原信封与 event 字段
  YYYY-MM-DD/holo-events-YYYY-MM-DD-HH.jsonl   全息 VehicleInOut 目标流：每小时一个文件，每帧一行
  YYYY-MM-DD/raw-events-YYYY-MM-DD.jsonl       旧整日文件（保留不删，可用 scripts/split_dahua_hourly.py 幂等拆分）
  images/YYYY-MM-DD/<sha256>.jpg               imageBase64 解码后的 JPEG
  .seen/YYYY-MM-DD/<sha256>.json               按整条消息 sha256 去重（按事件日期分类）
  .seen/YYYY-MM-DD.zip                         过期日期的去重标记归档（zip 内保留日期目录）
```

- 顶层 `"type": "holo"`（`name="VehicleInOut"`）的全息帧按 [大华全息数据结构化透传接口文档](../大华全息数据结构化透传接口文档-V1.md) 接收，写入 `holo-events-YYYY-MM-DD-HH.jsonl`，不再写入 `raw-events-*.jsonl`；告警事件继续写 `raw-events-*.jsonl`。
- 全息帧按顶层 `eventTime`（设备采集时间）选择日期/小时目录，缺失或非法时回退 `receivedAt`；保留原信封、`objects`、`stats` 等全部字段，不附带图片。
- 2026-12-17 08:51 之前已混入 `raw-events-*.jsonl` 的历史全息帧保留原文件不自动迁移；之后新帧只写 `holo-events-*.jsonl`。
- 每条 JSONL 记录移除 `imageBase64`，增加 `imageFile`（相对 `dahua-radar/` 的图片路径，无图为空）、`sha256`、`received_at`、`remote_addr`、`idempotency_key`，其余字段按原消息保留。
- `eventName="交通流量统计"` 的事件额外写入顶层 `trafficFlow`（`eventTime` + 源数据实际出现的 `laneN` 列表，车道数量按源数据动态生成，从 `event.flowStates` 提取 14 个精简字段），见 V4 文档 4.5.1。
- 小时文件和图片日期目录优先取 `event.eventTime`（全息帧取顶层 `eventTime`），缺失或非法时用 `receivedAt`，都无效时用服务器 UTC 时间；时间戳兼容 `YYYY-MM-DD` 和 `YYYY/MM/DD`。晚到事件直接追加到对应过去小时文件。
- 10 MiB 请求体上限约对应 7.5 MB 的 JPEG 图片（Base64 会膨胀约 4/3）。
- 同一消息 sha256 重试返回 200 `duplicate=true` 且不重复写入；`imageBase64` 解码失败或类型异常仍接收，保留原 `imageBase64` 并写 `imageError`（`invalid_base64` / `invalid_image_type`）。
- 进程在 JSONL 与 `.seen` 之间崩溃时重试可能多写一行，消费端可按 `sha256` 去重。
- 为防止上游重放历史积压写满磁盘，ingest 在写盘前按事件时间过滤 DHNSS：`event_datetime` 早于当前香港时间 `DHNSS_MAX_EVENT_AGE_S`（默认 300 秒，compose 可配）的消息直接返回 `200 {"accepted":true,"ignored":true,"reason":"stale_event_time"}`，不写 raw/holo JSONL、不落图片、不写 `.seen` 或 idempotency key；当前时间消息正常 201 落盘。设为 `0` 可关闭过滤。
- 非 DHNSS 消息仍写入 `docker/data/ingest/YYYY-MM-DD.jsonl`。

### 车道车流量查询

```text
GET https://supervisor-cx5200-v5.tailb2db87.ts.net:10000/api/traffic/lane-flow
Authorization: Bearer <现有访问凭证>
```

查询参数（最多一个值，未知参数返回 400）：

- `hour=YYYY-MM-DD-HH`：读取 `dahua-radar/YYYY-MM-DD/raw-events-YYYY-MM-DD-HH.jsonl`；省略时若提供 `event_time` 则由其推导小时文件。
- `start` / `end`：成对提供带时区的 ISO 8601，按 `[start,end)` 跨小时查询并按事件时间排序；不能与 `hour`/`event_time` 混用。
- `lane=<正整数>`：可选，只返回指定车道；省略返回源数据实际出现的 `laneN` 键（不固定为 1～4）。
- `event_time=YYYY-MM-DD HH:MM:SS`：可选，按事件时间精确过滤，兼容 `/` 与 `-`。

响应示例：

```json
{
  "hour": "2026-12-16-15",
  "lane": 2,
  "event_time": null,
  "count": 1,
  "events": [{
    "eventTime": "2026/12/16 15:56:55",
    "deviceId": "2653",
    "channel": 0,
    "trafficFlow": {
      "eventTime": "2026/12/16 15:56:55",
      "lane2": [{
        "vehicles": 3, "averageSpeed": 44.28, "averageLength": 22.0,
        "timeOccupyRatio": 4.503333, "spaceOccupyRatio": 0.0,
        "spaceHeadway": 119.8389, "timeHeadway": 9.743,
        "density": 0.0, "jamStateName": "通畅"
      }]
    }
  }]
}
```

每个车道元素固定只返回 9 个字段：`vehicles`、`averageSpeed`、`averageLength`、`timeOccupyRatio`、`spaceOccupyRatio`、`spaceHeadway`、`timeHeadway`、`density`、`jamStateName`；`trafficFlow` 中的 `laneN` 数量按源数据动态提供，不补齐缺失车道。查询按行流式读取小时 JSONL；小时文件不存在返回 `count=0`。按时间段查询时响应为 `{"start","end","lane","count","events":[...]}`，单小时查询仍返回 `hour`/`event_time` 结构。

### 车辆超速/交通事故事件查询

```text
GET https://supervisor-cx5200-v5.tailb2db87.ts.net:10000/api/traffic/events
GET https://supervisor-cx5200-v5.tailb2db87.ts.net:10000/api/traffic/radar-events
Authorization: Bearer <现有访问凭证>
```

`/api/traffic/events` 默认返回超速、交通事故事件（不返回车辆缓行），并给出当前统计窗口的 `overspeed`、`accident` 累计数量；不带时间参数为全部已归档小时，支持成对 `start`/`end` 返回指定时间段累计数值，也支持 `hour`、`event_time`、`event_type`（仅 `overspeed`/`accident`，`slow` 返回 400）。传 `after`/`limit`/`camera_id` 时保留原逐车过线分页兼容模式。

`/api/traffic/radar-events` 查询参数（最多一个值，未知参数返回 400）：

- `hour=YYYY-MM-DD-HH`：读取 `dahua-radar/YYYY-MM-DD/raw-events-YYYY-MM-DD-HH.jsonl`；省略时若提供 `event_time` 则由其推导。
- `start` / `end`：成对提供带时区的 ISO 8601，按 `[start,end)` 跨小时查询并按事件时间排序；不能与 `hour`/`event_time` 混用。
- `event_type`：可选，`overspeed`（超速）、`accident`（交通事故）；也接受 `trafficOverspeed`、`trafficAccident`、`0x106`、`0x16` 或中文名；省略返回两类全部，车辆缓行 `slow` 已取消并返回 400。
- `event_time=YYYY-MM-DD HH:MM:SS`：可选精确过滤，兼容 `/` 与 `-`。响应包含当前窗口的 `overspeed`、`accident` 累计数量。

每条事件只返回 `eventName`、`eventTypeString`、`event` 对象和 `imageUrl`；`event` 固定包含 27 个字段：

```text
eventType, eventName, plateNumber, plateType, plateColor, vehicleColor, vehicleType,
vehicleSize, vehicleLogo, boundingLeft, boundingTop, boundingRight, boundingBottom,
centerX, centerY, bboxSource, speed, drivingDirection, gpsLongitude, gpsLatitude,
gpsAltitude, gpsSpeed, gpsBearing, lane, illegalPlace, eventTime, receiveTime
```

响应结构为 `{"hour","event_type","event_time","count","overspeed","accident","events":[...]}`；小时文件不存在返回 `count=0`。按时间段查询时响应为 `{"start","end","event_type","count","overspeed","accident","events":[...]}`。

事件带图片时 `imageUrl` 为相对路径，例如 `/api/traffic/radar-events/image?hour=2026-12-16-16&sha256=<消息sha256>`；无图为空字符串。请求该地址（同一 Bearer token）返回已画红色检测框的 JPEG：

```text
GET /api/traffic/radar-events/image?hour=2026-12-16-16&sha256=<sha256>
Authorization: Bearer <现有访问凭证>
```

图片优先从 `dahua-radar/images/` 读取，否则从对应日期归档 zip 读取；BBox 按有效画面区域（排除顶部 56px OSD 时间戳条）从 0–8192 归一化坐标映射。参数错误 400，事件或图片不存在 404。

### 全息车辆目标查询（VehicleInOut）

```text
GET https://supervisor-cx5200-v5.tailb2db87.ts.net:10000/api/traffic/holo-objects
Authorization: Bearer <现有访问凭证>
```

- 查询参数与 `radar-events` 一致：`hour=YYYY-MM-DD-HH`，或成对 `start`/`end`（带时区 ISO 8601，`[start,end)`），或 `event_time=YYYY-MM-DD HH:MM:SS`（兼容 `/`）。
- 读取 `dahua-radar/YYYY-MM-DD/holo-events-YYYY-MM-DD-HH.jsonl`，按顶层 `eventTime` 过滤/排序；响应结构为 `{"hour","event_time","count","events"}`，范围查询为 `{"start","end","count","events"}`；`count` 为帧数，单小时文件不存在返回 `count=0`。
- 每帧固定返回 `eventTime`、`deviceId`、`channel`、`objects`；每个 `objects` 元素固定 27 个字段：
  `objectId`、`speed`、`objectType`、`subObject`、`lane`、`roadwayNumber`、`sensorType`、`fusionId`、`radarId`、`drivingDirections`、`plateNumber`、`plateColor`、`carColor`、`longitude`、`latitude`、`carType`、`virtualCoilDirection`、`distanceToStop`、`carX`、`carY`、`carAngle`、`objectInVideoLane`、`direction`、`speedX`、`speedY`、`headingAngle`、`bbox`（`left/top/right/bottom`）。
- 不返回 `stats` 等其他顶层字段；全息流约 300ms/帧、单小时数据量很大且未分页，建议按秒或短时间段查询。

`/api/traffic/lane-flow`、`/api/traffic/radar-events` 和 `/api/traffic/holo-objects` 均与 `cameras/events/counts` 一起由 worker 现有 API 进程提供，worker 只读挂载 `dahua-radar/`；ingest 只负责 `/api/traffic/ingest` 接收、落盘和图片打包。`/api/traffic/counts` 不传 `start`/`end` 时 `pcu`、`veh/h`、`pcu/h`、`v/c` 以及 `camera_name=radar1` 的 `laneFlow` 每车道 `veh`/`pcu` 都按过去 1 小时滚动窗口（每 15 分钟更新，截至最近已结束的 15 分钟整点）计算并随计数 webhook 推送；`total`/`counts` 仍为累计快照。`radar1`（lane-flow `deviceId=2653`）的 `laneFlow` 还包含 `averageSpeed`、`averageLength`、`spaceOccupyRatio`、`jamStateName`，`pcu` 取同窗口全息车辆分类结果按现有 PCU 规则计算；显式 `start`/`end` 范围查询按查询窗口/间隔计算。

### 图片自动打包

ingest 容器启动后后台线程每 5 秒扫描 `dahua-radar/images/` 下所有 `YYYY-MM-DD` 日期目录（不限定某一天，新日期目录自动发现），每个日期每满 100 张 `.jpg` 自动生成 `dahua-radar/archives/YYYY-MM-DD-NN.zip`（`NN` 从 `01` 递增，按文件修改时间排序）。打包并写入状态后删除这批原图；图片保存在对应 zip 根目录下（同名文件），因此 `imageFile` 的原路径不再存在。打包状态记录在 `dahua-radar/archives/.state/YYYY-MM-DD.json`，重启或状态丢失时从已有 zip 内容续号并清理已入包原图，不重复打包。无需手动启动，容器启动即处理已有图片。

## 状态与备份

标定优先级：runtime/camera_regions.json → config/calibration_overrides.json → config/calibration_base.json。源列表为 config/sources.txt。模型适用环境见 models/README.md。

数据库运行中使用 SQLite backup API 创建一致性快照；不要仅复制正在写入的主文件。停服务前后的迁移和恢复证据见项目 `logs/repo_deploy_20261203/`。日常停止用 `docker compose stop`；不要删除 data/runtime/private。

迁移验收要求：容器健康、摄像头身份/顺序不变、历史事件和计数基线保留、未授权 401、原 token 请求成功、三路预览端口正常，且所有宿主挂载解析后都在项目目录内。确认这些通过后，项目相关两个旧 /opt 目录才不再是运行依赖；其他服务的 /opt 内容不在本次范围内。

## 故障恢复

优先恢复上一个已验证镜像并继续使用当前 data/runtime，避免丢弃新事件。旧 GPU3 容器已按用户要求保持停止，不得自动重新拉起。优先使用仓库镜像和当前数据恢复；只有重新获得授权并确认数据库时间线后，才考虑旧部署回退。迁移前快照不能覆盖新产生的数据。具体备份和实际回退记录见本次日志。

参考结构：[VideoInspector deploy](/home/pzq/projects/VideoInspector/deploy)。Compose 相对路径按 [Docker 官方规则](https://docs.docker.com/reference/compose-file/container-spec/) 解析；数据库快照使用 [SQLite backup API](https://docs.python.org/3/library/sqlite3.html#sqlite3.Connection.backup)。
