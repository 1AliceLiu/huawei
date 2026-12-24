# Huawei 车流检测与计数

香港路侧 RTSP 车辆的检测、分类、跟踪和过线计数系统。当前生产使用 **DeepStream 9 + TensorRT + NvDCF**，接入 **14 路摄像头**，输出 **12 类车型**的过线事件和累计计数，事件写入 SQLite，通过 HTTPS API 和实时预览对外提供。

- 生产构建、部署和运维：[docker/README.md](docker/README.md)
- 车辆 API 文档：[docs/traffic_api.md](docs/traffic_api.md)
- 训练、数据集和历史实验：`dataset/`、`runs/`、`experiments/`、`auto_check_dataset/`、`scripts/`

## 1. 当前生产概览

| 项目 | 当前值 |
| --- | --- |
| Compose 项目 | `huawei-production` |
| Compose 文件 | `/home/pzq/projects/huawei/docker/compose.yaml` |
| Worker 容器 | `huawei-production-worker-1` |
| Worker 镜像 | `huawei-traffic:range-20261203` |
| Gateway 容器 | `huawei-production-gateway-1`（nginx） |
| GPU | GPU 3 |
| 摄像头 | 14 路 RTSP |
| 检测模型 | `best_b10.engine`（TensorRT，输入 640，最大 batch 10，12 类） |
| 跟踪器 | NvDCF |
| 预览端口 | `18096`、`18097`、`18098` |
| 客户 API | `https://192.168.1.25:18090/api/traffic/...`，Bearer token |
| 事件数据库 | `/home/pzq/projects/huawei/docker/data/events.sqlite3` |
| 计数基线 | `2026-12-03T02:19:21+00:00`（`COUNTING_SINCE`） |
| 计数推送 | 当前 worker 自身不启动 webhook 推送；客户可通过 API 拉取，或另配推送进程 |

当前 `huawei-production-worker-1` 由 `docker/compose.yaml` 启动，运行的是镜像内烘焙的 `deepstream_worker.py`。生产代码没有通过宿主机目录挂载进容器；修改仓库源码后必须重新构建镜像并更新容器。

## 2. 完整推理链路

```text
14 路 RTSP
  │
  ▼
nvurisrcbin（NVDEC 硬件解码、TCP RTP、断流重连）
  │
  ▼
nvvideoconvert → capsfilter（RGBA / NVMM）
  │
  ▼
nvstreammux（1920×1080，batch=10，live-source）
  │
  ▼
nvinfer（TensorRT best_b10.engine，YOLO，输出 300×6）
  │
  ▼
nvtracker（NvDCF，原生 track ID，tracker.yml）
  │
  ▼
tracker src pad probe
  ├─ 读取 NvDsFrameMeta / NvDsObjectMeta / Tensor 输出
  ├─ 校验 300×6、有限值、类别 0–11、框坐标
  ├─ WeakContinuation：低置信度补充、遮挡保持、身份恢复、预测过线
  ├─ NativeTracker：把 NvDCF ID 交给现有 TrafficCamera
  └─ TrafficCamera
       ├─ 跨类别 NMS（IoU > 0.8 去重）
       ├─ 标定检查、ROI/计数线/方向检查
       ├─ LineCounter 或 MultiLineCounter
       ├─ ClassVote：逐 track 类别投票
       └─ 0.5 s 水位线后发布事件
  │
  ▼
EventStore（SQLite WAL）
  ├─ events：逐车过线事件
  └─ vehicle_counts：按摄像头/类别的累计计数
  │
  ▼
HTTP：/api/traffic/cameras、/counts、/events
MJPEG：/、/stream/<i>、/snapshot/<i>
Gateway：nginx TLS + Bearer 鉴权
```

### 2.1 各阶段说明

