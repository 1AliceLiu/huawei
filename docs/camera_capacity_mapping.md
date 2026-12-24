# 摄像头容量映射（v/c 筛查）

- 版本：2026-12-09
- 用途：内部容量表用于计算 `GET /api/traffic/counts` 的 `v/c` 字段；容量值本身不返回给客户端
- 容量来源：`docs/vc_calculation_rules.md` §7 的粗略容量，四舍五入后的筛查值
- 这些值不是最终设计容量；J14/J16 的实际配时、J15 的入口几何拿到后应替换

## 1. 映射表

| 显示名 | 线上流 basename | 设施 | 车道 | 内部容量 (pcu/h) | 说明 |
|---|---|---|---:|---:|---|
| T2762 | 14256 | 高速 Dual 3-lane | 3 | 5,400 | 4,700 veh/h × 1.15 |
| T2763 | 14258 | 高速 Dual 3-lane | 3 | 5,400 | 同上 |
| T2761 | dahua1003293 | 红绿灯进口道 | 2 | 1,700 | 2 车道 × 约 850 |
| T2760 | 14254 | 红绿灯进口道 | 2 | 1,700 | |
| T2744 | 14253 | 红绿灯进口道 | 3 | 2,600 | 3 车道，1 近 + 2 非近 |
| T2743 | 14251 | 红绿灯进口道 | 2 | 1,700 | |
| T2750 | dahua1003243 | 红绿灯进口道 | 2 | 1,700 | |
| T2751 | dahua1003241 | 红绿灯进口道 | 2 | 1,700 | |
| T2748 | 14245 | 红绿灯进口道 | 3 | 2,600 | |
| T2981 | 1313 | 红绿灯进口道 | 2 | 1,700 | |
| T3151 | 13214 | 回环路 | 2 车道入口 + 回环路 | 2,000 | 两车道入口 + 两车道环内 |
| T3150 | 13163 | 回环路 | 2 车道入口 + 回环路 | 2,000 | 同上 |
| T3149 | 13162 | 回环路 | 2 车道入口 + 回环路 | 2,000 | 同上 |
| T2756 | 13292 | 回环路 | 2 车道入口 + 回环路 | 2,000 | 同上 |

- `CAMERA_NAMES`：RTSP URL → 显示名（`pcu.py`）
- `CAMERA_ALIASES`：线上流 basename / T 号 → 内部数字 key（`pcu.py`）
- `camera_key()` 会去掉 `cam` / `T` 前缀，并把 `14256` 等别名映射到 `2762` 等内部 key。

## 2. 口径

```text
v/c = pcu/h / 内部容量
```

- `pcu` 沿用 `docs/pcu_calculation_rules.md` 的系数集。
- 不传 `start`/`end` 时，`pcu`、`v/c`、`veh/h`、`pcu/h` 统一按过去 1 小时滚动窗口计算（截至最近已结束的 15 分钟整点，每 15 分钟更新）；传 `start`/`end` 时 `pcu`/`total` 按查询窗口、`v/c`/`veh/h`/`pcu/h` 按范围内最后一个完整间隔，`intervals` 可修改分桶间隔。
- `intervals` 支持 `Nmin`、`Nm`、`Nh` 或裸分钟数（1 分钟–24 小时，默认 15 分钟，`interval` 为别名）；API 按该间隔返回每个桶的 `veh/h`、`pcu/h` 和 `v/c`，首尾不完整桶按实际 `duration_s` 归一化。
- `v/c` 四舍五入到 3 位小数。
- 未配置容量的 cam：API 不返回 `v/c`、`veh/h`、`pcu/h`，启动时输出 `[vc] WARNING missing capacity mapping`。
- 查询 API 和 webhook 推送都包含 `veh/h`、`pcu/h`、`v/c`；不传时间参数和 webhook 均按过去 1 小时滚动窗口每 15 分钟更新；累计 `total`/`counts` 快照逻辑不变。

## 3. 注意

1. **信号 cam**：1,700 / 2,600 是 90s 周期、2 相位、W≈3.25m 的筛查值。实际配时不同，容量会变。
2. **回环 cam**：2,000 是单个两车道入口在 qc≈1,000–1,400 时的中值；qc 越低容量越高，单车道入口容量更低。若一个 cam 实际覆盖两个独立入口，容量应相加或按入口拆分计算。
3. **摄像头覆盖范围**：如果 cam 只拍一条车道，应改用单车道容量；如果同时拍到入口和环内，`pcu` 可能包含环内流量，`v/c` 只能作为指示值。
4. **回环 PCU 口径**：回环 cam 的 `pcu` 使用 `docs/pcu_calculation_rules.md` 的 Roundabout 系数（HGV/Bus = 2.8），而 2,000 容量来自 Appendix 2 的 `1 HGV = 2 pcu` 口径。重型车比例高时 `v/c` 会偏高；严格计算需统一口径，见 `docs/vc_calculation_rules.md` §4.5。
5. **高速 cam**：5,400 pcu/h/方向 是 Dual 3-lane 的筛查值；若按 TIA 的 8,200 口径，Dual 4-lane 应单独配置。

## 4. 实现位置

- 容量与名称映射：`pcu.py` 的 `CAPACITIES`、`CAMERA_NAMES`、`CAMERA_ALIASES`
- API 字段：`traffic_api.py` 的 `_add_pcu`、`_add_latest_metrics`、`_add_intervals`
- 推送字段：`traffic_push.py` 的 `CountsPublisher`
- 接收端同 revision 指标更新：`scripts/receive_traffic_counts.py`
- 测试：`tests/test_pcu.py`、`tests/test_traffic_api.py`、`tests/test_traffic_push.py`
- 接口说明：`docs/traffic_api.md`、`docs/traffic_api_customer.md`
