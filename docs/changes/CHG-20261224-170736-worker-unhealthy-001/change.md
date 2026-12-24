# 生产变更：holo-objects 查询负载修复（增量小时/分类索引）

```yaml
change_id: CHG-20261224-170736-worker-unhealthy-001
requested_by: 用户（本会话）
approved_by: 用户本会话指令“修改代码做生产变更”，承接 holo-objects 查询修复方案（“客户这样查询时允许的”）
executed_by: opencode-agent
agent: DeepSeek V4.1 Flash / ponytail full
target: huawei-production-worker-1（镜像 huawei-traffic:holo-index-20261224）、docker/compose.yaml（worker nofile ulimit）
reason: 客户 1 秒窗口高频查询 /api/traffic/holo-objects 导致全量解析小时大文件、线程/内存/fd 堆积，触发 EMFILE 崩溃重启循环
baseline: 镜像 huawei-traffic:cartype-20261218 (sha256:7190554fd02871bebc0e75beb7dfa9c881691a5fecef7703f423273deeeefee6)；源码 7e92b65；compose sha256:4209dc2903906c9793a35fb9095553c2f1d2f5da198ffb7e92aae6608261913b
patch: docs/changes/CHG-20261224-170736-worker-unhealthy-001/patch-001.diff、patch-002.diff
backup: logs/2026-12-24/CHG-20261224-170736-worker-unhealthy-001/backup/（compose.yaml.original、events_before.sqlite3 729MB sha256:0dda4651c3bc16ddd6476277acc62bae1477f079a0eb0342177507d3819604b8）
verification: logs/2026-12-24/CHG-20261224-170736-worker-unhealthy-001/（before.*、verify-001/002/003/final.txt、gateway-*.txt）；构建/测试/部署日志见 logs/2026-12-24/20261224-170736-worker-unhealthy-holo-index-*.log
rollback: 见“回滚”
```

## 变更内容

源码基于生产基线 `7e92b65`，在独立 worktree/branch `fix/holo-query-index-20261224` 实现（不覆盖主工作区其他未提交修改）：

- `dahua_radar.py`
  - `_holo_hour_entries`：按小时增量扫描 `holo-events-*.jsonl`，建立 `(eventTime, offset, length)` 时间索引（LRU 4 小时，按 inode/大小增量更新，处理截断/替换与晚到乱序事件）；查询用二分定位，只读取命中帧。
  - `_holo_classification_index`：按小时增量读取 `holo-classification-*.jsonl` 的替换结果（LRU 4 小时，保留 `carType`/`originalCarType` 及最后一条覆盖语义），每次查询检查文件增长，保证 1–2 秒后重查可见新车型分类。
  - `query_holo_objects` 改用上述索引，保留原有响应字段、时间语义（秒级匹配、`[start,end)`、香港时区）、排序及 `carTypeReplaced` 逻辑。
- `traffic_api.py`：`/api/traffic/holo-objects` 增加有界并发信号量（8，等待 5 秒，超时返回 503）。
- `region_calibration.py`：响应写出捕获 `BrokenPipeError`/`ConnectionResetError`/`ConnectionAbortedError`，避免客户端断开时刷异常日志。
- `docker/compose.yaml`：worker 增加 `ulimits.nofile: 65536`（防护，非根因修复）。
- `tests/test_traffic_queries.py`：新增增量追加、晚到分类、乱序事件、文件截断/替换重建测试。

## 执行与验证

- 测试（branch `b6a3171`）：`test_traffic_queries` 7、`test_traffic_api` 26、`test_region_calibration` 15、`test_ingest_push` 24，共 72 项通过（`...-holo-index-tests-001.log`）。全量 178 项中 2 项因 worktree 环境缺少 `gi` 模块及 `docker/models/classes.json` 失败，与本次改动无关。
- 真实数据等价性（只读）：修复前 1 个 1 秒窗口全量扫描约 **11.308 秒**；修复后镜像内首次 **1.611–1.823 秒**（建索引），预热 **3.2–4.6 毫秒**；3 组窗口/`event_time`/跨小时结果与旧实现 JSON 完全一致。
- 镜像检查：新镜像仅 `dahua_radar.py`、`traffic_api.py`、`region_calibration.py` 内容变化；`realtime_web.py`、`deepstream_worker.py` 等与旧镜像哈希一致（`...-image-check-001.log`）。
- 生产部署：`HUAWEI_IMAGE=huawei-traffic:holo-index-20261224 docker compose up -d --no-deps worker`；仅重启 worker，classifier/ingest/gateway 未变更；容器 17:20:12 启动，17:20:36 healthy，RestartCount=0，`nofile=65536`。
- 部署后观察（约 7 分钟，客户轮询持续）：`/health` 200，RestartCount=0，fd 约 200–221（故障时 1022/1024），无 holo/classification 文件句柄常驻，线程约 277–279（故障时 668），RSS 约 2.1–2.2 GiB；日志无 EMFILE/BrokenPipe/Traceback；DeepStream fps 约 20–24；网关就绪后 1,450 次 API 请求中 holo-objects 1,229 次 200，仅 2 次 499（历史小时冷建索引期间跨小时锁阻塞导致，已由 CHG-002 修复）。
- 详细证据：`logs/2026-12-24/CHG-20261224-170736-worker-unhealthy-001/`。

## 回滚

1. 恢复旧镜像（数据不受影响）：
   ```sh
   cd /home/pzq/projects/huawei/docker
   HUAWEI_IMAGE=huawei-traffic:cartype-20261218 docker compose up -d --no-deps worker
   ```
2. 如需恢复 compose 原配置：用 `backup/compose.yaml.original` 覆盖 `docker/compose.yaml`（原 sha256 `4209dc...`），再按需重建 worker。
3. 事件数据库备份：`backup/events_before.sqlite3`（仅当确认数据异常时按 sqlite backup/替换流程恢复；本次无数据结构/内容修改）。
4. 回滚后验证 `/health`、`/api/traffic/holo-objects` 和容器状态；旧日志/镜像都保留。
