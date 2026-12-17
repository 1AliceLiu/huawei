# 故障记录：Tailscale Funnel :10000 无法访问（端口冲突）

日期：2026-12-08
主机：`supervisor-CX5200-V5`
影响：`https://supervisor-cx5200-v5.tailb2db87.ts.net:10000` 在本机/MagicDNS 路径 TLS 握手失败；客户无法稳定访问 Funnel 10000。8443 存在同类问题。

## 1. 症状

```text
$ curl -v https://supervisor-cx5200-v5.tailb2db87.ts.net:10000/
* Connected to 100.122.92.127:10000
* TLSv1.3 (OUT), TLS handshake, Client hello (1):
* TLSv1.3 (IN), TLS alert, decode error (562):
* error:0A000126:SSL routines::unexpected eof while reading
HTTP=000
```

- TCP 能连上，但 TLS 被对端关闭；不是 DNS 解析失败。
- 同时段 `tailscale funnel status` 显示 10000 为 `Funnel on`，配置看起来正常。
- `https://192.168.1.25:18090/api/traffic/cameras` 直连正常（无 token 为 401）。
- 8443 本机访问报 `certificate has expired`，公网 Funnel ingress 却是 200。

## 2. 运行版本

| 项目 | 值 |
| --- | --- |
| Tailscale | `tailscaled`，节点 `supervisor-cx5200-v5`，当前 IP `100.122.92.127` |
| ZLMediaKit | `MediaServer`，systemd `zlmediakit.service`，2026-11-19 14:55 启动 |
| 华为 gateway | `huawei-production-gateway-1`，`192.168.1.25:18090 → 8443`，healthy |
| 华为 worker | `huawei-production-worker-1`，healthy |

## 3. 已证实与已排除

已证实：

- `tailscaled` 无法绑定 `100.122.92.127:10000` 和 `:8443`，日志：
  ```text
  localListener failed to listen on 100.122.92.127:10000, backing off:
  listen tcp4 100.122.92.127:10000: bind: address already in use
  ```
- `10000` 和 `8443` 被 `MediaServer` 以 `*:10000`、`*:8443` 监听。
- ZLMediaKit 配置当时为 `[rtp_proxy] port=10000`、`[http] sslport=8443`。
- 变更时 `10000/8443` 无活动业务连接；ZLM 日志把发往 10000 的 TLS 探测记录为 `RtpSession ... illegal connection`。
- 该冲突至少从 **2026-11-25 13:40** 就存在，并跨越一次 Tailscale 节点/IP 变化持续到 2026-12-08；不是当天偶发。

已排除：

- 不是 Tailscale 整体故障：443 Funnel 正常，`tailscaled` active。
- 不是华为 gateway/worker 故障：直连 18090 正常返回 401。
- 不是公网 DNS/ingress 故障：公网 ingress 的 8443 在修复前已返回 200。
- 不是防火墙单独拦截：TCP 能建立，失败发生在 TLS 握手/进程语义。

## 4. 根因

Funnel 的 `10000` 和 `8443` 映射在配置时，端口已经被 ZLMediaKit 占用：

1. ZLMediaKit 先以 `*:10000`（RTP TCP/UDP 代理）和 `*:8443`（HTTPS）启动。
2. Tailscale Funnel 需要在这些端口上监听节点 IP；`bind` 失败后 `tailscaled` 退避重试，但配置状态仍显示 `Funnel on`。
3. 本机/MagicDNS 把域名解析到 `100.122.92.127`，请求实际落到 ZLMediaKit：
   - 10000 是 RTP 代理，不是 HTTPS，TLS 握手被关闭；
   - 8443 是 ZLM HTTPS，证书已过期（`default.zlmediakit.com`，2024-09-27 到期）。
4. 公网 Funnel ingress 是另一条入口路径，可能不依赖本地监听，所以公网 8443 仍可返回 200；两条路径行为不一致，容易误判“配置正常”。

本质：**端口分配冲突 + 只检查 Funnel 配置、不检查实际监听和端到端响应**。

## 5. 修复

| 变更 | 内容 | 记录 |
| --- | --- | --- |
| CHG-20261208-001 | ZLM RTP 代理 `10000 → 10002`，重启 `zlmediakit` | `logs/2026-12-08/mediaserver-rtp-port-20261208/` |
| CHG-20261208-002 | ZLM HTTPS `8443 → 8444`，重启 `zlmediakit` | `logs/2026-12-08/mediaserver-https-port-20261208/` |

