# 大华 0x40c raw Base64 解析

- 来源：`dahua-radar/raw-events-2026-12-16.jsonl`
- 记录：`alarmTypeHex=0x40c`（1036），`raw.struct=UNKNOWN_MEMORY_0x40c`，`raw.size=32768`；当前文件中有 2 条带 raw 的记录（第 730、1637 行），结构体字节均由 `raw.data` Base64 解码，长度 32768 字节。
- 脚本：`scripts/parse_dahua_raw_0x40c.py`
- 输出：
  - `line730.json`（用户指出的第 730 行）
  - `line1637.json`
  - `all_0x40c_raw.json`

## 关键字段（解码结果）

| 偏移 | 类型 | 字段判读 | 第 730 行（11:40 事件） | 第 1637 行（13:52 事件） | 依据 |
|---:|---|---|---|---|---|
| 176..200、204 | 7×uint32 + uint32 | 事件时间 | `2026-12-16 11:40:11.337`，raw timestamp `1797421211` | `2026-12-16 13:52:39.955`，raw timestamp `1797429159` | 与各自事件图片 OSD 时间一致 |
| 136 | char[16] | 事件大类 | `TrafficEvent` | `TrafficEvent` | ASCII 固定串 |
| 1764 | char[96] | 事件类型 | `TrafficSmallDisplacement` | `TrafficSmallDisplacement` | 同 0x106 raw 的 `TrafficOverSpeed` 位置模式 |
| 1860 | char[64] | 事件类型简称 | `SmallDisplacement` | `SmallDisplacement` | ASCII 固定串 |
| 1760 | int32 | 速度（推断，km/h） | `4` | `10` | 0x106 raw 同相对位置 2784 = event.speed 90，位于类型字符串前 |
| 252 | char | 车辆标志/标识（同 0x106 布局字段） | `Plate` | `Unknown` | 同行偏移与 0x106 对应 |
| 480（备用 1632） | char[64] | 车牌号 | `<REDACTED_PLATE_2>` | 空 | 字符串内容；0x106 同位置为 `<REDACTED_PLATE_1>` |
| 608（备用 1664） | char[64] | 车牌地区/类型 | `Hongkong` | 空 | 0x106 同位置与 event.plateType 对应 |
| 944 | char[64] | 目标类别 | `Vehicle` | `Vehicle` | 字符串内容 |
| 1172 | char[64] | 车辆品牌 | `Unknown` | `Unknown` | 0x106 同位置为 `Honda` |
| 1300 | char[64] | 车辆类型 | `Unknown` | `Unknown` | 0x106 同位置为 `SaloonCar` |
| 1696 | char[64] | 车牌颜色 | `Yellow` | `Unknown` | 0x106 同位置为 `White`，对应 event.plateColor |
| 1728 | char[64] | 车身颜色 | `Unknown` | `Unknown` | 0x106 同位置为 `White`，对应 event.vehicleColor |
| 1988 | char[64] | 设备序列号/编号 | `BL08CC1RAJ00187` | 同左 | 0x106/0x16 raw 同串 |
| 2500 | char[64] | 点位/区域代码（推断） | `SWR` | `SWR` | 多结构体同位置出现 |
| 2564 | char[64] | 行驶方向 | `Approach` | `Approach` | 0x106 同字段与 event.drivingDirection 对应 |
| 2820 / 3076 | GBK 文本 | 中文方向/备注串 | `驶入本地` / `离开本地` | 同左 | GBK 解码 |
| 3692 | GBK 文本 | 事件描述/状态 | `车辆缓行` | `车辆缓行` | GBK 解码 |
| 3612、6524 | 7×uint32 | 重复事件时间（无毫秒） | `2026-12-16 11:40:11.000` | `2026-12-16 13:52:39.000` | 同日期字段结构 |
| 152 / 6560 | uint32 | 事件关联 ID（重复出现） | `1475801377` | `835137393` | 两处值相同 |
| 172 | float32 | 未确认常量/浮点字段 | `41.000904` | `41.001812` | 0x106 同相对位置约 41.001 |
| 1080..1092、1520..1532 | 4×int32 | 候选矩形坐标 | `[4472,520,4600,696]`、`[2236,204,2300,254]` | `[4464,312,4616,640]`、`[2232,144,2308,238]` | 归一化坐标样式，具体框含义未确认 |
| 3596..3604 | 3×uint32 | 颜色三元组（未确认） | `[254,254,252]` | 同左 | 连续 RGB 样式数值 |
| 其余区域 | — | 未稳定映射 | — | — | 含未初始化/相邻内存片段（见下） |

## 注意

- 第 730 行 raw 在偏移 `14256` 开始出现一段与事件无关的 JSON 片段（`snapManager.ackUpload`、`ClientIP=192.168.1.23` 等）；第 1637 行 raw 在 `12000-14300` 附近出现 `SmokeConf/Gender/SunShade/SafeBelt` 等零散字符串和大量无规律字节。这些区域与事件语义不相关，判断为 32768 字节内存拷贝中的未初始化/相邻堆内存，解析器没有把它们当作事件字段。
- 偏移未在官方的 `DEV_EVENT_TRAFFIC_SMALL_DISPLACEMENT_INFO` 定义中核对；上述车辆字段和 `speed` 由同批次 0x106 结构体布局及实际值对照推断，`vehicleLogo/locationCode/candidateRects` 等命名需以官方头文件最终确认。
- 设备原始时间字段以本地时间分量存储；raw timestamp 整数若直接按 UTC 格式化也会显示同一壁钟时间，不能按普通 UTC 时间理解，应以 `eventTime` 分量/图片 OSD 为准。
