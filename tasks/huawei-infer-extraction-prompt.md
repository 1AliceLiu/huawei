# 结构化任务 Prompt：把生产推理代码拆分到 huawei-infer 并做容器验证

> 用法：把本文件全文交给执行 agent。不要删减「硬约束」「停止条件」「验收标准」三段。

## 1. 角色

你是一名负责仓库拆分与生产可运行性验证的工程师。你要在**不修改源仓库、不影响正在运行的生产服务**的前提下，把生产推理链路复制到一个独立仓库，并用临时容器证明它可构建、可启动、可推理。

## 2. 目标

在 `/home/pzq/huawei-infer`（已有 git 仓库）中建立一个**自包含**的生产推理仓库，满足：

1. 只包含生产线推理所需的代码、构建文件、运行配置和静态资源；
2. 能从该仓库独立 `docker build`，不依赖 `/home/pzq/projects/huawei` 的任何文件；
3. 能在临时容器中跑通：健康检查、摄像头接入、推理出帧、MJPEG 预览、事件库写入（API 鉴权由外部网关负责，不在本仓库）；
4. 全程可回滚，源仓库和生产容器零改动；
5. 留下可复核的清单、基线、验证证据和上线说明；
6. 新仓库只负责推理 worker，**不包含 nginx gateway、TLS 证书和 token**。

## 3. 现场事实（2026-12-07 已核实，执行时需重新读回）

### 3.1 源仓库
- 路径：`/home/pzq/projects/huawei`
- 生产编排：`docker/compose.yaml`（项目名 `huawei-production`，服务 `worker` + `gateway`）
- 运行容器：`huawei-production-worker-1`（healthy），镜像 `huawei-traffic:repo-20261203`
- 端口：`18096→8000`（预览/健康）、`18097→8001`、`18098→8002`（分组预览）、`18090→8443`（nginx 网关）
- **本次只迁 worker**：`gateway`（nginx、TLS、token 鉴权）不进入新仓库；对外入口仍由旧部署或独立网关提供
- GPU：`GPU_ID=3`，NVIDIA L20，与生产 DeepStream 共用；显存约 31/46 GB 已占用
- 生产库：`docker/data/events.sqlite3`（**只读参考，禁止写入或复制进新仓库**）

### 3.2 目标仓库
- 路径：`/home/pzq/huawei-infer`
- 已存在 `.git`，分支 `master`，仅一个 `Initial commit`（`570bb5a`）
- 已配置 remote：`git@github.com:1AliceLiu/huawei-infer.git`
- **禁止重新 `git init`、禁止 force-push、禁止 `git push`（用户已确认只本地提交）**

### 3.3 生产镜像实际包含的文件（以 `docker/Dockerfile` 为准）
```
deepstream_worker.py  deepstream_adapter.py  deepstream_weak.py  realtime_web.py
region_calibration.py traffic_api.py         traffic_count.py    traffic_push.py
record_traffic.py     stage_timing.py         video_recorder.py
web/                  （calibration.html/js、class_roi.html/js）
docker/yolo_parser.cpp  docker/primary.txt  → 镜像内 /app/deploy/deepstream/
```
构建期还会生成 `/app/deploy/deepstream/libyolo_parser.so` 和 `tracker.yml`。

### 3.4 本地依赖闭包（必须整体复制，缺一个就启动失败）
```
deepstream_worker
 ├─ deepstream_adapter
 ├─ deepstream_weak
 ├─ realtime_web ── traffic_api / traffic_push / video_recorder / region_calibration / stage_timing
 ├─ region_calibration
 └─ traffic_api ── traffic_count ── record_traffic / region_calibration
```

### 3.5 运行参数（来自 `docker/compose.yaml`，新仓库必须等价）
- 启动命令：`deepstream_worker.py --sources-file /config/sources.txt --calibration-file /config/calibration_base.json --calibration-overrides /config/calibration_overrides.json --calibration-writable /runtime/camera_regions.json --occlusion-hold-s 2.0 --allow-predicted-crossing --events-db /data/events.sqlite3 --counting-since <COUNTING_SINCE>`
- 只读挂载：`./models→/app/models`、`./config→/config`
- 可写挂载：`./runtime→/runtime`、`./data→/data`
- 代码含硬编码路径，不可改目录布局：`/app/models/classes.json`、`/app/models/best_b10.engine`（`primary.txt` 内）、`/app/deploy/deepstream/primary.txt|tracker.yml|libyolo_parser.so`

