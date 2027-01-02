#!/bin/bash
# サーバー間に試験用の UDP 通信を流す
#   ./traffic.sh 送信元 宛先 [Mbps (既定 5、最大 20)] [秒 (既定 60)]
#   例: ./traffic.sh SV-01 SV-02 5 120
# cEOS はソフトウェアで転送するので、流しすぎると破棄が出る
set -eu
cd "$(dirname "$0")"
if [ $# -lt 2 ]; then
  sed -n '2,5p' "$0"
  exit 1
fi
docker exec -i "@PREFIX@$1" python3 - "$2" "${3:-5}" "${4:-60}" <<'PY'
import json, socket, sys, time
name, mbps, seconds = sys.argv[1], min(float(sys.argv[2]), 20), float(sys.argv[3])
with open("/opt/monitor/inventory.json") as f:
    dst = json.load(f)["nodes"][name]["ip"]
payload = bytes(1200)
print(f"{socket.gethostname()} -> {name} ({dst}) {mbps:g} Mbps {seconds:g} 秒", flush=True)
start, sent = time.monotonic(), 0
# 送信元ポートを変えて、ECMP で 2 本の経路に分散させる
socks = []
for _ in range(8):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.connect((dst, 9999))
    socks.append(s)
while (now := time.monotonic() - start) < seconds:
    while sent * (len(payload) + 28) * 8 < now * mbps * 1e6:
        try:
            socks[sent % len(socks)].send(payload)
        except ConnectionRefusedError:
            pass
        sent += 1
    time.sleep(0.005)
print(f"{sent} パケット送信")
PY
