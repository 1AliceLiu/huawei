# V/C 与 15 分钟流量指标：开发记录

- 日期：2026-12-09
- 范围：`GET /api/traffic/counts` 的 PCU、容量映射、`v/c`、15 分钟 `veh/h` / `pcu/h` / `v/c`
- 状态：代码和测试完成；**2026-12-09 15:28 已上线生产**（`huawei-traffic:vc-20261209`）
- 证据：`debug_sum/2026-12-09/skp_pcu_evidence_20261209/evidence.md`；TPDM V2/V4、TIA Appendix Ia 8 已核对

## 1. 需求与口径

`v/c = 实际流量 / 通行能力`。分母用实际条件下的容量，不用理论最大值：

- 高速路：TIA 的 8,200 pcu/h/方向（L9/L10），或 Table 2.4.1.1 设计流量换算。
- 信号路口：`S × g / C_cycle`；筛查时按每车道 850 pcu/h，2/3 车道取 1,700 / 2,600。
- 回环路：`Q_E = K(F − fc·qc)`；筛查时两车道入口取 2,000 pcu/h。
- PCU 可以相除，但分子分母必须同一套系数；回环公式的 `1 HGV=2 pcu` 与 PCU 表的 2.8 不能混用。

## 2. 摄像头容量映射

实现位置：`pcu.py` 的 `CAPACITIES`；说明：`docs/camera_capacity_mapping.md`。

| 设施 | cam | 内部容量 (pcu/h) |
|---|---|---:|
| 红绿灯，2 车道 | cam2751、cam2981、cam2750、cam2743、cam2761、cam2760 | 1,700 |
| 红绿灯，3 车道 | cam2748、cam2744 | 2,600 |
| 回环路，两车道入口 | cam3149、cam3151、cam2756、cam3150 | 2,000 |
| 高速 Dual 3-lane | cam2763、cam2762 | 5,400 |

这些是筛查值，不是最终设计容量。信号实际配时、J15 逐入口几何拿到后需要替换。

## 3. API 改动

### 3.1 普通 counts

`GET /api/traffic/counts` 的 camera 对象：

- 原有 `pcu` 保留。
- 已配置容量的 cam 增加 `"v/c": round(pcu / 内部容量, 3)`。
- 不返回 `capacity_pcu`。
- 未配置容量：不返回 `v/c`，启动时 `[vc] WARNING missing capacity mapping`。
- `EventStore.counts()` 和 webhook payload 不变。

### 3.2 15 分钟模式

`GET /api/traffic/counts?start=...&end=...&interval=15m`：

- 必须同时提供 `start`/`end`。
- 一整天返回 96 个桶；空桶返回 0。
- 桶按 UTC 的 `00/15/30/45` 对齐；香港 UTC+8 与本地时刻对齐。
- 每个 camera 增加 `veh/h`、`pcu/h`、`intervals[]`。
- 每个桶包含 `start`、`end`、`duration_s`、`partial`、`total`、`pcu`、`veh/h`、`pcu/h`、`v/c`。
- 桶内不重复返回分类 `counts`；camera 顶层仍保留整窗口分类汇总。
- 首尾不完整桶 `partial=true`，按实际 `duration_s` 归一化。
- `v/c` 在 interval 模式下用 `pcu/h` 计算；普通模式仍用窗口 `pcu`。

公式：

```text
veh/h = total × 3600 / duration_s
pcu/h = pcu   × 3600 / duration_s
v/c   = pcu/h / 内部容量
```

## 4. 改动文件

新增：

- `pcu.py`：PCU 系数、`CAMERA_SETS`、`CAPACITIES`、`capacity()`、`vc()`、`missing_capacity()`
- `tests/test_pcu.py`
- `docs/pcu_calculation_rules.md`
- `docs/vc_calculation_rules.md`
- `docs/camera_capacity_mapping.md`

修改：

- `traffic_api.py`：`_add_pcu()`、`_add_intervals()`、`EventStore.interval_counts()`、counts 查询参数
- `tests/test_traffic_api.py`
- `realtime_web.py`、`deepstream_worker.py`：启动时检查缺容量映射
- `docs/traffic_api.md`、`docs/traffic_api_customer.md`

未触碰本次任务之外的既有工作区改动（README、docker、标定等）。

## 5. 验证

实际执行：

```bash
PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -p 'test_pcu.py' -v
# 9 tests OK

PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -p 'test_traffic_api.py' -q
# 26 tests OK

.venv/bin/python -m py_compile pcu.py traffic_api.py realtime_web.py deepstream_worker.py
# OK
```

覆盖点：

