# 北京时间范围查询：已上线

服务器仓库已更新并部署 `huawei-traffic:range-20261203`；worker、gateway均healthy。代码在 `traffic_api.py`，接口说明在 `docs/traffic_api.md`。

## 客户调用

入口：`https://supervisor-cx5200-v5.tailb2db87.ts.net:10000`，请求头沿用 `Authorization: Bearer <原token>`。

```text
GET /api/traffic/counts?start=2026-12-02T00:00:00%2B08:00&end=2026-12-03T00:00:00%2B08:00
GET /api/traffic/events?start=2026-12-02T00:00:00%2B08:00&end=2026-12-03T00:00:00%2B08:00&after=0&limit=1000
```

- counts：每个cam在窗口内的总车辆数 `total`、各类别数量 `counts`；无记录cam为0。
- events：逐车过线时间、摄像头、类别、事件ID等已有明细。后续页用返回的 `next_after`，保持同一窗口；每页最多1000条。
- 两接口可加 `camera_id` 筛选；ID从 `/api/traffic/cameras` 获取，不能把camera_name直接当ID。
- start/end成对、带时区，按 `[start,end)` 查询；北京时间的加号编码为 `%2B`。事件 `crossed_at` 保留UTC格式，客户端可转北京时间显示。
- 不带时间参数时维持原累计/分页行为；当前生产累计scope仍为since_cutover，基线未变。推送没有修改。

## 验证与恢复

98项测试通过，独立复查通过；实际生产gateway的鉴权、北京时间/UTC等价、每cam统计、分页均与SQL对照一致。单次实测：一天汇总约0.75秒，1000条明细约0.07秒。264570条原历史事件前缀完整保留，原有13路持续出帧；旧GPU3容器保持停止。

只有API代码变化，检测算法、模型、配置与标定保持原版本。备份、diff、镜像ID、查询计划、测试及上线事件位于服务器 `logs/2026-12-03/api_time_range/`。回滚使用已保留的前一仓库镜像，继续使用当前数据库/标定，不覆盖新事件；不启动已停的旧GPU3容器。

本次不补历史、不联查旧归档。当前事件库最早为北京时间2026-12-01 17:20，之前窗口的0不代表当时无车；254源既有无帧状态仍在。未进行百万级压力测试或主动故障回滚演练。
