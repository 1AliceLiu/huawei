# PCU 流量计算规则

- 版本：2026-12-09
- 系数来源：**Table 2.5.4.1 Passenger Car Units (pcu)**（用户提供截图）
- 用途：把每个摄像头（cam）的 12 类车辆计数换算为 PCU 流量
- 计算口径：按 cam 指定的系数集逐类相乘后求和

## 1. 计算公式

```text
PCU(cam) = Σ (N_i × k_i)
```

- `N_i`：该 cam 在统计窗口内第 `i` 类车的数量
- `k_i`：该 cam 所用系数集下，第 `i` 类车对应的 PCU 系数
- 结果单位为 **pcu**（若 `N_i` 是每小时数量，则结果为 **pcu/h**）

不要先把不同 cam 的车辆数相加再套系数；每个 cam 按自己的系数集单独计算。

## 2. 车辆类别映射

模型的 12 个类别（`classes.json`）与表内车种的对应关系：

| 模型类别 | 表内车种 | 说明 |
|---|---|---|
| Private Car | Private Car, Taxi | 1.0 |
| Taxi | Private Car, Taxi | 1.0 |
| Van | Light Van | 用户指定：light van = Van |
| LGV | Light Goods Vehicle | |
| MGV | Medium Goods Vehicle | |
| HGV | Heavy Goods Vehicle | |
| Container | Tractor unit | 用户指定：tractor unit = Container |
| PLB GMB | Bus | 用户指定：bus = Franchised Bus / Coach / PLB |
| Franchised Bus | Bus | 同上 |
| Coach | Bus | 同上 |
| Light Bus | Light Bus | 不并入 Bus，按表内 Light Bus 行 |
| Motorcycle | Motor Cycle Motor Scooter | |

不在上表的类别（如 background）不计入，并在日志中记 warning。

## 3. 系数总表

> Urban / Rural 两列在表中分 Ave（平地）与 Hilly（坡地）；Roundabout 与 Traffic Signal Design 不分地形。
> 对表中未分地形的车种，Ave 与 Hilly 取同一值。

| 模型类别 | 表内车种 | Urban Ave | Urban Hilly | Rural Ave | Rural Hilly | Roundabout | Traffic Signal Design |
|---|---|---:|---:|---:|---:|---:|---:|
| Private Car | Private Car, Taxi | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 |
| Taxi | Private Car, Taxi | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 |
| Van | Light Van | 1.1 | 1.1 | 1.1 | 1.1 | 1.1 | 1.1 |
| LGV | Light Goods Vehicle | 1.5 | 1.5 | 1.5 | 1.5 | 1.5 | 1.5 |
| MGV | Medium Goods Vehicle | 2.0 | 3.0 | 2.0 | 3.0 | 2.8 | 1.75 |
| HGV | Heavy Goods Vehicle | 2.5 | 3.0 | 2.5 | 3.0 | 2.8 | 1.75 |
| Container | Tractor unit | 2.5 | 3.0 | 2.5 | 3.0 | **待定**（默认 2.8） | **待定**（默认 1.75） |
| PLB GMB | Bus | 2.5 | 3.0 | 2.5 | 3.0 | 2.8 | 2.0 |
| Franchised Bus | Bus | 2.5 | 3.0 | 2.5 | 3.0 | 2.8 | 2.0 |
| Coach | Bus | 2.5 | 3.0 | 2.5 | 3.0 | 2.8 | 2.0 |
| Light Bus | Light Bus | 1.5 | 1.5 | 1.5 | 1.5 | 1.5 | 1.5 |
| Motorcycle | Motor Cycle Motor Scooter | 0.75 | 0.75 | 1.0 | 1.0 | 0.75 | 0.40 |

> **与 v/c 容量公式的口径差异**：TPDM V2 Appendix 2 的迴旋處容量公式自带 `1 HGV = 2 pcu`；本表 **Roundabout** 列的 2.8 用于一般流量换算。两者的流量不能直接相除；用容量公式时按 `docs/vc_calculation_rules.md` §4.5 统一口径。

### 3.1 Container 的空白值

原表 **Tractor unit** 行在 **Roundabout** 和 **Traffic Signal Design** 两列为空白。当前规则默认按 **HGV** 处理：

- Roundabout：`Container = 2.8`
- Traffic Signal Design：`Container = 1.75`

如果业务要求使用 Tractor unit 的 Urban 值（2.5 / 2.5）或其他值，只需修改这一条规则；不要在没有确认的情况下把空白当成 0。

### 3.2 Urban Standard 的地形

Urban Standard 分 Ave / Hilly：

- 默认使用 **Ave**。
- 如果 cam2762 / cam2763 的现场属于坡地，改用 **Hilly** 列：
  - MGV：3.0
  - HGV：3.0
  - Container：3.0
  - Bus（PLB / Franchised Bus / Coach）：3.0
  - 其他车种不变

## 4. Cam 与系数集分配

| 系数集 | Cameras |
|---|---|
| Traffic Signal Design | cam2751, cam2748, cam2981, cam2750, cam2743, cam2744, cam2760, cam2761 |
| Roundabout | cam3150, cam3151, cam2756, cam3149 |
| Urban Standard（默认 Ave） | cam2763, cam2762, radar1（lane-flow 来源 deviceId=2653） |