- 14 个 cam 的容量映射。
- `pcu` / `v/c` 字段。
- `capacity_pcu` 不再返回。
- 15 分钟桶：2 个桶、小时流率、`v/c`、空桶、部分桶。
- 一整天 96 个桶。
- 非法 `interval`、缺少 `start/end` 返回 400。
- `EventStore` / webhook payload 不含新字段。

全量测试曾执行 109 项，108 通过；`test_deepstream_weak` 因环境缺 `gi` 模块失败，与本次改动无关。

## 6. 未完成 / 风险

- **已部署**：2026-12-09 15:28 上线 `huawei-traffic:vc-20261209`；上线记录见 §11。
- **未做后台推送**：当前是客户 GET 查询时按 15 分钟聚合；不是服务器每 15 分钟主动推送。若客户要求 push，需要另加定时任务/webhook。
- **容量是筛查值**：J14/J16 实际信号配时、J15 逐入口几何未测量。
- **PCU 窗口**：普通 counts 的 `pcu` 不自动按小时归一化；只有 1 小时高峰窗口的 `v/c` 才是标准值。`interval=15m` 已按小时归一化。
- **回环口径**：回环 `pcu` 用 PCU 表 2.8，容量 2,000 来自 Appendix 2 的 1 HGV=2 pcu；重型车比例高时 `v/c` 会偏高。
- **性能**：一整天 14 路 × 96 桶的响应约数百 KB；未做百万级压力测试。

## 7. 回滚

代码改动为增量，无数据库 schema/迁移，无生产写入：

- 回滚 API：恢复 `traffic_api.py`、`realtime_web.py`、`deepstream_worker.py`、`pcu.py` 及测试/文档到改动前版本。
- 已保留的备份：`temp/pcu_phase1_backup_20261209_1130/`。
- 部署前无 schema/数据回滚需求；上线记录见 §11。

## 8. 后续

1. 经授权后重建 worker 镜像并部署，验证线上 `v/c` 和 `interval=15m`。
2. 测量 J14/J16 信号配时、J15 入口几何，替换筛查容量。
3. 确认客户是拉取（当前方案）还是需要每 15 分钟主动推送。

## 9. 追加：真实 cam 映射、常驻 15 分钟指标、webhook

> 更正：本节取代前文第 3、5 节中“`interval` 必须带 `start/end`”“普通 counts 的 `v/c` 用窗口 `pcu`”“webhook 不带指标”等早期口径。以本节为准。

用户补充了线上 14 路 RTSP 与真实名称的对应关系，并要求：

- `v/c`、`veh/h`、`pcu/h` 不需要 `intervals` 也存在；
- 这三个指标始终按 15 分钟更新；
- `intervals` 只在 `interval=15m` 查询时额外返回；
- webhook 推送也包含这三个指标，其他计数更新逻辑不变。

### 9.1 cam 映射

新增 `pcu.py`：

- `CAMERA_NAMES`：RTSP URL → 显示名 `T2762` 等 14 路
- `CAMERA_ALIASES`：线上流 basename / T 号 → 内部 key，例如 `14256 → 2762`、`13163 → 3150`
- `camera_key()` 去掉 `cam` / `T` 前缀并应用别名

当前映射：

| 显示名 | 线上流 | 设施 | 内部容量 |
|---|---|---|---:|
| T2762 | 14256 | 高速 Dual 3 | 5,400 |
| T2763 | 14258 | 高速 Dual 3 | 5,400 |
| T2761 | dahua1003293 | 信号 2 车道 | 1,700 |
| T2760 | 14254 | 信号 2 车道 | 1,700 |
| T2744 | 14253 | 信号 3 车道 | 2,600 |
| T2743 | 14251 | 信号 2 车道 | 1,700 |
| T2750 | dahua1003243 | 信号 2 车道 | 1,700 |
| T2751 | dahua1003241 | 信号 2 车道 | 1,700 |
| T2748 | 14245 | 信号 3 车道 | 2,600 |
| T2981 | 1313 | 信号 2 车道 | 1,700 |
| T3151 | 13214 | 回环两车道入口 | 2,000 |
| T3150 | 13163 | 回环两车道入口 | 2,000 |
| T3149 | 13162 | 回环两车道入口 | 2,000 |
| T2756 | 13292 | 回环两车道入口 | 2,000 |

`realtime_web.py` 和 `deepstream_worker.py` 改用 `CAMERA_NAMES` 生成显示名。

历史 `events` payload 里的 `camera_name` 不被改写；新事件使用 T 名。`counts` 使用当前配置的 T 名，按 `camera_id` 关联。

### 9.2 15 分钟指标语义修正