修复后：

- `tailscaled` 绑定 `100.122.92.127:10000` / `:8443`（含 IPv6）。
- 10000 无 token 返回 401（gateway 鉴权正常），带 token 返回 200/14 路数据。
- 8443 `/health` 本机和公网均返回 200，TLS 校验通过。
- 公网入口 `103.84.155.153`、`103.84.155.217` 均验证通过。

## 6. 防止再次发生

### 6.1 端口保留表（本机）

| 端口 | 允许占用者 | 用途 | 禁止 |
| --- | --- | --- | --- |
| 443 | `tailscaled` | Funnel → `127.0.0.1:8012` | 其他服务绑定 |
| 8443 | `tailscaled` | Funnel → `127.0.0.1:8014` | 其他服务绑定 |
| 10000 | `tailscaled` | Funnel → `192.168.1.25:18090`（华为 gateway） | 其他服务绑定 |
| 10002 | `MediaServer` | ZLM RTP TCP/UDP 代理 | 改回 10000 |
| 8444 | `MediaServer` | ZLM HTTPS | 改回 8443 |
| 554 / 1935 / 6080 / 9000 | `MediaServer` | ZLM RTSP/RTMP/HTTP/RTC | — |
| 18090 | docker-proxy | 华为 gateway | — |
| 18096–18098 | docker-proxy | 华为 worker 预览 | — |

### 6.2 每次变更前后的强制检查

已提供只读检查脚本：

```sh
/home/pzq/projects/huawei/docker/check-funnel.sh --public
```

通过标准：最后输出 `ALL CHECKS PASSED`，退出码 0。检查内容：

- `443/8443/10000` 的实际 TCP 监听者必须是 `tailscaled`；
- `10002/8444` 的监听者必须是 `MediaServer`；
- 没有 Docker 容器发布 `443/8443/10000`；
- Funnel 配置包含 `:10000`；
- 本机 10000 无 token 必须为 401，8443 `/health` 必须为 200；
- `--public` 时通过公网 DNS/ingress 再验一遍 10000=401、8443=200；
- gateway、worker 必须 healthy，`tailscaled` 必须 active。

### 6.3 操作规则

1. **先查端口再启动服务**：任何新服务、容器、升级、改配置前执行
   ```sh
   ss -ltnup | grep -E ':(443|8443|10000)\b'
   docker ps --format '{{.Names}} {{.Ports}}' | grep -E ':(443|8443|10000)->'
   ```
   结果只能为空或 `tailscaled`；否则停止，不得继续。
2. **Funnel 只使用 443/8443/10000**：Tailscale Funnel 支持这三个端口；不要给其他服务分配这三个端口。新服务一律使用保留表之外的端口。
3. **配置状态不等于可用**：`tailscale funnel status` 显示 `Funnel on` 只代表配置存在；必须再看 `ss` 的实际监听者和 `curl` 的 HTTP 状态。
4. **变更后必须跑检查脚本**：重启 `tailscaled`、`zlmediakit`、Docker、系统升级或修改 Funnel 配置后，立即执行 `check-funnel.sh --public`。
5. **重启/升级后同样检查**：ZLM 和 tailscaled 都是开机自启；如果未来有人把 ZLM 配置改回 10000/8443，冲突会在重启后复现。
6. **监控告警**：建议把 `https://supervisor-cx5200-v5.tailb2db87.ts.net:10000/api/traffic/cameras`（期望 401）和本机 `ss` 端口归属加入监控；仅监控 `tailscale funnel status` 不够。
7. **变更留痕**：任何涉及 443/8443/10000 的变更，先备份配置，记录 diff、回滚步骤和验证输出（`logs/` 下按日期建目录）。

## 7. 遗留问题

- ZLMediaKit 自带 HTTPS 证书仍是过期证书；已不在 Funnel 路径上。如仍有人使用 ZLM `https://<host>:8444`，需要更换证书。
- ZLM webhook `127.0.0.1:18080/index/hook/on_server_keepalive` 持续返回 405，变更前即存在，与本次故障无关。
- 本机目前没有针对该 URL 的定时监控；`check-funnel.sh` 需手动或由外部监控调用。
