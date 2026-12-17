# open_preview.sh 打开的 RTSP 流失败排查

- 时间：2026-12-16 08:30–08:35 CST
- 现象：`open_preview.sh` 能启动页面，但 14 路中多路一直连不上，日志反复出现
  `400 Bad Request`、`Invalid data found when processing input`、`Immediate exit requested`。
- 结论：**不是 open_preview.sh 的 URL 选择或端口问题；RTSP 网关/上游多路不可用，叠加预览与生产 worker 并发拉流。**
  - 5 路单连接也失败：`118.140.234.166:8554` 的 3 路 + `123.136.1.10:8554/dahua/14254`、`1313`。
  - 另有一些 123 路单连接可出帧，但在预览 14 路并发时被拒绝/超时，属于网关并发取流能力问题。

## 1. open_preview.sh 本次状态

- `huawei-rtsp.txt` 不存在，脚本按逻辑回退到 `docker/config/sources.txt`。
- 最新运行段（`logs/2026-12-16/preview.log` 第 58006–58063 行）使用的是新地址
  `rtsp://123.136.1.10:8554/dahua/14256` 等，不是旧 `dahua/256` 地址。
- 页面成功监听 `127.0.0.1:8020`，模型加载、CUDA、标定迁移、分组端口均正常。
- 最新运行共 8 路连接成功（全部在 123 网关），6 路持续失败。

### 潜在隐患（本次未触发）

`open_preview.sh` 的内置回退列表仍写的是旧地址 `/dahua/256`、`/dahua/258` 等；
如果既没有 `huawei-rtsp.txt`，又读不到 `docker/config/sources.txt`，会写出旧地址并必然失败。
本次日志证明没有走到该分支。

## 2. 单路直连验证（无预览运行时，PyAV/RTSP/TCP 8 秒）

| 相机 | URL | 结果 |
|---|---|---|
| T2761 | `118.140.234.166:8554/dahua1003293` | 0 帧，`Invalid data found`；原始 DESCRIBE 超时 |
| T2750 | `118.140.234.166:8554/dahua1003243` | 0 帧，`Invalid data found`；原始 DESCRIBE 返回 `400 Bad Request`（Server: gortsplib） |
| T2751 | `118.140.234.166:8554/dahua1003241` | 原始 DESCRIBE 超时 |
| T2762 | `123.136.1.10:8554/dahua/14256` | 246 帧，29.58 fps，最大间隔 2.37s；DESCRIBE 200 OK（ZLMediaKit） |
| T2760 | `123.136.1.10:8554/dahua/14254` | 0 帧，`Invalid data found`；DESCRIBE 超时 |
| T2981 | `123.136.1.10:8554/dahua/1313` | DESCRIBE 超时 |
| T3150 | `123.136.1.10:8554/dahua/13163` | 235 帧，29.36 fps，最大间隔 0.62s；DESCRIBE 200 OK |

说明：118 网关仍能服务其他非交通摄像头（fire_smoke 日志中 `dahua1003492/3493/3494` 持续出帧），
123 网关也仍能对 `14256`、`13163` 返回 SDP；不是整台网关主机宕机。

## 3. 生产 worker 同步证据

排查时 `/health`（worker 启动约 33 分钟）：

- 仅 5/14 路 active：T2744、T2743、T2748、T3151、T3149。
- 118 的 T2761/T2750/T2751 均为 `waiting_for_frame`，`frames=0`。
- T2763、T2760 为 `waiting_for_frame`，`frames=0`。
- T2762 无新帧约 1863s，T2981 约 260s，T3150 约 297s，T2756 约 101s。

同一批源在 worker 侧同样失效，说明不是 open_preview.sh 独有故障。

## 4. 判断

1. **源/网关侧**：118 网关的 3 路和 123 网关的 14254、1313 当前不可用，单客户端也取不到帧。
2. **并发取流**：预览同时打开 14 路，而生产 worker 也在拉同一批 14 路；123 网关（ZLMediaKit）在并发下
   出现超时/拒绝，导致 13163 等“单路可通”的流在预览中也失败。
3. **非脚本根因**：open_preview.sh 的源列表、模型、端口和页面均正常；回退旧地址列表是潜在隐患但本次未触发。

## 5. 建议

- 联系网关/上游维护方检查 118 的 3 个交通通道及 123 的 `14254`、`1313` 上游状态。
- 预览排查时只拉可用单路，或使用过滤后的源文件，避免与生产 worker 同时拉满 14 路。
- 修复 `open_preview.sh` 内置回退列表的旧地址（可选，本次不是故障原因）。