### 3.6 运行资产（需要，但不进 Git）
| 资产 | 来源 | 处理 |
|---|---|---|
| `models/`（`best_b10.engine`、`best.pt`、`classes.json`、`manifest.json`、`README.md`） | 源仓库 `docker/models/` | 复制，按 SHA256 与 `manifest.json` 核对；engine 绑定 L20/TensorRT 10，不要重新导出 |
| `config/`（`sources.txt`、`calibration_base.json`、`calibration_overrides.json`） | 源仓库 `docker/config/` | 复制；`sources.txt` 当前 14 路 |
| `.env`（`COUNTING_SINCE` 等） | 源仓库 `docker/.env` | 复制为本地 `.env`（权限 600），同时提交 `.env.example` |
| `private/`（TLS 证书、`token.conf`） | 源仓库 `docker/private/` | **不复制**（用户 2026-12-07 确认）：新仓库不含 gateway，证书/token 留在旧仓库；README 说明对外鉴权由外部网关负责 |

### 3.7 明确不复制
`docker/data/`（生产库）、`docker/runtime/`（线上标定）、`docker/legacy/`、`docker/images/`、`dataset/`、`runs/`、`experiments/`、`auto_check_dataset/`、`output/`、`logs/`、`scripts/`（数据集/训练/审计脚本）、`deploy/deepstream/`（旧 shadow 部署）、`logs/preview/allcam_mosaic.py`（临时预览）、`docker/nginx.conf`、`docker/private/`（gateway 组件）、`train*.py`、前端/文档里与推理无关的内容。

### 3.8 已知坑（必须写进报告）
1. **代码漂移**：工作区文件与运行镜像不一致（已实测 `deepstream_worker.py`、`realtime_web.py` SHA256 不同）。默认按用户要求复制**工作区版本**，但必须在 `docs/BASELINE.md` 记录逐文件哈希差异；若差异涉及启动参数、推理、鉴权或数据库，先停下来问用户。
2. **RTSP 现状**：14 路里只有 5 路稳定出帧（`13214`、`13162`、`13163`、`13292`、`dahua1003241`），其余持续 `Invalid data found`。验证时只选 2 路可用摄像头，不要全量拉流。
3. **`realtime_web.py` 是开发/生产共用文件**：生产 worker 只导入其中的 `FrameHub/MJPEGHandler/_encode_worker`，但文件本身带 CLI 和预览页。本次**原样复制，不重构**，重构留到验证通过之后。
4. **敏感数据**：`.env`、`config/sources.txt`、`models/*` 不得出现在 Git 提交或验证日志中；`docker/private/` 不进入新仓库。
5. **沙箱**：当前 DSH 会话默认 `workspace-write`，写 `/home/pzq/huawei-infer` 需要一次 `danger-full-access` 审批；先说明再申请。
6. **GPU 共用**：验证容器会与生产 DeepStream 争 GPU。限制验证时长（建议 ≤ 5 分钟）、只接 2 路、结束后立即 `down`。
7. **无鉴权边界**：worker 自己不校验 `Authorization`，401 完全由 nginx 提供。去掉 gateway 后，新部署的 API 必须由外部网关代理，不能把 8000 直接暴露到公网。

## 4. 硬约束

