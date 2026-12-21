# classifier 10:44 分类替换空窗修复：动态延迟队列

- 日期：2026-12-18（Asia/Hong_Kong）
- 适用版本：`radar_classifier.py` 动态延迟队列版本 / 镜像 `huawei-traffic:cartype-delay-20261218`
- 失效条件：视频链路时间锚点/offset 机制或 classifier 处理流程改变时需重新评估

## 症状与影响
- 2026-12-18 10:44:24–10:44:43 的 `/api/traffic/holo-objects` 结果中，每帧有大量 Vehicle 但 `carType` 替换数为 0；10:44:44.437 起才恢复替换，形成约 20 秒空窗（分类索引同段无条目）。

## 已证实/已排除
- 已证实：原始 holo 文件该段连续无缺帧；classifier 持续处理帧；10:44:44 前后校准 offset 约 `-1.3/-1.4s`。
- 已证实：10:44:24–43 holo `received_at - eventTime` 约 `0.3–0.55s`；10:44:44 起跳升至 `1.41–1.75s`。
- 已排除：不是 API 查询时间过滤、不是分类索引丢行、不是 holo 源断流。

## 根因
- 视频预测时间戳因初始流锚点偏移，对应 eventTime 的预测约在 `eventTime + 1.3~1.4s + 推理耗时` 才可用；holo 可早至 `eventTime + 0.3~0.5s` 到达。
- classifier 原先立即处理 holo 且只允许使用已产生、年龄 ≤0.25s 的预测；预测未到导致新轨迹无法计票，只能保持 unknown/provisional，因此不写替换索引。

## 修复
- classifier 接收时仍立即加入校准样本，但 holo 记录进入有界 FIFO 延迟队列；动态延迟 `clamp(0,5,-offset+0.25s)`（未校准回退 1.5s），到期后再按原有“只用当时或更早且 ≤0.25s 预测”规则分类。
- 队列上限 200 帧，超限丢弃并计数；增加 `status.queue`/`queue.wall_wait_ms`；停止时冲刷队列；新增策略单测。
- 生产仅重建 classifier；证据见 `logs/2026-12-18/classifier_delay_queue_20261218/README.md`。

## 验证
- `test_radar_classifier.py` 22 项通过；host 全量 177 项 176 通过、1 项为已有 `.venv` 缺 `gi` 环境错误。
- 生产 classifier `healthy`，`offset=-1.0s`、`queue.dropped=0`、`errors` 全 0；11:13:56–11:14:53 分类索引每秒均有替换，无空秒；API 11:14:00–02 三秒分别 20/25/29 条替换，首秒即命中。
- ingest/worker/gateway 保持 healthy 未重建；原始 holo 文件未改写。

## 回滚与遗留
- 回滚：恢复 `docker/.env` 旧 `HUAWEI_IMAGE=huawei-traffic:cartype-20261218`，`cd docker && docker compose up -d --no-deps --force-recreate classifier`；源码用 `patch -R < logs/.../patch.diff`。
- 权衡：分类替换结果端到端延迟约增加 0.6–1.4s；重建 classifier 使用 `--start-at-end` 会跳过重建瞬间数秒 holo 分类；worker 暂未按新 tag 重建（代码未变）。
