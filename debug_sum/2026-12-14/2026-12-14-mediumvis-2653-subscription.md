# 2653_1 报警订阅接收器

- change_id：CHG-20261214-CAM2653-WS；用户授权：订阅这个cam的事件报警报文；执行者：Codex / 本机 Node，模型与推理强度未由运行环境提供。
- 目标：cloudstorage.mediumvis.com:8092，2653_1，nodeCode=1003142$1$0$0；只订阅 alarm 类全部类型，eventType=0；orgs=[]，不订阅其他通道。原有订阅未使用同名覆盖，采用独立 session 名称。
- 入口依据：当前网页已加载 static/js/2225.51a017dab681b2db70f7.js 中 WebSocket generate/security、event.subscribe、event.heartbeat 实现。官方回调参考：https://open-icc.dahuatech.com/iccdoc/enterprisebase/5.0.17/wiki/evo-event/subscribe.html，本次使用网页同款 WebSocket，不创建公网 HTTP 回调。
- 运行：Node v24.21.0 原生 WebSocket，无新依赖。脚本 logs/2026-12-14/mediumvis-2653-20261214/subscribe.cjs；独立后台进程 PID 43304，windowsHide=true。不依赖浏览器标签页持续打开，但使用当前登录会话令牌。
- 凭据：由现有网页登录会话在内存中取得访问令牌，经子进程 stdin 传入；不写凭据文件、命令行、状态文件或报文日志。接收报文中凭据类键会脱敏。没有保存用户密码。
- 日志目录：logs/2026-12-14/mediumvis-2653-20261214/subscription-2026-12-14T01-15-49-988Z/。
- 状态：status.json；订阅请求：subscription.json；报警：alarms.jsonl（每行 received_at + 完整消息结构，凭据类字段脱敏）；控制报文：protocol.jsonl（仅收到时创建）；追加式过程审计：audit.jsonl；核验：verification.json。
- 实测：2026-12-14T01:15:51.030Z（香港09:15:51）WebSocket 握手成功并发出 scoped event.subscribe。最近检查 connected=true，receivedAlarms=0，controlMessages=0。未收到服务器订阅确认报文，也未收到实际报警，不能宣称端到端推送已验证。
- 读回限制：订阅列表 GET 返回 HTTP 401、code=28110015、User has no permissions access。尊重该权限限制，未尝试扩大权限或修改其他订阅。之前未刷新会话时还出现过过期凭据错误；现已通过网页自身会话刷新取得有效令牌并成功建立独立 WebSocket。
- 校验：node subscribe.cjs --self-test 退出0，覆盖通道范围、alarm类别过滤、其他通道拒绝和凭据脱敏；Python assert 读回 subscription.json 确认 nodeCodes 与 orgs 范围正确。脚本在运行后仅增加空报警日志初始化；运行协议/过滤逻辑未变，verification.json 记录这一差异。
- 保活与限制：按平台前端54e4毫秒发送 event.heartbeat；断开后最多尝试重连一次。当前不实现登录令牌自动刷新；登录失效或再次断线可能停止接收，status.json 可读实际状态。报警只在相机产生并经平台转发时出现，空日志不等于没有报警能力。
- 停止/恢复：先读回 status.json 核对PID、通道、session仍属本次；在该日志目录创建空 STOP 文件，进程轮询后正常关闭独立 WebSocket。无需停止原网站或其他订阅。关闭后应核对 status=stopped；因为订阅列表权限不足，服务端会话清理未读回验证。
- 不适用：未改源码或生产配置，不涉及数据库补偿、端口服务与原文件覆盖备份。未触发测试报警、未修改车道配置、未将历史报警冒充新报文。