| 阶段 | 实现 | 代码位置 |
| --- | --- | --- |
| RTSP 接入、解码、复用 | `nvurisrcbin` + `nvvideoconvert` + `nvstreammux` | `deepstream_worker.py` |
| 目标检测 | `nvinfer` + TensorRT engine + 自定义 YOLO parser | `docker/primary.txt`、`docker/yolo_parser.cpp`、`docker/models/best_b10.engine` |
| 多目标跟踪 | `nvtracker` NvDCF，`checkClassMatch=0` | `docker/Dockerfile` 生成的 `tracker.yml`、`deepstream_adapter.py` |
| 低置信度/遮挡续跟 | `WeakContinuation`，2 秒遮挡保持，可选预测过线 | `deepstream_weak.py` |
| 单摄像头状态、计数 | `TrafficCamera`、`LineCounter`、`MultiLineCounter`、`ClassVote` | `traffic_api.py`、`traffic_count.py` |
| 事件持久化 | SQLite WAL，`events` + `vehicle_counts` | `traffic_api.py` |
| HTTP API | `/api/traffic/cameras`、`/counts`、`/events` | `traffic_api.py` |
| MJPEG 预览 | 主页、分组预览端口、单路流、快照 | `realtime_web.py` |
| 网关 | nginx TLS、Bearer token、仅允许 GET API | `docker/nginx.conf`、`docker/private/` |
| 阶段耗时 | `[timing]` 日志 | `stage_timing.py` |

### 2.2 关键检测与跟踪参数

- TensorRT engine：`/app/models/best_b10.engine`，输入 640，FP16，最大 batch 10，12 类。
- 检测输出：`output0`，300×6（`x1,y1,x2,y2,confidence,class_id`），自定义 `libyolo_parser.so` 解析。
- 预处理：`net-scale-factor=1/255`、RGB、`maintain-aspect-ratio=1`、`symmetric-padding=1`。
- 检测阈值：`pre-cluster-threshold=0.1`。
- 跟踪器：NvDCF，tracker 输入 640×384，`checkClassMatch=0`，允许类别跳变继续跟踪。
- 生产 worker 使用 `NativeTracker` 适配 NvDCF 原生 ID；代码中的 ByteTrack 路径不用于当前 DeepStream 生产链路。

## 3. 生产代码文件存放在哪

生产镜像由 `docker/Dockerfile` 从仓库根目录构建，代码在镜像内 `/app`。容器运行时只挂载配置、运行时标定、数据和模型，**不挂载 Python 源码**。

| 用途 | 仓库源文件 | 容器内路径 |
| --- | --- | --- |
| Worker 入口、DeepStream pipeline | `deepstream_worker.py` | `/app/deepstream_worker.py` |
| NvDCF 适配、源时钟 | `deepstream_adapter.py` | `/app/deepstream_adapter.py` |
| 低置信度/遮挡续跟 | `deepstream_weak.py` | `/app/deepstream_weak.py` |
| 跟踪、标定、计数、事件存储、API | `traffic_api.py` | `/app/traffic_api.py` |
| 过线计数、类别投票、多线计数 | `traffic_count.py` | `/app/traffic_count.py` |
| MJPEG 预览、标定页面、HTTP 服务 | `realtime_web.py` | `/app/realtime_web.py` |
| 标定校验、存储、camera key | `region_calibration.py` | `/app/region_calibration.py` |
| 阶段耗时统计 | `stage_timing.py` | `/app/stage_timing.py` |
| 计数 webhook 发送（当前未启用） | `traffic_push.py` | `/app/traffic_push.py` |
| 录制工具（当前 worker 未启用） | `record_traffic.py`、`video_recorder.py` | `/app/...` |
| 前端标定页面 | `web/` | `/app/web/` |
| TensorRT 检测配置 | `docker/primary.txt` | `/app/deploy/deepstream/primary.txt` |
| YOLO 自定义 parser | `docker/yolo_parser.cpp` | 编译为 `/app/deploy/deepstream/libyolo_parser.so` |
| 生产镜像构建 | `docker/Dockerfile` | — |
| Compose 服务定义 | `docker/compose.yaml` | — |
| Gateway 配置 | `docker/nginx.conf`、`docker/private/` | `/etc/nginx/huawei/...` |

验证运行代码与仓库是否一致：

```sh
sha256sum deepstream_worker.py traffic_api.py traffic_count.py realtime_web.py
docker exec huawei-production-worker-1 \
  sha256sum /app/deepstream_worker.py /app/traffic_api.py \
            /app/traffic_count.py /app/realtime_web.py
```

代码已经烘焙进镜像：**修改源码后只执行 `docker compose restart` 不会生效，必须重新 build 并更新 worker。**

## 4. 当前生产容器

