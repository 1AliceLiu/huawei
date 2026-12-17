# Mediumvis / ICC 实时数据接入可行性

- 用户问题：是否可以通过数据流访问实时数据。沿用前次只读平台访问授权，未创建或更改任何订阅。
- 2653_1 通道标识：1003142$1$0$0。前次近30日事件查询确认6条交通拥堵（alarmType=327）；并未确认当前正在发生事件。
- 当前浏览器已登录，平台 websocket/generate 接口曾成功返回 HTTP 200、success=true，data 中有 csrfToken 和 time。未保存 token 值或请求头。
- 只读检查已加载的前端文件 static/js/2225.51a017dab681b2db70f7.js，找到 websocket/generate、new WebSocket、事件 heartbeat 与 alarm/state/business topic 实现；路径模板为 /evo-websocket/evo-event/websocket/{会话标识}/security?keepalive_backend=keepalive_event_websocket，csrfToken 用于 WebSocket 子协议。代码证明前端实现了推送通道，尚未实测握手或接收该点位实时消息。DevTools 当前 websocket 请求列表为空，不能宣称已有实时消息。
- 大华官方 ICC 5.0.17 事件订阅文档：https://open-icc.dahuatech.com/iccdoc/enterprisebase/5.0.17/wiki/evo-event/subscribe.html。POST /evo-apigw/evo-event/1.0.0/subscribe/mqinfo 支持向 URL 回调推送 JSON；ICC 必须能访问接收地址；支持按报警类型和 nodeCodes 限定订阅。按通道订阅时 orgs 应显式为空数组，避免并集过滤扩大范围。订阅成功不等于收到数据。
- 官方引导：https://open-icc.dahuatech.com/iccdoc/enterprisebase/5.0.12/wiki/evo-event/read.html。事件发生且通过过滤后才推送；用于事件消息，不代表连续速度、逐车轨迹或流量统计已具备。
- 方向建议：报警先做该通道的小范围事件回调验证；车道流量和全息数据需要确认设备/智能分析服务实际产生、上报与接口输出字段，再决定业务事件订阅或专用接口。
- 历史 RTSP 证据：logs/2026-12-11/rtsp-dahua1003142-20261211-160443/session.sdp 有 H264 视频和 stream-assist-frame 辅助轨；rtp-summary.json 显示12月11日30.03秒采样视频RTP 11263包，辅助轨应用数据0字节。这只能证明当次未获得辅助数据，不能推断永久没有，也不能把视频画面等同于结构化交通数据。
- 未做：未部署接收器、未注册订阅、未实测回调连通性/延迟/重试、未接收新的实时消息、未验证七种目标数据齐全。现有证据支持协议层可接入，不支持宣称实时数据已接通。
