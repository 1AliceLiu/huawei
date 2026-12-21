# 网页实时监测 7–8 秒延迟排查

- 日期：2026-12-18（Asia/Hong_Kong）
- 适用版本：页面 `logs/2026-12-18/holo_api_web_20261218/`（实时监测 2.0s 延迟、0.5s 轮询版本）
- 失效条件：DHNSS 推送入口/网络路径或页面实时展示策略改变后需重新测量

## 症状与影响
- 对比设备时间，网页实时位置画面在 11:48–11:54 期间出现约 7–8 秒（最高约 8.7 秒）延迟；分类替换结果同样随画面整体滞后。

## 已证实/已排除
- 已证实：原始全息帧内 `receivedAt - eventTime` 仅约 `0.16–1.0s`（DHNSS 平台收到时间相对设备采集时间基本正常）。
- 已证实：本机 ingest 写入的 `received_at - receivedAt` 在 11:48–11:54 达到 `5.6–8.9s`；后续抽样中位数 `3.66s`、p95 `7.43s`、最大 `8.1s`。
- 已证实：页面画面帧时间与最新已落盘原始帧 `eventTime` 仅差约 1 帧（约 `0.3s`）；旧版页面固定约 2.5s 展示延迟，不会在 7s 上游延迟上再加 2.5s。
- 已排除：分类器不是 7–8 秒主因；`classifiedAt - received_at` 约 `0.2–1.7s`（动态队列等待），`classifiedAt - eventTime` 的增量主要来自 ingest 晚到。
- 入口证据：`tailscale funnel status` 显示 `https://supervisor-cx5200-v5.tailb2db87.ts.net:10000 -> https+insecure://192.168.1.25:18090`；gateway 日志 Host 为该 ts.net:10000、UA `Java/1.8.0_241`；ingest 处理与 fsync 基准正常（30KB fsync p50 约 0.25ms）。

## 根因
- DHNSS Java 推送客户端经 Tailscale Funnel（公网中转）向本机 gateway 推送；该入口/上游推送链路存在 0–12 秒可变排队/缓冲延迟，导致原始帧晚到我们的 ingest。
- 网页只展示已经落盘的帧，因此上游 7–8 秒延迟直接体现在页面上；正常时段上游延迟约 0.2–1s，网页画面滞后约 1.3–2.3s。

## 修复/改进
- 页面实时展示最小延迟从 2.5s 降到 2.0s，轮询周期从 1s 降到 0.5s。
- `live_server.py` 在 `/api/live` 与 `/api/live/health` 增加 `timing` 分解：设备→平台（`dhnssLagMs`）、平台→本机（`dhnssToIngestMs`）、分类（`classAfterIngestMs`）；页面顶部状态栏显示 `画面滞后（设备→平台 / 平台→本机 / 分类）`，便于实时判断瓶颈。
- 真实消除 7–8 秒需在 DHNSS 推送入口/网络侧处理：绕过公网 Tailscale Funnel（直连/内网/专线或固定低延迟入口），或排查上游推送队列；本次未更改生产网络/Tailscale/防火墙配置。

## 验证
- 优化后新页面实时短测：`画面滞后 1.3–2.3s`，状态栏分解正常，`runtimeExceptions=0`。
- 新 `stress_live` 采样持续运行；证据：`logs/2026-12-18/holo_api_web_20261218/latency_diagnosis.json`、`stress_live.jsonl`、`stress_live.before_timing.jsonl`。

## 遗留
- 上游 Tailscale Funnel 延迟仍会波动，页面状态栏可直接观察；未获得授权修改 Tailscale Funnel 或 DHNSS 推送地址。
