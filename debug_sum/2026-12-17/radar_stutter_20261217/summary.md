# Radar_Vision_2653_sub 预览卡帧排查

- 时间：2026-12-17 13:44–13:48 CST
- 症状：用户反馈 8020 临时预览中 `Radar_Vision_2653_sub` 有卡帧/掉帧感。

## 证据

1. 源流直连（`.venv` PyAV，15–20s）：
   - 视频 PTS 间隔稳定为 45/46ms（约 22fps），关键帧约每 44 帧（~2s）一帧；未见持续丢帧或 PTS 断流。
2. 生产 worker `/health` + 日志：
   - `Radar_Vision_2653_sub` 持续 `fps≈21.4–22.0`，`last_frame_age_s≈0.02–0.03`，检测帧数持续增长；`T3151≈23fps`。
   - `[tracking-reset]` 中每约 30s 出现一次全路同步 `stream_reconnected gap_s≈2s`，T3151/T3150/Radar 同时出现；属既有整条管线现象，不是 radar 单路独有。
3. 生产 worker 预览路径（`deepstream_worker.py` + `realtime_web.py`）：
   - 探针按 `now - copy_at >= 0.1`（10fps 上限）拷图，编码线程再有 `preview_due >= 1/10` 上限。
   - 实测生产 `/stream/14` 到达约 6.8fps（p50 间隔 129ms，max 310ms），同进程 `T3151 /stream/10` 约 7.7fps；`[timing] annotate≈17–19ms/frame | preview≈7ms/frame`，说明预览编码受 10fps 限速及 Python 进程内 GIL/CPU 竞争影响。
4. 8020 代理本身只是转发 worker `/stream/14`，没有额外推理或明显额外延迟。

## 根因

雷达源流和生产 DeepStream 推理帧率正常（~22fps）；卡顿来自**生产预览导出链路被限速在 10fps 且实际约 7fps**，而非 radar 流或 DeepStream 分类掉帧。

## 处理

- 保持生产 DeepStream 15 路链路不变。
- 将 8020 临时预览切换为 `logs/2026-12-17/radar_vision_2653_sub_20261217/smooth_preview.py`：
  - 直连同一 RTSP，`av` 解码，按 PTS 0.35s 缓冲节流平滑输出；
  - 使用同一份 `docker/models/best.pt`（imgsz=640, quantize=16）在 GPU2 推理并画框；
  - 不占用生产 worker 预览通道/GPU3 推理。

## 验证

- `http://192.168.1.25:8020/` HTTP 200；`/healthz` 约 22fps。
- 12s 采样：264 帧，21.92fps，帧间隔 p50 45.9ms / p90 46.2ms / p95 51.0ms，无重复帧。
- 截图：`temp/Radar_Vision_2653_sub_smooth_preview.jpg`，类别与置信度框正常。
- 生产 worker：`healthy=True`、15 路、`Radar_Vision_2653_sub fps=21.4`、`T3151 fps=23.0`、`errors=[]`；GPU2 仅约 2.5GB 显存。

## 回滚 / 注意

- 停止平滑预览：`kill $(cat logs/2026-12-17/radar_vision_2653_sub_20261217/preview.pid)`；如需恢复纯生产转发预览，可重新运行同目录 `preview_proxy.py`（监听 8020）并改回对应 PID。
- 平滑预览是独立 YOLO/PyTorch 进程，结果与 DeepStream/TensorRT 管线同模型但不含 NvDCF tracker，框位置/类别可能出现细微差异。
- 额外占用一条 radar RTSP 连接和 GPU2；生产 GPU3/DeepStream 15 路未改动。
