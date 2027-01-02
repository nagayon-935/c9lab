#!/bin/bash
# 設定に管理 API (eAPI、gNMI) がない cEOS で、起動後に有効にする。startup-config は変えない
#   enable-api.sh [管理 VRF]
vrf=${1:-}
commands=$'configure\nusername admin privilege 15 role network-admin secret admin\n'
commands+=$'management api http-commands\nno shutdown\n'
[ -n "$vrf" ] && commands+="vrf $vrf"$'\nno shutdown\nexit\n'
commands+=$'exit\nmanagement api gnmi\ntransport grpc default\n'
[ -n "$vrf" ] && commands+="vrf $vrf"$'\n'
commands+='end'
(
  for _ in $(seq 60); do
    out=$(Cli -p 15 -c "$commands" 2>&1) && [ -z "$out" ] && break
    echo "$out"
    sleep 5
  done
) >/var/log/lab-enable-api.log 2>&1 </dev/null &
