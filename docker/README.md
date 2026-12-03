# 生产部署

从项目仓库构建镜像，配置、模型和持久化数据都在本目录；运行不依赖宿主机 `/opt/huawei-*`。要求 Docker Compose、NVIDIA 驱动/容器工具及首次构建所需网络。

```text
docker/
  Dockerfile / compose.yaml    构建与服务入口
  primary.txt / yolo_parser.cpp  检测配置与解析器
  nginx.conf                  网关路由
  .env                        服务器端口、GPU、原计数基线
  config/                     源列表、基础标定、覆盖标定（只读）
  models/                     engine、类别和原始权重（只读）
  private/                    原 TLS 证书、私钥和 token（只读）
  runtime/                    页面编辑的标定
  data/                       当前生产 events.sqlite3
  legacy/                     已停用旧部署的数据归档
```

## 构建与运行

已迁移服务器直接执行：

```sh
cd /home/pzq/projects/huawei/docker
docker compose config --quiet
docker compose build worker
docker compose up -d --wait
docker compose ps
```

代码已烘焙到镜像；修改源码后需要重新 build/up，单纯 restart 不会加载仓库改动。重建不会重置事件历史、标定或计数起点。

默认保留现有预览端口 18096–18098、网关 18090 和 GPU 3；服务器 `.env` 保留实际网关绑定地址。客户 API 和 token 不变。检测参数、允许预测计数和计数基线均沿用迁移前配置。

新克隆仓库时需从安全的项目备份恢复 `.env`、config/models/private/runtime/data；这些私有配置和大文件不进入 Git。只有代码克隆不包含业务状态。不要将真实 token、私钥或 RTSP 凭据提交仓库。

## 状态与备份

标定优先级：runtime/camera_regions.json → config/calibration_overrides.json → config/calibration_base.json。源列表为 config/sources.txt。模型适用环境见 models/README.md。

数据库运行中使用 SQLite backup API 创建一致性快照；不要仅复制正在写入的主文件。停服务前后的迁移和恢复证据见项目 `logs/repo_deploy_20261203/`。日常停止用 `docker compose stop`；不要删除 data/runtime/private。

迁移验收要求：容器健康、摄像头身份/顺序不变、历史事件和计数基线保留、未授权 401、原 token 请求成功、三路预览端口正常，且所有宿主挂载解析后都在项目目录内。确认这些通过后，项目相关两个旧 /opt 目录才不再是运行依赖；其他服务的 /opt 内容不在本次范围内。

## 故障恢复

优先恢复上一个已验证镜像并继续使用当前 data/runtime，避免丢弃新事件。旧 GPU3 容器已按用户要求保持停止，不得自动重新拉起。优先使用仓库镜像和当前数据恢复；只有重新获得授权并确认数据库时间线后，才考虑旧部署回退。迁移前快照不能覆盖新产生的数据。具体备份和实际回退记录见本次日志。

参考结构：[VideoInspector deploy](/home/pzq/projects/VideoInspector/deploy)。Compose 相对路径按 [Docker 官方规则](https://docs.docker.com/reference/compose-file/container-spec/) 解析；数据库快照使用 [SQLite backup API](https://docs.python.org/3/library/sqlite3.html#sqlite3.Connection.backup)。