| 容器 | 角色 | 镜像 | 端口 |
| --- | --- | --- | --- |
| `huawei-production-worker-1` | DeepStream 推理、计数、API、预览 | `huawei-traffic:range-20261203` | `0.0.0.0:18096→8000`、`127.0.0.1:18097→8001`、`127.0.0.1:18098→8002` |
| `huawei-production-gateway-1` | HTTPS 网关、Bearer 鉴权 | `nginx@sha256:5878...` | `192.168.1.25:18090→8443` |

Gateway 的上游是 Compose 网络内的 `worker:8000`，不是旧的 `/opt/huawei-traffic`，也不是 shadow 容器。

旧容器已停止，不属于当前生产链路：

- `huawei-traffic-worker-1`：旧生产 worker，镜像 `huawei-traffic:20261124`。
- `huawei-traffic-gateway-1`：旧 gateway。
- `huawei-deepstream-shadow-deepstream-worker-1`：旧 GPU3 shadow 验证容器。
- `huawei-deepstream-shadow-compare-1`：旧对比采样容器。

## 5. 生产数据存放在哪

所有生产状态都在仓库 `docker/` 目录下，以 bind mount 方式挂载；不在镜像内，也不在 `/opt/huawei-traffic`。下表路径以仓库根目录 `/home/pzq/projects/huawei` 为基准，例如 `docker/data/events.sqlite3` 的绝对路径是 `/home/pzq/projects/huawei/docker/data/events.sqlite3`。

| 数据 | 宿主机路径 | 容器内路径 | 说明 |
| --- | --- | --- | --- |
| 事件/计数数据库 | `docker/data/events.sqlite3` | `/data/events.sqlite3` | 当前生产库，SQLite WAL |
| 数据库 WAL | `docker/data/events.sqlite3-wal` | `/data/events.sqlite3-wal` | 运行中持续写入 |
| 数据库 SHM | `docker/data/events.sqlite3-shm` | `/data/events.sqlite3-shm` | SQLite 共享内存 |
| 运行时标定 | `docker/runtime/camera_regions.json` | `/runtime/camera_regions.json` | 页面编辑后写入，优先级最高 |
| 源列表 | `docker/config/sources.txt` | `/config/sources.txt` | 14 路 RTSP |
| 基础标定 | `docker/config/calibration_base.json` | `/config/calibration_base.json` | 只读 |
| 覆盖标定 | `docker/config/calibration_overrides.json` | `/config/calibration_overrides.json` | 只读，优先级低于 runtime |
| 模型 | `docker/models/` | `/app/models/` | engine、`best.pt`、`classes.json`，只读 |
| TLS/token | `docker/private/` | `/etc/nginx/huawei/private/` | gateway 使用，只读 |
| 旧数据归档 | `docker/legacy/` | — | 已停用旧部署的数据库，不是当前生产库 |

当前库持续写入，事件数和文件大小会变化。核对命令：

```sh
sqlite3 -readonly /home/pzq/projects/huawei/docker/data/events.sqlite3 \
  "select count(*), min(json_extract(payload,'$.crossed_at')),
          max(json_extract(payload,'$.crossed_at')) from events;"
```

这些目录在 `docker/.gitignore` 中被排除，**不在 Git 仓库中**。新克隆代码只有程序，不包含生产数据库、配置、模型、证书和 token；部署新机器必须从安全备份恢复这些状态。

数据库正在运行时不要只复制主文件。推荐使用 SQLite backup API：

```sh
sqlite3 /home/pzq/projects/huawei/docker/data/events.sqlite3 \
  ".backup /safe/path/events_backup.sqlite3"
```

或停止 worker 后，连同 `events.sqlite3`、`events.sqlite3-wal`、`events.sqlite3-shm` 一起复制。

## 6. 当前摄像头与算法

14 路摄像头共用同一套基础算法：

- **检测**：TensorRT YOLO，`best_b10.engine`，640 输入，12 类，输出 300×6。
- **跟踪**：NvDCF 原生 ID，类别不参与关联（`checkClassMatch=0`）。
- **过线**：检测框底边中点归一化后，在 ROI 内按有方向的有限计数线判断；来车侧 ROI 内至少 2 次有效观测、相邻观测间隔 ≤0.5 秒，线旁 3 px 死区抑制抖动。
- **类别**：同一 track 在计数线来车侧和 ROI 内累计类别证据；每 200 ms 取最强观测，权重为 `confidence² × sqrt(框面积/图像面积) × 边缘系数`；过线时冻结类别。
- **遮挡续跟**：`WeakContinuation` 保持 2 秒，支持低置信度检测补充、身份恢复和预测过线（`--allow-predicted-crossing`）。
- **去重**：跨类别 NMS IoU > 0.8；过线事件按 0.5 秒/0.005 归一化距离去重。
- **重置**：首帧、标定变化、画面尺寸变化、RTSP 重连、PTS 时钟跳变、超过 2 秒缺帧时重建跟踪；0.5–2 秒短缺口保留身份。

