# HK02 SWR 实时报警回调订阅

## 结论

已在 HK02 ICC 通过官方事件订阅接口创建独立订阅 `swr2653_20261214T1557Z`，回调到本机 Cloudflare 隧道，范围为设备 2653 的 SWR 通道 `1003550$1$0$0`，category=alarm、types=null（全部类型）、grades=null（全部等级）、orgs=[]。

注册响应 HTTP 200 / `success=true` / `code=0`；订阅列表由 9 条增至 10 条，最终读回 `monitorType=url`，通道和 URL 与请求一致。公网回调探针返回 HTTP 200 / `code=0`。真实报警是否到达以 `alarms.jsonl` 新增记录为准：20 分钟观察期内平台没有产生新 SWR 报警（ECHO 缓冲仍停在 15:39:29），因此直接投递尚未验证；订阅创建前的 5 条 ECHO 真实 SWR 报文另存为参考，不冒充本次回调投递。另经平台详情接口取回当日 11:32–15:38 共 21 条 Speeding 报警全文，保存在 `swr-alarms-today.json`，用于确认字段与报文内容。

## 关键证据

- `logs/2026-12-14/icc-swr-20261214/subscription-request.json`：实际请求体。
- `logs/2026-12-14/icc-swr-20261214/subscription-response.json`：注册响应。
- `logs/2026-12-14/icc-swr-20261214/subscription-readback.json`：平台订阅列表读回。
- `logs/2026-12-14/icc-swr-20261214/connectivity.jsonl`：公网探针记录。
- `logs/2026-12-14/icc-swr-20261214/alarms.jsonl`：实时回调报警（最终消费入口）。
- `logs/2026-12-14/icc-swr-20261214/echo-recent-5.json`：订阅前 ECHO 已收到的 5 条真实 SWR 报警原文。
- `logs/2026-12-14/icc-swr-20261214/change.json`、`audit.jsonl`、`README.md`：变更、过程与运行说明。

## 实现要点

- ICC OAuth：`GET /evo-apigw/evo-oauth/1.0.0/oauth/public-key` 取公钥，`POST /evo-apigw/evo-oauth/1.0.0/oauth/extend/token` 用 RSA 加密口令取得 bearer；凭据来自 ECHO HK02 现有服务配置，未写入命令行或证据文件。
- 订阅：`POST /evo-apigw/evo-event/1.0.0/subscribe/mqinfo`；`magic` 使用回调域名解析出的 `104.16.231.132_443`。
- 本地接收器：`logs/2026-12-14/icc-swr-20261214/receiver.cjs`，监听 `127.0.0.1:8093`，由既有 cloudflared 隧道转发；返回 ICC 期望的 `{"success":true,"data":{},"code":"0"}`。
- 兼容：同一回调继续接收旧订阅通道 `1003142$1$0$0` 的报警并写入 `legacy-2653_1-alarms.jsonl`，避免旧订阅回归。

## 待验证与限制

- 待验证：首条真实 SWR 报警从 ICC 直接到达本回调，且在 `alarms.jsonl` 可见。20 分钟观察期内平台无新报警，故尚未取得直接投递样本；若下次 ECHO 收到而本回调未收到，需排查 ICC 到 Cloudflare 的出站网络或 `magic` IP。
- 临时隧道：Cloudflare quick tunnel 无 SLA，本机休眠、断网或 cloudflared 退出都会中断；生产应改为固定公网 HTTPS 地址并更新订阅。
- 发现：ECHO 的 `/ECHO/api/v1/dahua/services` 与部分事件查询接口当前无需认证即可访问，并返回 ICC 明文凭据/报警；建议限制访问并轮换凭据（本次未修改 ECHO）。

## 回滚

读取订阅列表确认 `swr2653_20261214T1557Z` 为本次订阅后，调用 `DELETE /evo-apigw/evo-event/1.0.0/subscribe/mqinfo?name=swr2653_20261214T1557Z`，再读回列表应为 9 条且 ECHO 的 `echo_2653_20261214_1429` 仍存在。未删除、未修改任何既有订阅。
