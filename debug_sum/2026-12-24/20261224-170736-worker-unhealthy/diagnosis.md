# huawei-production-worker-1 工作不正常诊断

- 记录时间：2026-12-24 17:07 HKT（Asia/Hong_Kong）
- 结论：`/api/traffic/holo-objects` 高频查询触发未限流的整小时文件全量解析，请求线程/内存/文件描述符持续堆积；命中 `nofile=1024` 后触发 `GLib-ERROR ... Too many open files`，进程反复崩溃重启（当时 RestartCount=115，17:07:05 第 116 次重启），健康检查超时（unhealthy），DeepStream 处理几乎停滞。

## 症状与影响

- `docker ps`：`huawei-production-worker-1` 为 `Up ... (unhealthy)`，镜像 `huawei-traffic:cartype-20261218`，`RestartCount=115`（17:07:05 HKT 重启后为 116）。
- 健康检查 `http://127.0.0.1:8000/health` 在容器内及宿主机 `:18096` 均超时（10s 无响应），健康检查日志 `TimeoutError`。
- 故障时进程状态：RSS 约 51.7 GiB，线程数 668，打开 fd 1022/1024；`/health` 线程被大量业务请求抢占，无法及时响应。
- 日志出现多次崩溃重启：`GLib-ERROR **: Creating pipes for GWakeup: Too many open files`（2026-12-24 07:55:34Z、08:10:46Z、08:20:52Z、08:31:45Z、08:41:06Z、08:53:48Z，随后 09:07:05Z 再次重启）。
- DeepStream 指标：故障时多数摄像头 fps 为 0.02–0.03 或 0，`annotate=7091ms/frame`；随后出现 180 秒无解码帧退出的重启循环（日志中 `RuntimeError: No decoded frames for 180 seconds`）。

## 根因证据

1. **请求洪峰来自 `/api/traffic/holo-objects`**：网关 05:02–09:07 UTC 日志中该接口共 4,747 次，其中 4,431 次返回 499（客户端提前断开）、145 次 502、129 次 504，仅 42 次 200；请求来自 192.168.1.25（Host `supervisor-cx5200-v5.tailb2db87.ts.net:10000`，经 tailscaled 转发），参数多为 1 秒窗口（如 `start=...17:06:46&end=...17:06:47`），频率约 1.5–1.7 次/秒；另有 `/api/traffic/counts` 查询也因线程/GIL 饱和而大量 504/499。
2. **单请求成本极高**：运行镜像 `/app/dahua_radar.py` 的 `query_holo_objects` 每次请求都会调用 `load_holo_classification` 读取整小时 `holo-classification-*.jsonl`，再扫描整小时 `holo-events-*.jsonl`，没有按时间窗口索引、缓存、并发上限或客户端断开检查。当时 16 时文件：`holo-classification-2026-12-24-16.jsonl` 45 MB / 84,028 行；`holo-events-2026-12-24-16.jsonl` 366 MB / 10,944 行（单行约 33 KB）。多个 1 秒窗口请求同时全量解析 400 MB 级 JSONL。
3. **资源堆积与 fd 类型对应关系**：
   - 故障时 `/proc/62/fd` 共 1022 个：348 个只读句柄指向 `/data/radar_classification/.../holo-classification-*.jsonl`（其中 333 个集中在 16 时文件），91 个指向 `/dahua-radar/.../holo-events-*.jsonl`；对应正在执行的查询（尚未关闭文件）。
   - `/proc/net/tcp`：444 个 `CLOSE_WAIT` 连接指向本地 8000 端口（另有 8001 的 6 个、8002 的 5 个）；客户端/网关超时断开后，worker 线程仍继续解析，直到写完响应才报 `BrokenPipeError`。
   - 进程线程数 668，其中 494 个线程等待 Python GIL/锁；RSS 51.7 GiB（每个并发请求持有整小时分类索引，且大量线程使 Python 堆无法回落）。
4. **崩溃阈值**：容器未配置 `ulimits`，`RLIMIT_NOFILE=1024`（soft），fd 达到 1022/1024 后再创建 GLib 内部 pipe 即触发 `EMFILE` abort，Docker `unless-stopped` 不断重启，形成循环；重启后旧线程/连接清空但高频查询立即重新堆积（17:07 重启后网关持续返回 502/connection refused，说明客户端轮询仍在继续）。

## 已排除 / 非主因

