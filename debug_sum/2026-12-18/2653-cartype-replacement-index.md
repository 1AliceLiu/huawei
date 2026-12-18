# 2653 全息 carType 替换与分类索引说明

- 日期：2026-12-18（Asia/Hong_Kong）
- 适用版本：`huawei-traffic:cartype-20261218`、`huawei-ingest:20261218-fresh-only`
- 维护/记录：root / DeepSeek V4.1 Flash 1214 (opencode)
- 失效条件：分类索引目录、API 合并逻辑或原始全息文件路径变更时需更新本记录

## 结论

**分类索引是分类服务单独写出的替换记录文件，不是原始全息文件本身。** 原始 `dahua-radar/*.jsonl` 保存设备原值且只读不改；生产 `/api/traffic/holo-objects` 查询时合并原始文件与分类索引，对命中对象返回替换后的 `carType` 和 `originalCarType`。

## 三层结构

1. **原始全息文件（只读）**
   - 路径：`dahua-radar/YYYY-MM-DD/holo-events-YYYY-MM-DD-HH.jsonl`
   - 例：`dahua-radar/2026-12-18/holo-events-2026-12-18-10.jsonl`
   - 内容：设备上报的原始字段；`carType` 是设备原枚举值（int）
   - 直接读取该文件看到的是替换前的原始值；例如最新帧中的 `Human`、`lane=255`、`carType=8`（无效车道/非机动车，不参与替换）

2. **分类索引（classifier 写入）**
   - 路径：`docker/data/radar_classification/YYYY-MM-DD/holo-classification-YYYY-MM-DD-HH.jsonl`
   - 例：`docker/data/radar_classification/2026-12-18/holo-classification-2026-12-18-10.jsonl`
   - 每条记录对应一个需要替换的 object，通过 `deviceId/channel/sequence/eventTime/object_index` 定位原始对象
   - 典型字段：`object_index`、`objectId`、`sensorType`、`radarId`、`carType`、`originalCarType`、`aiClass`、`aiStatus`、`aiConfidence`、`aiVideoId`、`aiSource`、`ruleVersion`、`modelSha256`、`classifiedAt`
   - 仅写入 `confirmed` / `inherited` 的替换条目；`unknown` / `provisional` 不写入、不替换
   - 例：`sequence=8776281`、`object_index=29`（10:14:47.002）：
     - 设备原始 `carType=6`
     - 索引记录 `carType="PLB GMB"`、`originalCarType=6`、`aiStatus="inherited"`

3. **生产 API（原始文件 + 索引合并）**
   - 入口：`GET /api/traffic/holo-objects`
   - 代码：`dahua_radar.query_holo_objects(..., classification_dir=...)`、`traffic_api.TrafficHandlerMixin`
   - 命中索引的对象：
     - `carType` 替换为分类车型名字符串
     - 新增 `originalCarType` 保存设备原枚举值
   - 未命中/未校准/仅 provisional/unknown 的对象：保持原始 27 字段和数值 `carType`，不额外返回 `originalCarType`

## 设计原因

- 原始全息文件只读，不重写、不复制整帧大文件，避免磁盘快速增长
- 分类索引只保存替换条目，体积小（当前小时约数百 KB）
- 原始值保留在 `originalCarType` 与原始文件，可追溯、可回滚
- 分类服务 `radar_classifier.py` 无端口监听，tail 当前小时全息并用 `best.pt` 实时推理；索引按小时归档供 worker 查询合并

## 相关部署与数据口径

- 生产分类服务：`huawei-production-classifier-1`（镜像 `huawei-traffic:cartype-20261218`）
- 当前小时索引正常追加；历史仅回填 2026-12-17 17:52–17:54 与 18:06–18:08 已验证结果（共 7,179 条），其他历史全息仍返回原 `carType`
- 雷达接收已恢复，但 ingest 仅接收当前时间附近 DHNSS 消息：默认 `DHNSS_MAX_EVENT_AGE_S=300`，旧积压丢弃不写盘（`logs/2026-12-18/ingest_fresh_only_20261218/README.md`）
- 分类生产部署记录：`logs/2026-12-18/cartype_prod_deploy_20261218/README.md`
- 异常/撤销说明：分类结果未经独立人工真值核验；如索引损坏或分类服务停止，API 自动退回原始 `carType`，不影响原始全息查询