线上 API 显示 `T2762` 等真实名称；`camera_key()` 会把 `14256` 等流 basename 和 `T2762` 统一映射到内部 key `2762`，具体对照见 `docs/camera_capacity_mapping.md`。

## 5. 计算示例

以 **cam2751（Traffic Signal Design）** 为例：

| 类别 | 数量 N | 系数 k | N × k |
|---|---:|---:|---:|
| Private Car | 100 | 1.0 | 100.0 |
| Taxi | 20 | 1.0 | 20.0 |
| Van | 30 | 1.1 | 33.0 |
| LGV | 10 | 1.5 | 15.0 |
| MGV | 5 | 1.75 | 8.75 |
| HGV | 2 | 1.75 | 3.5 |
| Container | 1 | 1.75（默认 HGV fallback） | 1.75 |
| PLB GMB | 3 | 2.0 | 6.0 |
| Light Bus | 1 | 1.5 | 1.5 |
| Franchised Bus | 2 | 2.0 | 4.0 |
| Coach | 1 | 2.0 | 2.0 |
| Motorcycle | 5 | 0.40 | 2.0 |
| **合计** | | | **197.5 pcu** |

API 的 `pcu` 字段四舍五入为整数：197.5 → **198**。

伪代码：

```python
pcu = sum(counts[cls] * COEFF[coef_set][cls] for cls in CLASSES)
```

## 6. 已确认的口径

1. **Container 在 Roundabout / Traffic Signal Design 的系数**：已确认使用 HGV 的 2.8 / 1.75。
2. **Urban Standard 地形**：已确认默认 Ave；如 cam2762 / cam2763 属坡地，再改用 Hilly。
3. **Light Bus 不并入 Bus**：按表内 Light Bus 行取 1.5。
4. **统计窗口**：本规则只做“车辆数 → PCU”的换算；PCU 是否按小时归一化，取决于输入 `N_i` 的统计窗口。

## 7. API 实现（Phase 1）

- `GET /api/traffic/counts` 的每个 camera 对象新增整数 `pcu`。
- 已配置容量的 cam 还返回：
  - `veh/h`：不传 `start`/`end` 时为过去 1 小时滚动窗口内车辆数（等价小时流率）；传范围时为该范围内最后一个完整间隔的车辆小时流率
  - `pcu/h`：同上口径的 PCU 小时流率（滚动窗口内等于窗口 PCU）
  - `v/c`：`round(pcu/h / 内部容量, 3)`；内部容量不返回
  - 滚动窗口截至最近已结束的 15 分钟整点，每 15 分钟更新。
- 容量映射在 `pcu.py` 的 `CAPACITIES`，说明和来源见 `docs/camera_capacity_mapping.md`。
- 容量是筛查值，不是最终设计值；J14/J16 实际配时、J15 入口几何拿到后应替换。
- 未配置容量的 cam：不返回 `veh/h`、`pcu/h`、`v/c`，启动时输出：
  `[vc] WARNING missing capacity mapping for camera_name=...`
- 计算口径：
  - 不带 `start/end`：`pcu`、`veh/h`、`pcu/h`、`v/c` 使用过去 1 小时滚动窗口内重新聚合的 counts（`total`/`counts` 累计快照保持不变），每 15 分钟整点刷新；
  - 带 `start/end`：`pcu` 用该范围 counts；`veh/h`/`pcu/h`/`v/c` 用该范围内最后一个完整间隔。
- 舍入：`int(total + 0.5)`，即四舍五入到整数。
- `camera_name` 归一化：去掉前导 `cam` / `T`、忽略大小写；`cam3150`、`T3150`、`3150` 视为同一路；线上流名 `13163` 等按 `CAMERA_ALIASES` 映射到对应 T 号。
- 系数集映射在 `pcu.py` 的 `CAMERA_SETS`；系数表在 `pcu.py` 的 `COEFFICIENTS`。
- `laneFlow` 每车道 `pcu` 使用同一 `PcuCalculator` 与该车辆分类加权方式：从该时间段全息 `VehicleInOut` 车辆目标按 `objectId` 去重并按车道汇总分类替换后的 `carType`，再按 `radar1` 的 Urban Standard 系数计算整数 PCU；与 `laneFlow` 一致按过去 1 小时滚动窗口（截至最近已结束的 15 分钟整点）每 15 分钟刷新（webhook 同样携带）。
- 未配置系数的 cam：返回 `pcu: 0`，启动时和首次请求时输出：
  `[pcu] WARNING camera_name=... missing coefficient set`
- webhook：`EventStore.counts()` 保持原样；`CountsPublisher` 在推送快照中增加 `veh/h`、`pcu/h`、`v/c`，这三个字段按过去 1 小时滚动窗口每 15 分钟更新，`laneFlow` 的 `veh`/`pcu` 同窗口。
- `intervals` 支持 `Nmin`、`Nm`、`Nh` 或裸分钟数（1 分钟–24 小时，默认 15 分钟，`interval` 为别名）；可单独使用。单独使用时在最近 1 小时滚动窗口内分桶（默认 15 分钟 4 个桶），带 `start`/`end` 时返回区间内逐间隔桶。每个桶包含 `total`、`pcu`、`veh/h`、`pcu/h`、`v/c`，首尾不完整桶按实际 `duration_s` 归一化。
- 回滚：改动前文件备份在 `temp/pcu_phase1_backup_20261209_1130/`；恢复文件后重建 worker 镜像即可。
