#!/usr/bin/env bash
# Tailscale Funnel / Huawei gateway pre- and post-change check.
# Usage: ./check-funnel.sh [--public]
# Exit 0 = all checks passed; non-zero = do not proceed / roll back.
set -u

HOST=supervisor-cx5200-v5.tailb2db87.ts.net
FAIL=0
ok()  { printf 'OK   %s\n' "$*"; }
bad() { printf 'FAIL %s\n' "$*"; FAIL=1; }

check_owner() {
  local port=$1 want=$2 lines badline
  lines=$(ss -ltnpH "sport = :$port" 2>/dev/null)
  if [ -z "$lines" ]; then bad ":$port 没有监听（期望 $want）"; return; fi
  badline=$(printf '%s\n' "$lines" | grep -v "users:((\"$want\"" | head -1)
  if [ -n "$badline" ]; then
    bad ":$port 存在非 $want 监听：$badline"
  else
    ok ":$port $want"
  fi
}

check_http() {
  local url=$1 want=$2 name=$3 code
  code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 "$url" 2>/dev/null) || code=000
  if [ "$code" = "$want" ]; then ok "$name -> $code"; else bad "$name -> $code（期望 $want）"; fi
}

# 1. Funnel 保留端口只能由 tailscaled 监听；ZLM 只能用迁移后的端口
check_owner 443 tailscaled
check_owner 8443 tailscaled
check_owner 10000 tailscaled
check_owner 10002 MediaServer
check_owner 8444 MediaServer

if docker ps --format '{{.Names}} {{.Ports}}' 2>/dev/null | grep -Eq ':(443|8443|10000)->'; then
  bad "有 Docker 容器发布了保留端口 443/8443/10000"
else
  ok "Docker 未发布保留端口"
fi

if tailscale funnel status 2>/dev/null | grep -q ':10000'; then
  ok "Funnel 配置包含 :10000"
else
  bad "Funnel 配置缺少 :10000"
fi

# 2. 本机/MagicDNS 路径：10000 无 token 必须是 401，8443 /health 必须是 200
check_http "https://$HOST:10000/api/traffic/cameras" 401 "local :10000"
check_http "https://$HOST:8443/health" 200 "local :8443"

# 3. 公网 Funnel ingress（可选，需要能访问 8.8.8.8 的 DNS 和公网地址）
if [ "${1:-}" = "--public" ]; then
  ips=$(dig +short @8.8.8.8 "$HOST" A 2>/dev/null)
  if [ -z "$ips" ]; then
    bad "公网 DNS 未返回 A 记录"
  else
    for ip in $ips; do
      code=$(curl -sS --max-time 10 --resolve "$HOST:10000:$ip" -o /dev/null -w '%{http_code}' \
        "https://$HOST:10000/api/traffic/cameras" 2>/dev/null) || code=000
      [ "$code" = 401 ] && ok "public $ip :10000 -> 401" || bad "public $ip :10000 -> $code（期望 401）"
      code=$(curl -sS --max-time 10 --resolve "$HOST:8443:$ip" -o /dev/null -w '%{http_code}' \
        "https://$HOST:8443/health" 2>/dev/null) || code=000
      [ "$code" = 200 ] && ok "public $ip :8443 -> 200" || bad "public $ip :8443 -> $code（期望 200）"
    done
  fi
fi

# 4. 上游服务
for c in huawei-production-gateway-1 huawei-production-worker-1; do
  st=$(docker inspect -f '{{.State.Health.Status}}' "$c" 2>/dev/null)
  if [ "$st" = healthy ]; then ok "$c healthy"; else bad "$c 状态 $st"; fi
done
systemctl is-active --quiet tailscaled && ok "tailscaled active" || bad "tailscaled 未运行"

[ "$FAIL" -eq 0 ] && echo "ALL CHECKS PASSED" || echo "CHECKS FAILED"
exit "$FAIL"
