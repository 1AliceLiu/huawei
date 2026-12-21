# 任务状态：2026-12-18 14:00–15:00 全息数据网页展示

## 当前目标
- 在 `http://127.0.0.1:8021/` 静态回放加载 2026-12-18 14:00:00–14:59:59（HKT）全息数据；验收：页面显示完整小时帧/对象/分类替换、时间轴可跳转、地图轨迹视图可用且无 JS 错误。
- 授权边界：仅本地静态网页数据与展示适配；未修改原始 `dahua-radar/`、`docker/data/radar_classification/`、生产容器或 `data.js`。

## 已完成工作
- 新增 `tools/build_holo_hour_dataset.py`，流式读取 `dahua-radar/2026-12-18/holo-events-2026-12-18-14.jsonl`，合并 `docker/data/radar_classification/2026-12-18/holo-classification-2026-12-18-14.jsonl`，生成 `logs/2026-12-18/holo_api_web_20261218/data-1218-14.js`（48 MB，`packed-v1`）。
- 修改 `app.js`：按需解码压缩帧（LRU 128）、小时趋势按分钟 60 柱、小时地图视图仅当前帧+最近 60 秒窗口、实时无数据时默认保持静态回放状态、静态状态文案取自 meta。
- 修改 `index.html`：加载 `data-1218-14.js?v=20261221a`、标题/页脚数据口径更新；原 `data.js` 保留未覆盖。
- 更新同目录 `README.md` 说明本次小时回放与数据源。

## 已验证结论
- 构建：9,881 帧 / 509,920 对象 / 82,492 替换（16.18%，9,648 帧有替换，分类 key 零未匹配）；首帧 `2026-12-18 14:00:00.129`，末帧 `14:59:59.857`；`build.log`。
- `node --check app.js`、`python3 -m py_compile tools/build_holo_hour_dataset.py` 通过。
- Chrome 无头首屏：`静态回放模式（实时无数据）`，KPI 9881 / 509,920 / 82,492 / 427,428 / 9648 / 11，逐分趋势 60 柱（14:00–14:59），时间轴跳末帧 `9881/9881`、分钟柱跳转 `9698/9881`，无异常/console error；证据 `logs/2026-12-21/20261221-114547-holo-1218-14h/verify-hour.json`、`verify-hour.png`。
- Chrome 无头地图 `?view=map`，跳到第 5001 帧 `14:27:10.714`：60 秒轨迹 13,173 点、当前 43 点、瓦片 15/15、相机标记 1、无异常/console error；证据 `verify-hour-map.json`、`verify-hour-map.png`。
- 说明：Chrome 无头新建 profile 启动约 25 秒属于环境浏览器启动等待（小文件同样耗时）；数据资源加载约 0.6 秒，页面资源无额外错误。

## 已排除方向/未验证项
- 未修改上游采集/分类服务，历史数据分类匹配率 100% 已由构建脚本核对；未验证其他浏览器/非无头真机渲染耗时。
- 未加载尚未存在的 14:00–15:00 之外数据；`data.js` 旧 1 分钟数据保持原样。

## 关键文件与运行状态
- 页面文件：`logs/2026-12-18/holo_api_web_20261218/{index.html,app.js,data-1218-14.js,README.md,data.js}`；服务 PID 1744724（`live_server.py`，8021）无需重启，静态文件直读。
- 生成脚本：`tools/build_holo_hour_dataset.py`。
- 变更前副本/哈希：`logs/2026-12-21/20261221-114547-holo-1218-14h/{before/,build.log,changes.diff,SHA256SUMS.after,verify-hour.*,verify-hour-map.*}`。

## 下一步/待决事项
- 用户刷新/打开 `http://127.0.0.1:8021/` 查看小时回放；若需恢复旧 1 分钟数据集，将 `index.html` 的 `data-1218-14.js?v=20261221a` 改回 `data.js?v=20261219g` 即可（`data.js` 未改）。
- 无阻塞项。