- 每个 camera 始终返回 `veh/h`、`pcu/h`、`v/c`，取最后一个**完整**间隔。
- 查询参数 `intervals` 支持 `Nmin`、`Nm`、`Nh` 或裸分钟数，范围 1 分钟–24 小时；默认 15 分钟；`interval` 是等价别名。
- `intervals` 可单独使用；单独使用时 `intervals[]` 只含最新 1 个桶。
- 带 `start`/`end` 时，`intervals[]` 返回指定时间段内逐间隔桶；桶宽随 `intervals` 变化（15 分钟一天 96 个、30 分钟 48 个、1 小时 24 个）。
- 不再要求必须同时提供 `start`/`end`。
- 不再返回顶层 `interval` 字段。
- 未配置容量的 cam 不返回这三个字段。
- `_latest_interval_bounds()` 按请求的间隔取范围末尾或当前时刻前的最后一个完整桶；短于一个间隔的查询回退到实际范围。

### 9.3 webhook

`traffic_push.py`：

- `CountsPublisher` 新增可选 `pcu_calculator` 和 `latest_bounds`。
- 推送快照增加 `veh/h`、`pcu/h`、`v/c`；不增加 `pcu`。
- 推送默认按 15 分钟桶；API 的 `intervals` 参数只改查询返回，不改推送间隔。
- 指标每次推送按最后一个完整 15 分钟桶计算；未做指标缓存，保证边界后晚到事件能被计入。
- 同一 `revision` 可能因指标更新而重发。

`scripts/receive_traffic_counts.py`：

- 同 `revision`、核心 counts 不变、仅 15 分钟指标变化时接受并覆盖，不再 409。

### 9.4 追加验证

```bash
PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -p 'test_pcu.py' -q
# 11 tests OK

PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -p 'test_traffic_api.py' -q
# 26 tests OK

PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -p 'test_traffic_push.py' -q
# 5 tests OK

.venv/bin/python -m py_compile pcu.py traffic_api.py traffic_push.py realtime_web.py deepstream_worker.py scripts/receive_traffic_counts.py
# OK
```

覆盖：14 路容量映射、T/流名别名、可配置 intervals（5/15/30 分钟、1 小时）、无 intervals 时的指标、部分桶、96 桶、webhook 指标、同 revision 指标更新。

### 9.5 追加状态

- 已于 2026-12-09 15:28 上线 `huawei-traffic:vc-20261209`；见 §11。
- 未测量信号配时和回环几何，容量仍为筛查值。
- 未做后台定时任务：API 和 webhook 都是在查询/推送时聚合；webhook 指标每 15 分钟更新。

## 10. 1 分钟实时抽样（cam 3150 / T3150）

- 时间：2026-12-09 07:18:00–07:19:00 UTC（北京时间 15:18–15:19）
- cam：3150（新显示名 T3150），回环路两车道入口，筛查容量 2,000 pcu/h
- 线上旧镜像实际返回：`total=24`、`pcu=35`
- 按新代码 `intervals=1min` 计算：`veh/h=1440`、`pcu/h=2100`、`v/c=1.05`
- 非零类别：HGV 5、LGV 2、Light Bus 1、Private Car 11、Taxi 2、Van 3

结论：这一分钟按 2,000 pcu/h 筛查容量已超过 1.0；1 分钟粒度波动大，不能直接当作 15 分钟平均负荷。线上旧镜像尚未返回新字段。

## 11. 上线记录（2026-12-09）

- 变更编号：`CHG-20261209-001`
- 旧镜像：`huawei-traffic:pcu-phase1-20261209`，container `314b950ddd0b8f697ab5e1d813acf71b6d451f5175c61826857ca33ada18adf5`
- 新镜像：`huawei-traffic:vc-20261209`，image `sha256:59b8233b6d2ef807bb171894416a78f66955a7f5ef1d52120d5e376990cf8e8a`
- 新 container：`a81dc321ca603214a98e92e6860bd15c19fb775341121fa5ef0632b059a9da03`
- 应用时间：`2026-12-09T15:28:39+08:00`
- 只重建 worker；gateway 未重建，保持 healthy。
- 数据：同一 `docker/data/events.sqlite3`，未清空、未改 schema，`COUNTING_SINCE` 未变。
- 验证：worker/gateway healthy；公网 gateway 实际返回 `veh/h`、`pcu/h`、`v/c`、`intervals`；14 路名称已为 T 名称。
- 证据目录：`logs/2026-12-09/worker_vc_15m/`
- 回滚：`docker/.env` 的 `HUAWEI_IMAGE` 改回旧 tag，`docker compose up -d --no-deps worker`。

上线后抽样：T3150 `15:00–15:30` + `intervals=15min` 返回 2 个 900 秒桶，桶 total 337/345，顶层 `veh/h=1380`、`pcu/h=1864`、`v/c=0.932`。

