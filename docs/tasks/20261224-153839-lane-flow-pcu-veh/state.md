# 任务状态：laneFlow 每车道 veh/pcu

## 1. 当前目标与授权边界
- 在 `GET /api/traffic/counts` 的 `laneFlow` 每车道统计中增加 `veh`、`pcu`；`pcu` 取同窗口该车道全息车辆分类字段按现有 PCU 规则计算。无 `start/end` 的时间窗口为过去 1 小时滚动窗口，每 15 分钟更新一次（截至最近已结束的 15 分钟整点，含 webhook）。
- 仅修改仓库代码、测试与文档；未部署生产容器、未改原始数据。

## 2. 已完成工作
- `dahua_radar.py`：`_lane_flow_summary` 输出 `veh`；新增 `_holo_lane_class_counts` 扫描同窗口全息 `VehicleInOut`（结合分类索引的 `carTypeReplaced`），按 `objectId` 去重、按车道汇总每车分类，调用 `PcuCalculator` 计算每车道 `pcu`；`lane_flow_summaries` 增加 `classification_dir`/`pcu_calculator` 参数。
- `pcu.py`：为 `radar1` 增加 Urban Standard 系数集映射（设备 2653 暂无独立站点分类）。
- `traffic_api.py`：`/api/traffic/counts` 调用 `lane_flow_summaries` 时传入 `radar_classification_dir` 和 `pcu_calculator`。
- `traffic_push.py` / `realtime_web.py`：webhook 的 `laneFlow` 同样计算每车道 `veh`/`pcu`，按 15 分钟窗口缓存刷新。
- 更新 `docs/traffic_api.md`、`docs/traffic_api_customer.md`、`docs/pcu_calculation_rules.md`、`docker/README.md`、`README.md`。
- 同步更新客户交付文档 `output/aiserver/customer_delivery/客户接口接入说明.md`（与 `docs/traffic_api_customer.md` 一致，保留全息分类 1–2 秒延迟与 `objectNum`/`objects` 说明，并修正雷达事件已取消车辆缓行）；原文件备份在 `logs/2026-12-24/20261224-153839-lane-flow-pcu-veh-delivery-doc-backup-001.md`。
- 将每车道过去 1 小时滚动 `veh`/`pcu` 查询移至 `GET /api/traffic/lane-flow`：响应顶层新增 `lanes`（`laneN: {veh, pcu}`）；支持不传时间参数仅查滚动摘要，也支持 `lane` 过滤；传时间参数时在原有 `events` 响应中附加 `lanes`。`/api/traffic/counts` 不再合并 `radar1` 或返回 `laneFlow`（`camera_name=radar1` 返回 404），webhook 仍保留滚动 `laneFlow` 摘要。客户文档删除 5.3 节并同步 lane-flow 新字段。
- 新增/更新测试 `tests/test_lane_flow_stats.py`、`tests/test_pcu.py`。

## 3. 已验证结论
- 相关测试全部通过：`test_lane_flow_stats.py` 7、`test_pcu.py` 11、`test_traffic_push.py` 5、`test_traffic_queries.py` 7、`test_traffic_api.py` 26、`test_ingest_push.py` 24，共 80 项，退出码 0；日志 `logs/2026-12-24/20261224-153839-lane-flow-pcu-veh-tests-001.log`。
- 真实数据抽查 `2026-12-24 13:00–13:15`（香港时间，`dahua-radar` + `docker/data/radar_classification`）：lane1 `veh=14, pcu=114`、lane2 `veh=10, pcu=50`、lane3 `veh=35, pcu=59`、lane4 `veh=136, pcu=175`；耗时约 4 秒/15 分钟窗口。
- 15 分钟窗口测试验证：无范围查询返回过去 1 小时滚动窗口（如 15:20 返回 14:15–15:15），跨香港时钟小时聚合 laneFlow 与全息分类；窗口推进后 `veh`/`pcu` 与 webhook 快照同步更新。
- 全量口径统一：新增 `pcu.rolling_hour_bounds`；`/api/traffic/counts` 不传 `start/end` 时 `pcu`/`veh/h`/`pcu/h`/`v/c` 使用过去 1 小时滚动窗口（`total`/`counts` 累计快照不变），`intervals` 在该滚动窗口内分桶；webhook 的 `veh/h`/`pcu/h`/`v/c` 同样改用过去 1 小时滚动窗口；与 `laneFlow` 的 `veh`/`pcu` 使用同一截止点（每 15 分钟更新）。显式 `start/end` 范围查询保持范围/最后完整间隔逻辑。
- 最终回归：`test_lane_flow_stats.py` 8、`test_pcu.py` 12、`test_traffic_push.py` 6、`test_traffic_queries.py` 7、`test_traffic_api.py` 27、`test_ingest_push.py` 24，共 84 项通过，退出码 0；日志 `logs/2026-12-24/20261224-153839-lane-flow-pcu-veh-tests-004.log`。