### 6.1 每路配置

| # | camera_name | 计数器 | 计数线 | class_roi | 标定来源 |
| --- | --- | --- | --- | --- | --- |
| 0 | 256 | `LineCounter` | 1 | 无 | base |
| 1 | 258 | `LineCounter` | 1 | 4 点 | override |
| 2 | dahua1003293 | `LineCounter` | 1 | 无 | runtime |
| 3 | 254 | `LineCounter` | 1 | 无 | override |
| 4 | 253 | `LineCounter` | 1 | 无 | base |
| 5 | 251 | `LineCounter` | 1 | 无 | base |
| 6 | dahua1003243 | `LineCounter` | 1 | 无 | override |
| 7 | dahua1003241 | `LineCounter` | 1 | 无 | override |
| 8 | 245 | `LineCounter` | 1 | 5 点 | runtime |
| 9 | 13 | `LineCounter` | 1 | 无 | override |
| 10 | 3151 | `MultiLineCounter` | 2 | 无 | override |
| 11 | 3150 | `MultiLineCounter` | 2 | 无 | override |
| 12 | 3149 | `MultiLineCounter` | 2 | 无 | override |
| 13 | 2756 | `MultiLineCounter` | 2 | 无 | override |

说明：

- `LineCounter`：单条有方向计数线。
- `MultiLineCounter`：多条线/方向分别计数，同一 track 只计一次；当前 3151、3150、3149、2756 为双线。
- `class_roi`：类别投票专用多边形；存在时优先使用 `class_roi` 内的类别证据，没有正票时回退到计数 ROI。
- 3151、3150、3149、2756 的 RTSP 路径末尾分别是 `13214`、`13163`、`13162`、`13292`，显示名由 `deepstream_worker.py` 的 `CAMERA_NAMES` 映射。
- 摄像头运行状态会变化，以 `GET /api/traffic/cameras` 的 `status` 为准；`waiting_for_frame`、`stream_stale` 表示当前没有有效画面，不代表算法配置改变。

## 7. 模型与类别

生产模型文件：

```text
docker/models/best_b10.engine    TensorRT engine（当前生产）
docker/models/best.pt            原始权重
docker/models/classes.json       类别 id → 名称
docker/models/manifest.json      文件哈希/大小
```

12 个类别：

| id | 类别 | id | 类别 |
| ---: | --- | ---: | --- |
| 0 | Coach | 6 | Motorcycle |
| 1 | Franchised Bus | 7 | PLB GMB |
| 2 | HGV | 8 | Private Car |
| 3 | LGV | 9 | Taxi |
| 4 | Light Bus | 10 | Van |
| 5 | MGV | 11 | Container |

当弱观测/预测事件没有有效类别票时，事件可能使用 `class_id=-1`、`class_name="Unknown"`。

engine 与运行环境绑定：当前为 NVIDIA L20、DeepStream 9、TensorRT 10，输入 640、最大 batch 10。更换 GPU 或 TensorRT 版本时，需要从 `best.pt` 重新导出并验证，不能直接复用 engine。

历史 8 类合并实验（`scripts/remap_batch12_merge8.py`）不是当前生产模型；当前生产仍使用上述 12 类。

## 8. API 与预览

客户 API 经 gateway：

```text
https://192.168.1.25:18090/api/traffic/cameras
https://192.168.1.25:18090/api/traffic/counts
https://192.168.1.25:18090/api/traffic/events
```

- 未授权返回 401；只允许 GET。
- `/counts` 支持 `camera_id`、`camera_name`（如 `T2751`、`radar1`），以及成对的 `start`/`end`（ISO 8601，带时区，左闭右开）；`radar1` 返回 lane-flow 每车道小时统计 `laneFlow`（含每车道 `veh`/`pcu`，`pcu` 取同窗口全息车辆分类按现有 PCU 规则计算）。
- 北京时间 12月1日到12月2日：

