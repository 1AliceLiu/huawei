> 历史部署文档：当前入口为 [docker/README.md](../../docker/README.md)，请使用仓库构建和部署方式。

# DeepStream 常驻 shadow（2026-11-30）

独立 Compose 项目 `huawei-deepstream-shadow` 部署在服务器 `/opt/huawei-deepstream-shadow`，使用物理 GPU 3。生产 worker、gateway、端口和正式数据库保持原样。

- 镜像：`huawei-deepstream:20261130`。
- 内部 API/预览：服务器 `127.0.0.1:18096`；仅绑定回环地址。
- `GET /api/traffic/cameras`、`/api/traffic/counts`、`/api/traffic/events` 复用原接口。
- `GET /health` 增加后端、NvDCF、逐路 FPS、累计帧数、非有限值检查和源时钟重置记录。
- `/stream/0` 至 `/stream/10` 展示实际分类框；只在存在观看者时拷贝图像和编码预览。
- 生产目录只读挂载为 `/production`；标定只读；计数写独立 `/shadow/events.sqlite3`。未配置计数推送，不会向客户发送 shadow 结果。

推理配置沿用已验证的 FP16 engine，设置 `net-scale-factor=1/255`、RGB、`output0`、自定义六列 parser。每帧检查输出 tensor 是否有限，出现异常终止进程并由容器重启，避免静默产生错误计数。

`nvurisrcbin` 按路重连，NvDCF 原生 ID 通过 `NativeTracker` 传给原 `TrafficCamera/LineCounter/EventStore`。ID 保留为整数，跨过 CPU NMS 时不转换成 float32。使用实际解码尺寸校验标定，框从 mux 坐标还原到源画面坐标。NvDCF 使用随 SDK 提供的 perf 配置，并关闭类别一致性门限，让类别投票沿用原计数逻辑。其关联行为仍需通过影子对比评估。

所有本次运行结果位于：

```text
/home/pzq/projects/huawei/temp/deepstream_shadow_20261130/
  deployment/                 测试、容器信息、部署记录
  shadow_data/events.sqlite3  独立 shadow 数据库
  comparison_24h/             24 小时采样、分类计数增量、事件
  three_minute_*/             同窗三分钟视频、分类比较和事件
```

三分钟目录的 `index.html` 可逐路查看原 worker / shadow 视频；`classification_comparison.csv` 列出所有摄像头的 12 类过线计数增量。视频按共享采集窗口的单调时钟保存 VFR 时间戳，断流会重连并保留时间间隙；`.timing.json` 记录有效帧率、间隙、起止偏移和重连。预览限速，视频用于目视检查，不能将预览 FPS 当作推理 FPS。3293 有分类画面，但缺标定时计数为零。

24 小时对比通过独立 `compare` 容器每分钟采样。`state.json` 保存固定起止时间和基线，进程重启不重新开始计时；`samples.jsonl` 保存原始响应，`latest.json` 保存最新分类增量。完成后停止采样，不会自动切换客户 API。

```sh
cd /opt/huawei-deepstream-shadow
docker compose ps
docker compose logs --tail 50 deepstream-worker
curl -s http://127.0.0.1:18096/health
# 停止整个 shadow，保留全部结果；不影响生产服务
docker compose stop
```

镜像构建上下文为精简的 `source/`：保留当前服务器的原 API/计数模块及测试，加入本目录配置、新 worker/adapter、两个采样脚本和模型。没有替换生产模块。TensorRT engine、SDK 和 GPU 架构需要保持兼容。

验证覆盖新增适配器及原 API、LineCounter、计数推送测试。上线初期出现的 RTSP/PTS 重置会在健康数据和日志中保留。三分钟和 24 小时计数差异不是人工标注精度；正式切换前须检查差异、断流及长期稳定性。