- 不是 OOM：cgroup `memory.events` 中 `oom=0 oom_kill=0`，宿主机仍有约 370 GiB 可用；进程因 EMFILE abort 而不是内存上限退出。
- 不是 GPU 显存耗尽：GPU3 上 worker 进程约 1.5 GiB，GPU3 总占用约 32 GiB / 46 GiB（其余为 vLLM），DeepStream 停滞是 CPU/GIL/线程被 HTTP 查询抢占的结果。
- RTSP 源重连（`Resetting source 9-14`、`stream_reconnected`）与 `NvBufSurfaceGetDriverInfo: Cannot open /proc/modules` 是当前负载下解码帧饥饿的伴随现象，不是本次 unhealthy 的直接触发点。

## 修复建议（需生产授权后执行）

1. **立即止血（生产变更）**：定位并暂停/限速 192.168.1.25 经 Tailscale 发起的 1 秒窗口 `holo-objects` 高频轮询（客户端加退避与超时，或临时在网关限制该接口频率/返回 429），随后观察 worker 自动恢复健康；不要仅靠调大 `nofile`，否则 CPU/内存/GIL 仍会被打满。
2. **代码根因修复**：为每个小时文件建立按时间/字节偏移的缓存索引并按文件 mtime/size 失效；分类索引按小时缓存复用，避免每次请求全量加载；解析 `holo-events` 前先按 `eventTime` 预过滤/二分定位窗口；限制重查询并发（信号量或 503/429），并检查客户端断开及时终止；将 `ThreadingHTTPServer` 的无限线程改为有界队列。
3. **配套**：为 worker 设置合理并发/超时指标和回归测试（1 秒窗口查询延迟、并发 100 请求下内存和 fd 不增长）；`compose.yaml` 可评估设置 `ulimits.nofile`，但只能作为防护不是根治。

## 遗留问题

- 未修改生产配置、未重启或改动任何容器、未改代码；仅只读诊断。
- 高频轮询的客户端进程身份（经 tailscaled 转发，源地址显示为 192.168.1.25，User-Agent 为 `-`）尚未确认，需在宿主机/tailnet 侧定位。
- 故障期间 `/api/traffic/counts` 等接口也受影响，恢复后需验证业务数据完整性（`/data/events.sqlite3` 与各小时 jsonl 未被破坏，仅读诊断未发现写入异常）。

## 生产修复结果（2026-12-24 17:32 HKT）

- 已按方案实现并部署到生产 worker；最终镜像 `huawei-traffic:holo-index-r2-20261224`（源码 branch `fix/holo-query-index-20261224` commit `5e1b2b2`），仅 worker 重建，classifier/ingest/gateway 未变更。
- 变更记录：`docs/changes/CHG-20261224-170736-worker-unhealthy-001/change.md`、`docs/changes/CHG-20261224-170736-worker-unhealthy-002/change.md`；事件日志 `logs/2026-12-24/CHG-...-00{1,2}-events.jsonl`；证据/备份 `logs/2026-12-24/CHG-20261224-170736-worker-unhealthy-001/`、`...-002/`。
- 验证：就绪后 holo-objects 657 次请求全部 200（0 次 499/502/504）；`/health` 200、RestartCount=0、nofile=65536、fd 205、线程 267、RSS 2.08GiB、无 EMFILE/BrokenPipe；DeepStream fps 约 23；网关实测 holo 34ms、counts 70ms。
- 回滚：见 change.md（恢复 `huawei-traffic:cartype-20261218` 及 compose 备份）。

## 最终部署对齐（2026-12-24 17:36 HKT）

- 因原 `.env` 的 `HUAWEI_IMAGE` 仍指向旧镜像，且 classifier 使用延迟分类代码（`b23fab7`），已发布最终镜像 `huawei-traffic:holo-index-r3-20261224`（branch `fix/holo-query-index-r3-20261224` HEAD `3ed47c9`，worker 修复 + classifier 延迟代码一致），并更新 `.env` 指向该镜像；仅重建 worker。
- 最终状态：`running healthy`、RestartCount=0、nofile=65536、fd 204、线程 262、RSS 2.13GiB；就绪后 625 次 API 请求全部成功（holo-objects 544×200，0 次 499/502/503/504，counts 66×200）。
- 变更记录：`docs/changes/CHG-20261224-170736-worker-unhealthy-003/change.md`；备份 `logs/2026-12-24/CHG-20261224-170736-worker-unhealthy-003/backup/env.original`。
