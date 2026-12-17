# ICC 与 ECHO 连通性检查

检查时间为 2026-12-14 15:26 至 15:30，Asia/Hong_Kong。实际探测源为本机 Windows。

本机连接 ECHO TCP 8998 成功，约105ms。HTTPS 健康检查返回 HTTP 200，status=UP。ICMP ping 三次均超时，原因未查明。回调 OPTIONS 返回200，Allow=POST,OPTIONS。GET 返回500，该结果不能说明实际 POST 回调失败。未发送 POST 或模拟报警。

本机到 ICC HK02 118.140.234.166 的 ping 3/3 成功，平均84ms。TCP 8092成功，HTTP GET提示此端口要求HTTPS。ECHO可访问性树显示HK02接收日志3条，时间14:58:59、15:13:54、15:13:58，显示类型alarm.msg。未核验发送来源。手动刷新因坐标映射不可用失败，随后截图返回其他应用，已停止交互。

## ICC 服务器侧测试

用户明确要求从ICC服务器测试到ECHO。15:30重新检查ICC的22、9997端口，均在5秒连接超时后结束，未尝试口令。本机SSH配置没有ICC入口。已有记录显示运维中心登录曾失败且只剩一次尝试，未重复提交旧凭据。查看已有ICC浏览器窗口时工具报告窗口已最小化，未成功进入服务器网络诊断功能，尚不能判断网页是否提供该功能。

ICC服务器到ECHO的直接测试尚未执行。阻塞为缺少可用ICC服务器登录入口。需要SSH地址、端口及用户名，或可用服务器远程会话/运维诊断入口。

原始证据位于logs/2026-12-14/mediumvis-2653-20261214/network-check/，包括local-probes.json、callback-method-check.json、reception-observation.json、icc-management-current.json。本次只读诊断，无配置变更，无回滚需求。

## 记录更正

此前PowerShell管道写入中文摘要时发生编码损坏。现依据保留的JSON原始证据使用UTF-8重新写入，测试结论未变化。