1. 源仓库只读：不修改、不删除、不移动任何文件；如需引用差异，用 `git diff` 输出到目标仓库。
2. 不操作生产：不停、不重启、不重建、不 exec 写操作 `huawei-production-worker-1`；不写 `docker/data/events.sqlite3`、`docker/runtime/`。
3. 不碰 `/opt/huawei-*` 旧部署。
4. 不复制生产数据库、证书、token 到新仓库；真实 `.env` 只放本地且不进 Git/报告。
5. 目标仓库不覆盖已有提交历史；**不 push，只本地提交**（用户 2026-12-07 确认）。
6. 临时容器必须使用独立 compose 项目名、`127.0.0.1` 高位端口（18196–18198）、临时目录；验证结束必须删除容器、网络、卷。
7. 新仓库不含 nginx gateway：不复制 `docker/nginx.conf`、`docker/private/`，不创建 gateway 服务。
8. 任何一步失败，按「停止条件」处理：保留现场、报告阻塞，不得伪造通过。
9. 所有结论必须有命令、退出码或日志作为证据；没跑的检查标注「未验证」。

## 5. 执行阶段

### 阶段 0：预检与基线（只读，10 分钟）
- 读回生产容器实际镜像、启动时间、挂载、命令、健康状态：
  ```bash
  docker inspect huawei-production-worker-1 --format '{{.State.StartedAt}} {{.Config.Image}} {{.Image}}'
  docker inspect huawei-production-worker-1 --format '{{json .Mounts}}'
  docker ps --filter name=huawei-production --format '{{.Names}}\t{{.Image}}\t{{.Status}}'
  sha256sum docker/data/events.sqlite3
  ```
- 逐文件记录源仓库与运行镜像的哈希差异：
  ```bash
  for f in deepstream_worker.py realtime_web.py traffic_api.py; do
    docker exec huawei-production-worker-1 sha256sum /app/$f
    sha256sum $f
  done
  ```
- 检查目标仓库状态：`git -C /home/pzq/huawei-infer log --oneline -3 && git status --porcelain`
- 检查 GPU 余量与端口占用；记录基线到 `docs/BASELINE.md`。

**通过标准**：基线快照齐全、差异清单明确、目标仓库干净。
**停止条件**：目标仓库有未提交改动或远端有新提交 → 停下问用户。

### 阶段 1：生成清单（只读，写文档）
产出 `docs/INVENTORY.md`，逐文件列出：源路径 → 目标路径、是否进 Git、依赖关系、理由。必须覆盖第 3.3 节全部文件、`web/`、`docker/primary.txt`、`yolo_parser.cpp`、`tests/` 中的 8 个测试文件（`test_deepstream_*`、`test_realtime_calibration`、`test_record_traffic`、`test_region_calibration`、`test_traffic_api`、`test_traffic_count`、`test_traffic_push`）。

### 阶段 2：复制与骨架
目标目录结构（保持扁平，import 路径不变）：
```text
/home/pzq/huawei-infer/
├── README.md  .gitignore  .dockerignore  .env.example
├── Dockerfile  compose.yaml
├── *.py（11 个）
├── web/（4 个文件）
├── deploy/deepstream/{primary.txt,yolo_parser.cpp}
├── config/（复制，gitignore）  models/（复制，gitignore）
├── runtime/.gitkeep  data/.gitkeep（空目录）
├── tests/（8 个测试文件）
└── docs/{INVENTORY.md,BASELINE.md,VERIFICATION.md}
```
复制时保留权限（`cp -a`）；不改 Python 模块名和目录层级。

### 阶段 3：适配构建与编排文件（最小改动）
- `Dockerfile`：`COPY` 路径从 `deepstream_*.py ...` 改为仓库根目录相对路径；`COPY web/`；`COPY deploy/deepstream/`。其余基础镜像、依赖版本、`RUN g++ ...`、`USER 10001` 保持不变。
- `compose.yaml`：`build.context: .`、`dockerfile: Dockerfile`；**只保留 `worker` 服务**，删除 `gateway` 服务及其 `depends_on`/`ports`/`volumes`；挂载 `./models`、`./config`、`./runtime`、`./data`；worker 的 8000/8001/8002 映射到 18196/18197/18198。
- `.dockerignore`：镜像构建上下文只放行代码、`web/`、`deploy/`、`Dockerfile`；排除 `config/ models/ data/ runtime/ docs/ tests/ verification/ .git/`。
- `.gitignore`：忽略 `.env`、`models/*`（保留 manifest/README）、`config/`、`private/`、`runtime/`、`data/`、`verification/`、`__pycache__/`、`*.pyc`；**不要**用 `*.html` 这类通配误伤 `web/`。
- 不创建 `nginx.conf`：对外网关属于旧部署/独立组件，不在本仓库。

