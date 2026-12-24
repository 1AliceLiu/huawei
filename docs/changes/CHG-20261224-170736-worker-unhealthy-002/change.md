# 生产变更：holo 索引按小时独立加锁（消除跨小时冷建索引阻塞）

```yaml
change_id: CHG-20261224-170736-worker-unhealthy-002
requested_by: 用户（本会话）
approved_by: 用户本会话指令“修改代码做生产变更”（同一修复范围内；CHG-001 的后续锁粒度优化）
executed_by: opencode-agent
agent: DeepSeek V4.1 Flash / ponytail full
target: huawei-production-worker-1（镜像 huawei-traffic:holo-index-r2-20261224）
reason: CHG-001 上线后客户查询不同历史小时时，首次建索引持有全局锁，短暂阻塞当前小时查询，观测到 2 次 499
baseline: 镜像 huawei-traffic:holo-index-20261224 (sha256:77d908a6f1de386c380fb8dec9f0663d3436a42f5d7513ad4e62c4a4c10e04ab)；源码 b6a3171
patch: docs/changes/CHG-20261224-170736-worker-unhealthy-002/patch-001.diff
backup: 无新增数据备份；沿用 CHG-20261224-170736-worker-unhealthy-001/backup/；容器镜像保留可回滚
verification: logs/2026-12-24/CHG-20261224-170736-worker-unhealthy-002/（verify-final.txt、gateway-after.txt）；日志 logs/2026-12-24/20261224-170736-worker-unhealthy-holo-index-*-002.log
rollback: HUAWEI_IMAGE=huawei-traffic:holo-index-20261224 或 huawei-traffic:cartype-20261218 docker compose up -d --no-deps worker
```

## 变更内容

- `dahua_radar.py`：将事件/分类缓存锁拆分为 `_hour_lock(kind, key)` 每文件独立锁；缓存 LRU 元数据仍由 `_holo_index_lock` 保护。冷建历史小时索引不再阻塞其他小时（尤其当前小时）的查询；同一小时单飞构建。
- `tests/test_traffic_queries.py`：新增并发查询一致性测试（8 线程/2 小时）。

## 执行与验证

- 测试：`test_traffic_queries` 8 项通过（`...-holo-index-tests-002.log`）；并发实测 4 线程同小时首次查询均正确（约 1.4–1.5 秒建索引，无异常）。
- 构建：`huawei-traffic:holo-index-r2-20261224`（sha256:a3ca5272f1889d1b8a040d3f25096440b9a9320a3feceb0966900922a279e440）；镜像内实测首次 1.643 秒、预热 3.2 毫秒。
- 部署：`HUAWEI_IMAGE=huawei-traffic:holo-index-r2-20261224 docker compose up -d --no-deps worker`；容器 17:29:02 启动，17:29:16 ready，17:29:26 healthy，RestartCount=0，`nofile=65536`；classifier/ingest/gateway 未变更。
- 观察（约 3 分钟，客户轮询持续）：就绪后 725 次 API 请求中 holo-objects **657 次 200，0 次 499/502/503/504**；其余接口除客户不合法的 counts/events 参数 400 外均为 200/201/401；`/health` 200；worker 进程 fd 205、线程 267、RSS 2.08 GiB、class/holo fd 均为 0；无 EMFILE/BrokenPipe/Traceback；DeepStream fps 约 23；网关实测 holo-objects 34ms、counts 70ms。
- 启动瞬间（ready 前）仍有在途请求 499/502，属容器重建启动窗口。

## 回滚

```sh
cd /home/pzq/projects/huawei/docker
HUAWEI_IMAGE=huawei-traffic:holo-index-20261224 docker compose up -d --no-deps worker
# 或完全回到变更前
HUAWEI_IMAGE=huawei-traffic:cartype-20261218 docker compose up -d --no-deps worker
```
