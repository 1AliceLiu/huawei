# 雷达数据中断检查（2026-12-19）

- 检查时间：2026-12-19 08:31–08:33 HKT
- 结论：本地 ingest/gateway/classifier 均健康，2026-12-19 没有任何新文件；中断发生在**源端 2653 设备/RTSP 流和 DHNSS 推送侧**，不是本机接收服务。

## 证据

1. 最后一条新全息数据：
   - 文件 `dahua-radar/2026-12-18/holo-events-2026-12-18-19.jsonl`，mtime `2026-12-18 19:27:32.734`
   - 末帧 eventTime `19:22:33.356`，DHNSS receivedAt `19:27:32.415`，本机 received_at `19:27:32.732`
   - `dahua-radar/2026-12-19/` 目录不存在；分类索引最后文件停在 `2026-12-18-19`（mtime `19:20:05`）
2. 推送链路：
   - gateway 最后一次保存新数据 `POST /api/traffic/ingest` 201 在 `2026-12-18 19:27:32`（CST）
   - 19:27:33–19:32:45 只有 `200 duplicate`（重复帧）及偶发 400；19:32:45 后无任何 Java 客户端 POST
   - Tailscale Funnel `:10000 -> 192.168.1.25:18090` 正常，当前公网探测 401/0.03s；ingest/gateway 健康
3. 2653 视频流：
   - classifier `video.connected=False`，`lastPredictionWall=19:30:21.498`，`decodeErrors=8468`；自 `19:30:29` 起进入重连循环（8467 次），错误 `InvalidDataError` / `HTTPBadRequestError: 400 Bad Request`，路径 `rtsp://192.168.1.19:8554/Radar_Vision_2653_sub`
   - worker `Radar_Vision_2653_sub` `frames=0, fps=0, last_frame_age_s=None`
   - `192.168.1.19` ping 正常、8554 端口开放、RTSP OPTIONS 返回 200（gortsplib），但 DESCRIBE 超时
4. API：查询 `2026-12-19 08:30:00` 返回 `count=0`，符合无新文件状态。

## 判断

- 2653 设备/其 RTSP 转流源在 2026-12-18 19:20–19:32 左右离线或流中断；随后 DHNSS 平台侧停止产生/推送新全息帧。
- 本机各服务正常，无需重启 ingest/gateway/classifier；当前 classifier 会持续重连 RTSP，源恢复后会自动恢复。

## 建议处理

1. 现场检查 2653 雷达相机/雷达一体机供电、网络、设备状态，以及 `192.168.1.19` 上的 gortsplib 转流服务/通道 `Radar_Vision_2653_sub`。
2. 检查 DHNSS 平台对 2653 的推送任务/订阅状态，确认 Java 推送端为何在 19:32 后停止。
3. 恢复后验证：`dahua-radar/2026-12-19/` 出现新文件、classifier 恢复 `RTSP connected`、API 查询返回新帧。

## 证据

`logs/2026-12-19/radar_missing_20261219/evidence.txt`
