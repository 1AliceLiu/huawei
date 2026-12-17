# 仓库独立部署（2026-12-03）

服务器生产入口已整理到 `/home/pzq/projects/huawei/docker/`。镜像从当前仓库构建，源码进入镜像；模型、源列表、三层标定、TLS/token、数据库均保存为项目内实际文件，私有内容不进入 Git。

```sh
cd /home/pzq/projects/huawei/docker
docker compose build worker
docker compose up -d --wait
```

当前服务：`huawei-production-worker-1`、`huawei-production-gateway-1`。旧 Torch/gateway/DeepStream 容器已停止并关闭自动重启；运行容器不再挂载 `/opt/huawei-traffic` 或 `/opt/huawei-deepstream-shadow`。旧库最终快照保存在 docker/legacy。

已验证：构建上下文167.73kB；93项测试通过；生产镜像与候选Image ID一致；245,392条既有事件完整前缀、索引和按原基线计数一致；TLS证书不变，网关无token为401、原token为200，三路预览真实JPEG通过。

客户查询入口：`https://supervisor-cx5200-v5.tailb2db87.ts.net:10000`，或内网 `https://192.168.1.25:18090`。接口为 GET `/api/traffic/cameras`、`/api/traffic/counts`、`/api/traffic/events`，沿用 `Authorization: Bearer <原token>`。外部可信TLS/401已实测，原token200在内网生产网关实测。

目前14路配置中13路active，254为waiting_for_frame；254在旧版回退后同样无帧，PyAV直接读取其源失败，未改源配置。不能声称所有摄像头正常。

首次正式启动健康检查失败，已实际回退；原失败容器日志未在移除前完整保留，根因尚不能确定。随后GPU3隔离验证正常，补齐SQLite连接显式关闭、侧文件权限检查和失败日志保留后再次接管成功；对照实验未证明SQLite是原失败根因。停机与恢复事件保留在日志中，不宣称零停机或零漏计。

证据与恢复入口：服务器 `logs/2026-12-03/repo_deploy_20261203/`，包括 change.md、events.jsonl、independent_review.md、production_verified.json、database_before_retry.json、database_after_cutover.json、legacy_final.json 和原文件备份。切换代码与数据恢复分开处理；恢复旧库前必须核对版本/并发与新事件，不能覆盖后续计数。

未删除任何 /opt 目录，未导出完整镜像包；不应删除其他服务或NVIDIA所需的 /opt 内容。Docker/NVIDIA环境与首次构建网络仍是前提，Git克隆之外需恢复项目私有状态与模型。未测试清空镜像缓存后的全新环境构建。

维护者：Codex /root。适用本次镜像和运行配置，后续源码/模型/配置变化后需重新验证。
