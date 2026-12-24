# 任务状态：2026-12-24 17:07 HKT huawei-production-worker-1 工作不正常诊断与生产修复

## 1. 当前目标
- 诊断 `huawei-production-worker-1` unhealthy 根因并完成生产修复。
- 已获用户授权“修改代码做生产变更”；目标是支持客户现网查询节奏（1 秒窗口高频 `holo-objects`），保持接口契约不变。
- 验收：worker 健康且无重启循环、客户查询成功率高、fd/线程/内存稳定；有备份和回滚路径。

## 2. 已完成工作
- 根因诊断：高频 `holo-objects` 全量解析小时大文件 → 线程/内存/fd 堆积 → 命中 `nofile=1024` 触发 EMFILE 崩溃重启循环（证据见 `debug_sum/2026-12-24/20261224-170736-worker-unhealthy/diagnosis.md`）。
- 在独立 git worktree `/tmp/opencode/huawei-holo-index-20261224`（branch `fix/holo-query-index-20261224`，基线 `7e92b65`）实现：
  - 增量小时事件时间索引 + 增量分类索引（LRU 4 小时、逐小时独立锁、支持追加/截断/替换/乱序）；
  - `holo-objects` 查询并发信号量、BrokenPipe 静默处理；
  - `docker/compose.yaml` worker `ulimits.nofile=65536`。
  - 源码提交：`b6a3171`、`5e1b2b2`（未触碰主工作区其他人的未提交改动）。
- 两次生产变更（均仅重建 worker）：
  - `CHG-20261224-170736-worker-unhealthy-001` → 镜像 `huawei-traffic:holo-index-20261224`（17:20 上线）；
  - `CHG-20261224-170736-worker-unhealthy-002` → 镜像 `huawei-traffic:holo-index-r2-20261224`（17:29 上线，修复跨小时冷建索引锁阻塞）。
  - `CHG-20261224-170736-worker-unhealthy-003` → 最终镜像 `huawei-traffic:holo-index-r3-20261224`（17:34 上线，基于 `b23fab7` 合并修复与 classifier 延迟代码，更新 `.env HUAWEI_IMAGE`；仅重建 worker）。
- 变更记录、补丁、备份、验证证据已写入 `docs/changes/`、`logs/2026-12-24/`。

## 3. 已验证结论
- 测试：`test_traffic_queries` 8、`test_traffic_api` 26、`test_region_calibration` 15、`test_ingest_push` 24 全部通过（72 项）；全量 178 项中 2 项因 worktree 环境缺 `gi`/`docker/models/classes.json` 失败，与改动无关。
- 真实数据：修复前 1 秒窗口查询 11.308s，修复后镜像内首次 1.6s、预热 3.2–4.6ms；与旧实现 JSON 完全一致。
- 生产最终状态（17:36 HKT）：worker `running healthy`，镜像 `huawei-traffic:holo-index-r3-20261224`，RestartCount=0，`nofile=65536`，fd 204（故障时 1022），线程 262（故障时 668），RSS 2.13GiB；无 EMFILE/BrokenPipe/Traceback。
- 最终网关就绪后 625 次 API 请求全部成功：holo-objects 544 次 200（0 次 499/502/503/504）、counts 66 次 200；DeepStream fps 约 22–24；网关此前实测 holo 34ms、counts 70ms。
- 证据：`logs/2026-12-24/CHG-20261224-170736-worker-unhealthy-001/`、`...-002/`；任务日志 `logs/2026-12-24/20261224-170736-worker-unhealthy-holo-index-*.log`。

## 4. 已排除方向/未验证项
- 已排除 OOM、GPU 显存耗尽、RTSP 源故障作为主因（源重连为伴随现象）。
- 未变更 classifier/ingest/gateway 镜像或配置；未修改业务数据（部署前已做 SQLite 一致性备份 `events_before.sqlite3`）。
- 客户仍偶发 `/api/traffic/counts`、`/api/traffic/events` 400（请求参数不受当前生产基线支持，改动前即存在）；未在本次范围处理。
- 代码改动仅存在于 branch/worktree，未合并到主工作区（主工作区存在其他任务的未提交改动）。

## 5. 关键文件与运行状态
- 生产 worker：`huawei-production-worker-1`，镜像 `huawei-traffic:holo-index-r3-20261224`（sha256:03c58b8c...），StartedAt 2026-12-24T09:33:58Z（17:33:58 HKT），健康。
- 旧镜像保留：`huawei-traffic:holo-index-r2-20261224`、`huawei-traffic:holo-index-20261224`、`huawei-traffic:cartype-20261218`。
- 代码分支：最终部署 `fix/holo-query-index-r3-20261224`（`3ed47c9`，基于 `b23fab7`；worktree `/tmp/opencode/huawei-holo-index-r3-20261224`）；前序 `fix/holo-query-index-20261224`（`5e1b2b2`，基线 `7e92b65`）。
- 变更记录：`docs/changes/CHG-20261224-170736-worker-unhealthy-00{1,2,3}/change.md`；事件日志 `logs/2026-12-24/CHG-...-00{1,2,3}-events.jsonl`。
- 备份：`logs/2026-12-24/CHG-20261224-170736-worker-unhealthy-001/backup/`（compose 原文件、events 备份 729MB，权限 700/600）。
- 最后核验：2026-12-24 17:36 HKT。

## 6. 下一步及待决事项
- 继续观察客户持续轮询下的长期稳定性（内存/线程/fd 不增长、无 EMFILE/重启）；当前已连续稳定通过近 3 分钟客户负载验证。
- 如需将修复合并回主分支：需先协调主工作区其他任务的未提交改动，cherry-pick `b6a3171`/`5e1b2b2`。
- 回滚命令见 change.md；回滚旧镜像为 `huawei-traffic:cartype-20261218`。
- 无阻塞；本次任务完成。