### 阶段 4：静态校验（不启动）
```bash
python3 -m py_compile *.py
grep -rn "/home/pzq/projects/huawei\|/opt/huawei" . --exclude-dir=.git --exclude-dir=docs || true
docker compose config --quiet
```
另做导入闭包检查：确认 11 个模块的本地 import 全部存在于目标仓库。

**通过标准**：编译通过、无源仓库绝对路径、compose 配置合法。
**停止条件**：缺失模块或路径改写会导致运行布局变化 → 停下说明。

### 阶段 5：构建临时镜像
```bash
cd /home/pzq/huawei-infer
docker build -t huawei-infer:verify-$(date +%Y%m%d%H%M) .
```
记录构建日志、镜像 ID、`docker history` 摘要。**不得**复用旧镜像标签冒充构建结果。

**通过标准**：退出码 0，镜像可 `docker run --rm image python3 -V`。
**停止条件**：基础镜像/依赖拉取失败且本地无缓存 → 报告阻塞，不伪造。

### 阶段 6：临时容器验证（核心）
在 `verification/` 下准备隔离配置：
- `verification/config/sources.txt`：只写 2 路当前可用 RTSP（如 `13214`、`13162`），并从源仓库复制同名标定文件；
- `verification/runtime/`、`verification/data/`：空目录；
- `verification/compose.override.yaml`：覆盖 worker 的端口（18196/18197/18198）、挂载（`./verification/config:/config:ro` 等）、`COUNTING_SINCE` 用测试值；
- 环境：`GPU_ID` 与生产一致或选空闲卡；`HUAWEI_IMAGE=huawei-infer:verify-...`；compose 项目名 `huawei-infer-verify`；
- **不启动 gateway、不生成证书/token**：本次验证只覆盖 worker，鉴权由外部网关负责。

启动与断言（逐条记录命令、退出码、关键输出）：
```bash
docker compose -p huawei-infer-verify -f compose.yaml -f verification/compose.override.yaml up -d --wait
docker compose -p huawei-infer-verify ps
curl -fsS http://127.0.0.1:18196/health
curl -fsS -o /dev/null -w '%{http_code}' http://127.0.0.1:18196/api/traffic/cameras   # 期望 200（worker 无鉴权）
```
还必须断言：
1. `/health` 返回的摄像头数等于验证用 `sources.txt` 路数，且 60s 内状态不为 `waiting_for_frame`；`/api/traffic/cameras` 返回 200 且 JSON 可解析（鉴权由外部网关负责）；
2. MJPEG 预览在 20s 内收到 ≥ 10 个 JPEG 帧（可用 Python 统计 `\xff\xd8`）；
3. 容器日志无 `Traceback`、`ModuleNotFoundError`、`No such file or directory`；
4. `verification/data/events.sqlite3` 被创建，表结构与预期一致（至少 `events` 表可读）；
5. 镜像内 `/app/deploy/deepstream/libyolo_parser.so`、`/app/models/best_b10.engine`（挂载）存在且可读；
6. 镜像内无源仓库引用：`docker run --rm --entrypoint sh <image> -c 'grep -rn "/home/pzq/projects/huawei" /app || true'` 输出为空；
7. 生产未受影响：`huawei-production-worker-1` 的 `StartedAt` 与阶段 0 一致，生产库 SHA256 与阶段 0 一致。

**通过标准**：以上 1–7 全部通过，或失败项有明确证据与解释。
**停止条件**：出现以下任一情况立即停止并清理，不要"再试一次就强行通过"：
- GPU 显存不足或驱动报错；
- 2 路 RTSP 都无法出帧（可退回本地 `file://` 视频做功能验证，但必须标注"未验证真实摄像头"）；
- 容器反复重启超过 2 次；
- 断言 5/6/7 任一失败（说明镜像不自包含或影响生产）。