```text
start=2026-12-01T00:00:00+08:00
end=2026-12-03T00:00:00+08:00
```

- `/events` 额外支持 `after`、`limit`（1–1000）分页。
- 完整字段和错误码见 [docs/traffic_api.md](docs/traffic_api.md)。

实时预览：

```text
http://192.168.1.25:18096/
```

主页会按 7 路一组加载 `18097`、`18098` 的视频流。`18097/18098` 只绑定 `127.0.0.1`，从外部电脑直接打开 `192.168.1.25:18096` 时页面能加载但画面可能空白；远程查看请使用 SSH 端口转发：

```sh
ssh -N -L 18096:127.0.0.1:18096 \
       -L 18097:127.0.0.1:18097 \
       -L 18098:127.0.0.1:18098 \
       root@192.168.1.25
```

然后本机打开 `http://127.0.0.1:18096/`。单路也可直接访问 `http://192.168.1.25:18096/stream/<0-13>`。

当前生产 worker 没有启动 `traffic_push.py` 的 webhook 推送；需要推送时应通过单独的推送进程或后续配置启用，不要假设 `/counts` 会自动 POST 给客户。

## 9. 构建、部署与恢复

```sh
cd /home/pzq/projects/huawei/docker
docker compose config --quiet
docker compose build worker
docker compose up -d --wait
docker compose ps
```

注意：

- 代码在镜像内，修改源码后必须重新 build；`restart` 不会加载仓库改动。
- 当前生产镜像由 `docker/.env` 的 `HUAWEI_IMAGE=huawei-traffic:range-20261203` 指定。
- 重建镜像不会重置 `data/`、`runtime/`、`config/`、`models/`、`private/`。
- 重建前先备份 `data/events.sqlite3` 和 `runtime/camera_regions.json`。
- 回滚优先使用上一个已验证镜像，并继续使用当前 data/runtime，避免丢失新事件。
- 不要删除 `data/`、`runtime/`、`private/`；不要用旧 `/opt/huawei-traffic/data` 覆盖当前库。
- 旧的 GPU3 shadow 容器按用户要求保持停止，不要自动拉起。

更详细的部署、备份和回滚步骤见 [docker/README.md](docker/README.md)。

## 10. 仓库目录

| 目录/文件 | 用途 |
| --- | --- |
| `deepstream_worker.py` | 当前生产 worker 入口和 DeepStream pipeline |
| `deepstream_adapter.py` | NvDCF 原生 ID 适配、PTS 源时钟 |
| `deepstream_weak.py` | 遮挡保持、弱检测续跟、预测过线 |
| `traffic_api.py` | 跟踪状态、计数、事件存储、API |
| `traffic_count.py` | 单线/多线计数、类别投票 |
| `realtime_web.py` | MJPEG 预览、标定页面 |
| `region_calibration.py` | 标定校验/存储、camera key |
| `stage_timing.py` | 阶段耗时统计 |
| `docker/` | 生产 Dockerfile、Compose、nginx、配置、模型、数据 |
| `docker/config/` | 源列表、基础标定、覆盖标定（只读） |
| `docker/runtime/` | 页面编辑后的运行时标定 |
| `docker/data/` | 当前生产事件数据库 |
| `docker/models/` | TensorRT engine、原始权重、类别 |
| `docker/private/` | TLS 证书、私钥、API token |
| `docker/legacy/` | 旧部署数据库归档 |
| `docs/` | API 和设计文档 |
| `dataset/`、`runs/`、`experiments/`、`auto_check_dataset/` | 训练数据、训练输出、实验 |
| `web/` | 标定/分类 ROI 前端页面 |
| `scripts/` | 数据处理、导出、对比工具 |
| `logs/`、`debug_sum/`、`temp/` | 运行证据、问题记录、实验产物 |

## 11. 历史训练资料

- 数据集和训练输出：`dataset/`、`runs/`、`experiments/`、`auto_check_dataset/`。
- 8 类合并实验：`scripts/remap_batch12_merge8.py`，属于历史实验，不是当前生产模型。
- 原始训练/数据集说明保留在 Git 历史中；当前生产类别和模型以 `docker/models/classes.json`、`docker/models/best_b10.engine` 为准。
