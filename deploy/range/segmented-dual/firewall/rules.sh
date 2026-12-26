#!/bin/sh
set -eu
sysctl -w net.ipv4.ip_forward=1 >/dev/null 2>&1 || true
if command -v nft >/dev/null 2>&1; then
  nft add table inet range_filter || true
  nft add chain inet range_filter forward '{ type filter hook forward priority 0; policy accept; }' || true
  nft add rule inet range_filter forward ip saddr 10.20.10.0/24 ip daddr 10.20.20.0/24 tcp dport 22 drop || true
  nft add rule inet range_filter forward ip saddr 10.20.20.0/24 ip daddr 10.20.10.0/24 tcp dport 22 drop || true
elif command -v iptables >/dev/null 2>&1; then
  iptables -F FORWARD || true
  iptables -A FORWARD -s 10.20.10.0/24 -d 10.20.20.0/24 -p tcp --dport 22 -j DROP || true
  iptables -A FORWARD -s 10.20.20.0/24 -d 10.20.10.0/24 -p tcp --dport 22 -j DROP || true
fi
exec sleep infinity
