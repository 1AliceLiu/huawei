# 雷达是否有电/离线检查（2026-12-19 18:00 HKT）

## 结论

无法从本机直接确认 2653 雷达是否物理断电，但本机接收链路正常，**中断点在 2653 设备/其流媒体源及 DHNSS 推送侧**；与设备断电、网络掉线或现场转流服务停止一致，建议现场检查供电。

## 证据

- 最后全息帧 `eventTime=2026-12-19 17:21:17.616`，最后告警事件 `receivedAt=17:21:22.675`；`dahua-radar/2026-12-19/` 17:21 后无新数据，18 时段文件大小 0。
- gateway 最后一次 `POST /api/traffic/ingest` 为 `17:21:27 HKT` 返回 201，之后到 18:00 为 0 次；Tailscale 入口/本地 gateway、ingest、classifier 容器均 healthy，ingest_push/live_server 进程运行正常。
- 2653 辅流 `rtsp://192.168.1.19:8554/Radar_Vision_2653_sub`：classifier 持续重连，报 `InvalidDataError` / `HTTPBadRequestError 400`；帧数停在 169788。
- `192.168.1.19` ping 正常（TTL=128，疑似 Windows 转流机）、TCP 8554 开放、RTSP OPTIONS 返回 200（gortsplib），但 DESCRIBE 该通道超时 4 秒；说明 `192.168.1.19` 转流进程在线，但拿不到 2653 的源流。
- 检查时 `framesInRing=0`，8021 页面实时画面为空；`errors=[]`。

## 建议

1. 现场检查 2653 雷达/相机一体机供电（适配器/空开/线缆/指示灯）与网络。
2. 检查 `192.168.1.19` 上 gortsplib 转流服务及 `Radar_Vision_2653_sub` 通道源配置。
3. 检查 DHNSS 平台对 2653 的订阅/推送状态；恢复后验证新小时文件出现、classifier RTSP connected、8021 恢复实时更新。

证据：`logs/2026-12-19/radar_power_check_1800/evidence.txt`