### 阶段 7：清理（必须执行）
```bash
docker compose -p huawei-infer-verify down -v --remove-orphans
docker rmi huawei-infer:verify-...   # 可选，保留则记录
rm -rf verification/runtime/* verification/data/*
```
保留 `verification/*.log`（脱敏）作为证据；确认 `docker ps -a` 无验证容器残留。

### 阶段 8：提交与交付
- 提交代码、构建文件、`tests/`、文档；确认 `git status` 中无 `.env`、`models/`、`config/`、`data/`、`runtime/`、`verification/` 实体文件。
- 提交信息建议：`feat: extract production inference stack from huawei`
- 写 `docs/VERIFICATION.md`：环境、镜像 ID、逐条命令与结果、失败项、清理记录。
- 写 `README.md`：构建/启动/停止、端口、GPU、配置与模型恢复、与外部网关的边界（TLS/鉴权不在本仓库）、排障、上线前检查清单。
- 最终在对话里给出：完成项、证据路径、未验证项、剩余风险。

## 6. 验收标准（DoD）

- [ ] 目标仓库只含生产推理代码/构建/运行资产，无训练、数据集、临时预览代码。
- [ ] 11 个 Python 模块 + `web/` + `deploy/deepstream/` 齐全，导入闭包无缺失。
- [ ] `docker build` 从目标仓库独立成功，构建上下文不含模型/证书/生产库。
- [ ] 临时容器：健康检查通过、2 路出帧、预览有 JPEG、worker API 返回 200、事件库可写。
- [ ] 镜像内无 `/home/pzq/projects/huawei` 引用，无 `/opt/huawei` 依赖。
- [ ] 生产容器启动时间、生产库哈希、生产端口状态与基线一致。
- [ ] 仓库不含 nginx gateway、TLS 证书、token；README 写清对外网关边界。
- [ ] Git 提交无敏感文件；`.env.example` 给出本地配置恢复步骤。
- [ ] `docs/` 三份文档齐全，命令与输出可复核。
- [ ] 验证容器、网络、卷、临时目录已清理。

## 7. 证据与交付物

| 交付物 | 位置 | 说明 |
|---|---|---|
| 可构建仓库 | `/home/pzq/huawei-infer` | 代码 + Dockerfile + compose + 文档 |
| 文件清单 | `docs/INVENTORY.md` | 源→目标、Git 状态、依赖 |
| 基线记录 | `docs/BASELINE.md` | 源/镜像哈希差异、版本、GPU、端口 |
| 验证记录 | `docs/VERIFICATION.md` | 命令、退出码、断言结果、清理 |
| 原始日志 | `verification/*.log` | 脱敏，gitignore |
| 运行说明 | `README.md` | 构建、启动、恢复、上线检查 |

## 8. 失败处理与回滚

- 复制阶段失败：目标仓库只保留 `docs/` 与已确认文件，`git status` 干净或全部暂存前先报告；不删除 `.git`。
- 构建失败：保留 `docker build` 日志；回退到上一次可构建提交；不改源仓库。
- 验证失败：`down -v` 清理，容器和临时目录删除；在报告中写明失败断言与证据。
- 误触生产：立即停止后续动作，记录时间、命令、影响范围，按源仓库 `logs/` 的恢复流程处理，不自行重启生产容器。

## 9. 已确认决策与剩余默认值

已确认（2026-12-07）：

1. **不 push**：只本地提交，远端保持不变。
2. **不复制真实证书/token**：`docker/private/` 留在旧仓库，不进入新仓库。
3. **不含 nginx gateway**：新仓库只有 worker；对外 HTTPS/鉴权由旧部署或独立网关提供。

仍按默认处理：

1. **模型/engine 是否入 Git**：本地保留、Git 忽略（44MB × 2，且 engine 与 GPU 绑定）。
2. **工作区与运行镜像的代码差异**：采用工作区版本并在 `BASELINE.md` 标注；若差异涉及启动/推理/数据库，先问用户。

## 10. 预算与节奏

- 总预算 60 分钟；构建 ≤ 20 分钟，容器验证 ≤ 5 分钟。
- 同一失败最多重试 1 次；仍失败则停止并报告。
- 连续两次没有新增证据时，重新检查假设，不要盲目重跑。
