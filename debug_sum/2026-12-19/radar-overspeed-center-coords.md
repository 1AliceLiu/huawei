# 雷达超速事件 centerX/centerY 为 0 检查（2026-12-19）

## 结论

不是绝对长期为 0：可用数据窗口内 deviceId=2653 的 80 条去重超速事件中，75 条（93.8%）`centerX/centerY` 同时为 0；其余 5 条有非 0 值。0 值来自上游透传 payload，本地代码只是透传，未改写。

## 统计口径与证据

- 数据源：`dahua-radar/*/raw-events-*.jsonl`，按 `sha256` 去重，排除 `route-selftest-20261215` / `TEST-SIM-001` 测试事件。
- 时间范围：`2026/12/16 12:03:49` 至 `2026/12/19 09:08:09`（早于 12/16 的 raw 文件不存在；`archives/` 仅含 jpg）。
- 超速事件：40 个 groupId，每组 `fileCount=2`，共 80 条。
- `fileIndex=2`（sequence=1）：40/40 全部为 `(0, 0)`。
- `fileIndex=1`（sequence=2）：35/40 为 `(0, 0)`，5 条非 0，且非 0 值约等于 `(boundingLeft+boundingRight)/2, (boundingTop+boundingBottom)/2`（误差 0~4）：
  - `2026/12/16 12:27:16` group `2031028017` -> `(6136, 6816)`
  - `2026/12/17 05:45:31` group `105704975` -> `(5912, 6168)`
  - `2026/12/17 12:42:01` group `353415501` -> `(5928, 6560)`
  - `2026/12/17 13:21:35` group `739689433` -> `(6000, 5936)`
  - `2026/12/19 09:01:10` group `426151821` -> `(5776, 5344)`
- 同设备其他事件（去重后）：`trafficSmallDisplacement` 14794/14794、`trafficAccident` 139/139、`trafficFlowState` 1843/1843 的 `centerX/centerY` 均为 0。
- 代码路径：`dahua_radar.py:292` 仅做 `event.get(field, default)` 透传；`RADAR_EVENT_FIELDS` 中 center 默认值为 0。未发现本地用 bbox 重算或覆盖 center 的逻辑。
