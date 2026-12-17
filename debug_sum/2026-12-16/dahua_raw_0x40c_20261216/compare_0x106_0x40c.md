# 0x106 超速 vs 0x40c 未知事件结构对照

数据：`raw-events-2026-12-16.jsonl` 第 1386 行（`DEV_EVENT_TRAFFIC_OVERSPEED_INFO`，23816 字节）与第 730 行（`UNKNOWN_MEMORY_0x40c`，32768 字节）。0x106 的偏移通过 10 条 0x106 raw 记录与提供方 `event` 字段逐值匹配确认。

## 直接套用 0x106 偏移读取 0x40c 的结果（同偏移）

| 0x106 偏移 | 0x106 字段/值 | 0x40c 同偏移读取值 | 是否对应 |
|---:|---|---|---|
| 144..172 | eventTime `2026/12/16 12:27:16.113` | 字符串 "vent"、0、ID、1、1、337、... | 否 |
| 180 | eventId=4 | 12 | 否 |
| 184 | lane=3 | 16 | 否 |
| 328..340 | bbox `[6064,6752,6216,6880]` | 0 | 否 |
| 420 | plateNumber `<REDACTED_PLATE_1>` | 空 | 否 |
| 548 | plateType `Hongkong` | 空 | 否 |
| 1240 | vehicleType `SaloonCar` | 空 | 否 |
| 1616 / 2784 | speed=90 | 0 | 否 |
| 2688 / 2720 / 2752 | Hongkong / White / White | 空 | 否 |
| 3588 | drivingDirection `Approach` | 空 | 否 |
| 7016 / 7024 | GPS 114.1289 / 22.4987 | 0.0 | 否 |

结论：**不能把 0x40c 直接当作 `DEV_EVENT_TRAFFIC_OVERSPEED_INFO` 反序列化，结构体偏移不兼容。**

## 字段内容对应的偏移（需要 shift）

| 字段 | 0x106 偏移 | 0x40c 偏移 | shift | 值（0x106 / 0x40c） |
|---|---:|---:|---:|---|
| 事件时间结构 | 144 | 176 | +32 | 12:27:16.113 / 11:40:11.337 |
| 浮点字段 41.001 | 140 | 172 | +32 | 41.0012 / 41.0009 |
| vehicleLogo | 192 | 252 | +60 | Plate / Plate |
| plateNumber（副本） | 420 | 480 | +60 | <REDACTED_PLATE_1> / <REDACTED_PLATE_2> |
| plateType（副本） | 548 | 608 | +60 | Hongkong / Hongkong |
| objectCategory | 884 | 944 | +60 | Vehicle / Vehicle |
| vehicleBrand（副本） | 1112 | 1172 | +60 | Honda / Unknown |
| vehicleType（副本） | 1240 | 1300 | +60 | SaloonCar / Unknown |
| plateNumber 主字段 | 2656 | 1632 | -1024 | <REDACTED_PLATE_1> / <REDACTED_PLATE_2> |
| plateType 主字段 | 2688 | 1664 | -1024 | Hongkong / Hongkong |
| plateColor | 2720 | 1696 | -1024 | White / Yellow |
| vehicleColor | 2752 | 1728 | -1024 | White / Unknown |
| speed | 2784 | 1760 | -1024 | 90 / 4 |
| eventTypeName | 2788 | 1764 | -1024 | TrafficOverSpeed / TrafficSmallDisplacement |
| eventTypeNameShort | 2884 | 1860 | -1024 | OverSpeed / SmallDisplacement |
| deviceSerial | 3012 | 1988 | -1024 | BL08CC1RAJ00187 / 同 |
| locationCode | 3524 | 2500 | -1024 | SWR / SWR |
| drivingDirection | 3588 | 2564 | -1024 | Approach / Approach |
| vehicleBrand 主字段 | 4368 | 3344 | -1024 | Honda / Unknown |
| GPS | 7016/7024 | 0x40c 对应位置为 0 | — | 0x40c 未填充 GPS |

## 判断

0x40c 与 0x106 **不是同一个结构体布局**：头部时间偏移差 32 字节，车辆信息前半段偏移差 60 字节，后半段差 -1024 字节。但字段内容和顺序高度对应，说明两者共用/嵌套了同类的车辆信息字段，0x40c 是另一种事件结构（内容指向 `TrafficSmallDisplacement`），不能直接用 `DEV_EVENT_TRAFFIC_OVERSPEED_INFO` 的固定偏移解析。