## 4. 已排除方向/未验证项
- 未将生产 worker 重建/部署；当前线上仍是 `7e92b65` 版本。
- `pcu` 依赖全息分类索引中确认/继承的 `carType`；未分类车辆不计入 PCU。每辆车按 `objectId>0` 去重，纯雷达 `objectId=0` 聚合行未单独计车。
- `radar1` 暂用 Urban Standard 系数（无独立站点系数配置）；如现场属 Signal/Roundabout 需调整 `pcu.py` 映射。
- `veh` 沿用 laneFlow 源数据同窗口 `vehicles` 累计值，`pcu` 来自全息分类车辆，两者数据来源不同可能不一致。
- 不传 `start/end` 时 counts 的 `total`/`counts` 仍是累计快照；仅 `pcu`/`veh/h`/`pcu/h`/`v/c`/`laneFlow.veh`/`laneFlow.pcu` 为过去 1 小时滚动窗口。显式 `start/end` 范围查询仍按请求窗口/最后完整间隔。

## 5. 关键文件与运行状态
- 代码：`dahua_radar.py`、`pcu.py`、`traffic_api.py`、`traffic_push.py`、`realtime_web.py`。
- 测试与文档：`tests/test_lane_flow_stats.py`、`tests/test_pcu.py`、`docs/traffic_api*.md`、`docs/pcu_calculation_rules.md`、`docker/README.md`、`README.md`。
- 日志：`logs/2026-12-24/20261224-153839-lane-flow-pcu-veh-tests-001.log`。
- 生产容器未变更；最后核验 2026-12-24 15:39 HKT。

## 6. 下一步及待决事项
- 如需上线：按生产变更流程重建/更新 worker 与 gateway；确认 `RADAR_CLASSIFICATION_DIR` 在 worker、webhook publisher 中可读。无范围查询已由旧“当前时钟小时截至15分钟整点”改为“过去1小时滚动窗口”。
- 如 `veh` 应改为全息去重车辆数或 `radar1` 系数集需指定，按确认结果调整。


## 回滚记录（2026-12-24）
- 已回滚本任务对仓库代码、测试与文档的所有改动（恢复至 commit `8fa60be`），保留 AGENTS.md 的系统更新与既有审计产物。
- 回滚前 diff：`logs/2026-12-24/20261224-153839-lane-flow-pcu-veh-rollback-001.diff`；回滚日志：`logs/2026-12-24/20261224-153839-lane-flow-pcu-veh-rollback-001.log`。
- 客户交付文档 `output/aiserver/customer_delivery/客户接口接入说明.md` 已恢复为备份版本，SHA256 `32e8f491645b28f7170c209abe4de8faedc628365d14af27659298ae5063ef8d`。
- 回滚后验证：`test_lane_flow_stats.py` 6、`test_pcu.py` 11、`test_traffic_queries.py` 7 通过。

## 回滚更正（2026-12-24）
- 用户澄清回滚目标不是 commit `8fa60be`（12-18 版本），而是“将 pcu/veh 移到 `/api/traffic/lane-flow` 并删除 counts laneFlow”之前一版。
- 已恢复该前一版本：保留 `/api/traffic/counts` 的 `camera_name=radar1` + `laneFlow`（每车道过去 1 小时滚动 `veh`/`pcu`）、`pcu`/`veh/h`/`pcu/h`/`v/c` 滚动窗口、客户文档第 5.3 节；撤销 `/api/traffic/lane-flow` 响应顶层 `lanes` 与 counts 删除 `radar1` 的改动。
- 恢复后验证：`test_lane_flow_stats.py` 8、`test_pcu.py` 12、`test_traffic_push.py` 6、`test_traffic_queries.py` 7、`test_traffic_api.py` 27、`test_ingest_push.py` 24，共 84 项通过；日志 `logs/2026-12-24/20261224-153839-lane-flow-pcu-veh-tests-005.log`。
- 客户交付文档与 `docs/traffic_api_customer.md` 已同步恢复为该前一版本；此前保存的 12-18 备份仍保留供追溯。
