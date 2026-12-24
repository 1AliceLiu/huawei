# 生产变更：镜像与 .env 对齐（含 classifier 延迟版本）、发布 r3

```yaml
change_id: CHG-20261224-170736-worker-unhealthy-003
requested_by: 用户（本会话）
approved_by: 用户本会话指令“修改代码做生产变更”（同一修复范围内：保持镜像/部署配置一致、避免后续 compose up 回退）
executed_by: opencode-agent
agent: DeepSeek V4.1 Flash / ponytail full
target: huawei-production-worker-1（镜像 huawei-traffic:holo-index-r3-20261224）、docker/.env（HUAWEI_IMAGE）
reason: 原 .env HUAWEI_IMAGE 仍指向 cartype-delay-20261218；若后续执行 docker compose up 会把 worker 回退到未修复镜像，且重建 classifier 需要保留延迟分类代码。将源码基线改到 b23fab7 并叠加修复提交，得到 worker 修复 + classifier 延迟代码一致的镜像
baseline: 运行 worker 镜像 huawei-traffic:holo-index-r2-20261224 (sha256:a3ca5272...); .env sha256:d6d6cd1d90294e5c60e80b93abfe59add27562d0642fe9e53b26baae95b91b0e
patch: docs/changes/CHG-20261224-170736-worker-unhealthy-003/patch-001.diff（radar_classifier 延迟版本）、patch-002.diff（.env HUAWEI_IMAGE）
backup: logs/2026-12-24/CHG-20261224-170736-worker-unhealthy-003/backup/env.original；数据备份沿用 CHG-001
verification: logs/2026-12-24/CHG-20261224-170736-worker-unhealthy-003/verify-final.txt、gateway-after.txt；构建/部署日志 logs/2026-12-24/20261224-170736-worker-unhealthy-holo-index-*-003.log
rollback: docker/.env 恢复 backup/env.original 后按需重建 worker（可回 r2/r1/原镜像）
```

## 变更内容

- 新源码分支 `fix/holo-query-index-r3-20261224`（基于 `b23fab7`，cherry-pick `b6a3171`、`5e1b2b2`；HEAD `3ed47c9`）：
  - worker 修复代码与 r2 一致；
  - `radar_classifier.py` 与运行中的 `cartype-delay-20261218` classifier 哈希一致（`b22eee57...`），避免未来重建 classifier 回退延迟功能。
- 构建镜像 `huawei-traffic:holo-index-r3-20261224`（sha256:03c58b8c98d3e83a34e1c6975d8b0fc8da51a0af1a520fe626d8ec28c0ae13e4）。
- 备份 `.env` 后将 `HUAWEI_IMAGE` 从 `huawei-traffic:cartype-delay-20261218` 改为 `huawei-traffic:holo-index-r3-20261224`；`docker compose config --quiet` 通过。
- 仅重建 worker（`docker compose up -d --no-deps worker`）；classifier/ingest/gateway 未重建。

## 执行与验证

- 测试：r3 worktree `test_traffic_queries` 8 项通过；镜像内 `radar_classifier.py`、`dahua_radar.py`、`traffic_api.py`、`region_calibration.py` 哈希已核对。
- 容器：17:33:58 启动，17:34:13 ready，17:34:23 healthy，RestartCount=0，`nofile=65536`。
- 观察（约 2 分钟，客户轮询持续）：就绪后 625 次 API 请求全部成功（200/401），其中 holo-objects **544 次 200**、counts 66 次 200，**0 次 499/502/503/504**；`/health` 200，fd 204、线程 262、RSS 2.13 GiB、class/holo fd 0，无 EMFILE/BrokenPipe/Traceback；DeepStream fps 约 22–24。
- 启动窗口（ready 前）仍有在途请求 502/部分 200，属容器重建启动窗口。

## 回滚

```sh
cd /home/pzq/projects/huawei/docker
cp -p ../logs/2026-12-24/CHG-20261224-170736-worker-unhealthy-003/backup/env.original .env
# 删除 compose 的 nofile 变更可选：用 CHG-001 backup/compose.yaml.original
HUAWEI_IMAGE=huawei-traffic:holo-index-r2-20261224 docker compose up -d --no-deps worker
# 或回到变更前镜像
HUAWEI_IMAGE=huawei-traffic:cartype-20261218 docker compose up -d --no-deps worker
```
