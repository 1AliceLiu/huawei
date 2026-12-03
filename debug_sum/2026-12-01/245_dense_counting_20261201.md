# cam245 密集车流漏计排查（2026-12-01）

## 症状

`temp/deepstream_245_live_2min_20261201T101628Z/videos/245_counted.mp4` 中，车流密集时部分车辆检测框连续，但 TOTAL 或对应类别计数不增加。窗口 120 秒，事件库记录 17 次过线。

## 已证实：终点线/ROI 只覆盖左侧车道

245 标定（生产 `camera_regions.json`，key `ce17a8cb...`）：

- 终点线 A=(0.3269, 0.4754) → B=(0.4760, 0.4507)；960×540 下约 A(313,256) → B(457,243)。
- 终点线处 ROI 右边界约 x=0.493（B 端）～0.533（A 端）；右侧车道交点约 x=0.55～0.70。
- 规则要求交点同时满足：在 A–B 有限线段内、在 ROI 内、方向与箭头一致（`traffic_count.py:103-118`）。右侧车道车辆在过线高度已出 ROI，因此不生成事件；车辆过线后进入 ROI 只是透视形状造成的错觉。
- 视频证据：93.0s 绿色出租车、115.0s 白色 LGV 框连续但交点在线外；标注图 `temp/deepstream_245_live_2min_20261201T101628Z/analysis/why_missed_right_lane.jpg`。

这是密集时更明显的直接原因：稀疏时左车道有车，密集时右车道同时来车。

## 未证实：同车道 ID 切换 / 类别票污染

- 事件 payload 没有 `track_id`、`crossing_x/y`，无法从库中确认每条事件对应哪辆车。
- 视频中 108s 红色双层巴士、118s 白色轿车的类别标签在遮挡前后跳变；类别票只在来车侧累计（`traffic_count.py:93-98`），遮挡时可能把巴士记成 Private Car、轿车记成 Franchised Bus，导致某一类计数看起来漏了，但总计数未必漏。
- NvDCF 在密集/遮挡时可能合并或切换 ID；`LineCounter` 按 track_id 保存状态，新 ID 若在过线后创建，就没有 crossing，表现为框连续但不计数。`deepstream_weak.py` 只续接弱检测，未处理原生 ID 切换。
- 这些都需要 `track_id` 和过线坐标日志才能证实，不能仅凭视频下结论。

## 修复顺序

1. 先确认统计范围。若所有同向车道都要计数：扩大 ROI 在终点线高度的右边界至右侧车道外缘，再把终点线 B 端延长到新 ROI 内，保持整条线在 ROI 内、方向箭头穿越线；重跑 2 分钟 shadow 验证。若只统计左车道，当前行为是设计如此，不需要改代码。
2. 若扩大标定后同车道仍漏：在事件 payload 增加 `track_id`、`crossing_x`、`crossing_y`、`tracking_epoch`（这些值 `LineCounter` 已算出但 `traffic_api.py:234-236` 丢弃），并给被拒绝的过线加原因计数（线段外、ROI 外、方向不符、ROI 观测不足、ID 切换）。
3. 根据日志再改代码：新 ID 继承最近丢失 ID 的 side/pending/votes；短暂出 ROI 不清零；平滑落地点/加大 deadband；类别票改为过线前后综合或延迟决策。不要先盲调 NvDCF 参数。

## 轨迹视频（2026-12-01 追加）

- `temp/deepstream_245_live_2min_20261201T101628Z/videos/245_counted_trails.mp4`：在 `245_counted.mp4` 上叠加最近 2.5 秒的车辆落地点轨迹。
- 生成方法：在成片视频上先去除绿色检测框/标签并裁剪到 ROI，再用 YOLO+ByteTrack 重新检测跟踪；轨迹不是原始 NvDCF 的 `track_id`，遮挡或驶出 ROI 会提前结束。
- 生成脚本：`analysis/add_trails_v2.py`；未去框的旧版保留在 `analysis/245_counted_trails_v1.mp4`。
- 该视频仅用于目视检查，计数仍以 `counts/` 中的 Shadow SQLite 事件为准。
- 2026-12-01 10:45 后 shadow 已被 258 classroi 测试接管；245 的目录和数据已冻结。

## 交点视频（2026-12-01 追加）

- `temp/deepstream_245_live_2min_20261201T101628Z/videos/245_counted_trails_cross.mp4`：在轨迹视频上标出轨迹与终点线 A–B 的交点，每个交点保留 3 秒。
- 标记样式：黄色环 + 十字 + `EST`；`EST` 表示轨迹在终点线附近丢失后，用最后 5 个点线性外推得到交点。红色 `OUT` 表示交点在线段/ROI 外（本次 28 个均为 EST，且都在线段+ROI 内）。
- 完整坐标：`analysis/crossings.json`；生成脚本 `analysis/add_trails_cross.py`，大标记由 `analysis/big_markers.py` 叠加。
- 由于原视频没有保存原始 NvDCF 的框坐标/`track_id`，这些交点是重检测轨迹的结果，不是原始计数事件；要得到精确过线点，需要下次 shadow 落库 `track_id`、框坐标和 `crossing_x/y`。

## 未验证项

- 未做逐 track_id 日志，ID 切换是推断。
- 未人工逐车核验 17 次事件的分类正确性。
- 视频是预览采样（6.96 FPS），不是全部推理帧；计数以 SQLite 事件为准。
- 轨迹为重新检测结果，未与原始 NvDCF ID 逐一对应；大车/遮挡时轨迹可能缺失或提前结束。
