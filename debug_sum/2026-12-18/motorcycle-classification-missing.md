# Motorcycle 未被分类的原因

- 日期：2026-12-18（Asia/Hong_Kong）
- 适用版本：生产 `classifier` 镜像 `huawei-traffic:cartype-delay-20261218`
- 涉及文件：`radar_classifier.py`、`radar_classifier_core.py`、`docker/data/radar_classification/`

## 结论

不是车型映射或状态机丢类：分类器可以把 `Vehicle` 对象分类为 `Motorcycle`。当前生产无 Motorcycle 替换结果，是两层过滤叠加：

1. 全息侧两轮车/路边目标多数不是可分类输入：`objectType` 只有 `Vehicle`/`Human`/`NonMotor`，没有 `Motorcycle`；`NonMotor`（13 时 76,319 个）中 65,498 个 `lane=255`，先在 `clean_objects` 被判 `invalid_lane`；其余 10,821 个有车道，但分类器只处理 `objectType=="Vehicle"` 的融合目标，仍被判 `non_vehicle`，不会替换。
2. 实时视频模型对 2653 辅流几乎不输出高置信 Motorcycle：生产推理 `conf=0.25`（`radar_classifier.py:159`），后续计票还要求 `conf>=0.60`（`MIN_VOTE_CONF`）、框宽>=16/高>=24、同轨连续两票。抽样 40 帧（5Hz，conf=0.25）0 个 Motorcycle；抽 1 帧放宽到 conf=0.05 仅见 1 个 roadside 候选 `conf=0.138`，低于生产入口阈值。

## 证据

- 生产分类索引（2026-12-18 全部 `holo-classification-*.jsonl`）：295,760 条替换记录，车型分布无 `Motorcycle`（也无 `Container`）：
  `Private Car 142100, Franchised Bus 55097, Taxi 29301, LGV 25855, PLB GMB 21612, MGV 6402, Van 5270, Light Bus 5202, Coach 3896, HGV 1025`。
- `status.json`（14:04）：`objects_total=1600045`，`filter_reasons.invalid_lane=855260`，`non_vehicle=18904`。
- 13 时全息对象类型：`Vehicle 440067`, `Human 86601`, `NonMotor 76319`；`NonMotor` 中 lane=255 65,498，lane 有效 10,821（其中融合且有有效视频 ID 5,043）。
- 合成闭环验证（`BypassClassifier.process_record`）：`Vehicle + lane=1 + 融合 + cls=6 + conf=0.95` 两帧可输出 `provisional→confirmed Motorcycle` 并替换 `carType`；`Vehicle+lane=255` 返回 `invalid_lane`；`NonMotor+lane=1/255` 返回 `non_vehicle`/`invalid_lane`。
- 实时 RTSP 探针：`rtsp://192.168.1.19:8554/Radar_Vision_2653_sub` 40 帧 conf=0.25 无 Motorcycle；单帧 conf=0.05 只有一个 Motorcycle 候选 `conf=0.138`、框 `[331.2, 308.0, 357.3, 352.7]`，位于画面左侧路缘（非机动车道/路侧）。

## 可执行方向

- 先确认业务口径：设备把真实摩托车上报为 `NonMotor` 还是 `Vehicle`。若是 `NonMotor`，需扩展 `radar_classifier_core.py` 的清洗/计票资格并单独制定非机动车(自行车)与摩托车的区分策略，不能直接放开全部 `NonMotor`（会引入自行车误报）。
- 模型侧：Motorcycle 在当前 2653 辅流小目标/路侧场景置信度不足，需要补样微调或单独验证类别阈值；不建议直接把全局 0.60 降到 0.138，现场单帧候选即来自路侧低置信目标。
- 当前未修改生产代码或阈值；仅诊断。
