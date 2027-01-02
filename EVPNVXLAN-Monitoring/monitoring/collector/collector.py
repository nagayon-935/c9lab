#!/usr/bin/env python3
"""gNMI で取れない情報を集め、Prometheus 形式で公開する (標準ライブラリのみ)。

- eAPI : cEOS から VTEP / MAC / BFD / Port-Channel / EVPN 経路 / ECMP などを読む
- push : 機器とサーバーの agent から、疎通、VXLAN 通信量、FRR の状態を受け取る
- ログ : cEOS のログを eAPI で読み、Loki へ渡す
- 構成 : inventory.json の「あるはずのリンクと BGP」を公開し、消えたものを検知できるようにする
"""
import base64
import json
import os
import re
import ssl
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 9343
POLL_INTERVAL = 5
STALE_AFTER = 15
LOG_PROCESSES = ("Bgp", "Ebra", "Bfd", "Ospf", "Lag", "Vxlan", "ConfigAgent")
LEVELS = {"0": "critical", "1": "critical", "2": "critical", "3": "error", "4": "warning"}
AUTH = "Basic " + base64.b64encode(b"admin:admin").decode()
TLS = ssl._create_unverified_context()  # cEOS の自己署名証明書
HERE = os.path.dirname(os.path.abspath(__file__))

with open(os.path.join(HERE, "inventory.json"), encoding="utf-8") as f:
    INVENTORY = json.load(f)
NODES = INVENTORY["nodes"]
VTEPS = INVENTORY["vteps"]
VTEP_BY_IP = {v["ip"]: name for name, v in VTEPS.items()}

state = {}  # (取得元, ノード) -> (時刻, サンプル)


def log(message):
    print(message, file=sys.stderr, flush=True)


# ---- 構成 ---------------------------------------------------------------

def topology_samples():
    out = [("lab_node_info", {"node": name}, 1) for name in NODES]
    for a, ai, b, bi in INVENTORY["links"]:
        for node, port, peer in ((a, ai, b), (b, bi, a)):
            roles = {NODES[node]["role"], NODES[peer]["role"]}
            if NODES[node]["platform"] != "host":
                kind = "access" if "host" in roles else "dci" if "dci" in roles else "fabric"
                out.append(("lab_link_info", {"node": node, "interface": port, "peer": peer, "kind": kind}, 1))
    for s in INVENTORY["sessions"]:
        labels = {k: v for k, v in s.items() if k != "standby"}
        out.append(("lab_bgp_expected", labels, 1))
        if "standby" in s:
            out.append(("lab_bgp_standby", {k: labels[k] for k in ("node", "layer", "vrf", "neighbor")} | {"group": s["standby"]}, 1))
    for pair in INVENTORY["pairs"]:
        out.append(("lab_vtep_pair", {"node": VTEPS[pair.split("|")[0]]["members"][0], "pair": pair}, 1))
    for name, vtep in VTEPS.items():
        out += [("lab_vtep_info", {"node": n, "vtep": name}, 1) for n in vtep["members"]]
    for node, n in NODES.items():
        for c in n.get("channels", {}).values():
            out.append(("lab_lag_expected_active", {"node": node, "channel": c["name"]}, c["active"]))
            out.append(("lab_lag_expected_standby", {"node": node, "channel": c["name"]}, c["standby"]))
        for vni, expected in n.get("expected_vteps", {}).items():
            out.append(("lab_vni_expected_vteps", {"node": node, "vni": vni}, expected))
        for vni, expected in n.get("expected_macs", {}).items():
            out.append(("lab_vxlan_expected_macs", {"node": node, "vni": vni}, expected))
        for vtep, expected in n.get("expected_nexthops", {}).items():
            out.append(("lab_vtep_expected_nexthops", {"node": node, "vtep": vtep}, expected))
    return out


# ---- eAPI ---------------------------------------------------------------

def eapi(node, commands):
    body = {"jsonrpc": "2.0", "id": 1, "method": "runCmds",
            "params": {"version": 1, "format": "json", "cmds": ["enable"] + commands}}
    request = urllib.request.Request(f"https://{NODES[node]['address']}/command-api", json.dumps(body).encode(),
                                     {"Authorization": AUTH, "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10, context=TLS) as r:
        reply = json.load(r)
    if "error" in reply:
        raise RuntimeError(reply["error"]["message"])
    return reply["result"][1:]


def poll(node):
    n, out = NODES[node], []
    commands = {"bfd": "show bfd peers"}
    if "vtep" in n:
        commands |= {"vtep": "show vxlan vtep", "macs": "show vxlan address-table", "routes": "show ip route bgp"}
    if "channels" in n:
        commands["lag"] = "show port-channel detailed"
    if n.get("evpn_rib"):
        commands["evpn"] = "show bgp evpn"
    reply = dict(zip(commands, eapi(node, list(commands.values()))))
    for family in ("ipv4Neighbors", "ipv6Neighbors"):
        for neighbor in reply["bfd"]["vrfs"].get("default", {}).get(family, {}).values():
            for interface, s in neighbor["peerStats"].items():
                out.append(("lab_bfd_up", {"interface": interface}, int(s["status"] == "up")))
    for c in n.get("channels", {}).values():
        active = reply["lag"]["portChannels"].get(c["name"], {}).get("activePorts", {})
        for port, peer in c["members"].items():  # 設定が消えたメンバーも 0 として出す
            labels = {"channel": c["name"], "interface": port, "peer": peer, "group": c.get("group", "")}
            out.append(("lab_lag_member_active", labels, int(port in active)))
    if "vtep" in n:
        remote = [VTEP_BY_IP[ip] for ip in reply["vtep"]["interfaces"].get("Vxlan1", {}).get("vteps", []) if ip in VTEP_BY_IP]
        for v in n["vnis"]:
            if "vlan" not in v:
                continue
            labels = {"vni": str(v["vni"])}
            out.append(("lab_vni_remote_vteps", labels, sum(v["vni"] in [r["vni"] for r in VTEPS[t]["vnis"]] for t in remote)))
            out.append(("lab_vxlan_remote_macs", labels, sum(m["vlanId"] == v["vlan"] for m in reply["macs"]["addresses"])))
        for prefix, r in reply["routes"]["vrfs"]["default"]["routes"].items():
            vtep = VTEP_BY_IP.get(prefix[:-3]) if prefix.endswith("/32") else None
            if vtep:
                out.append(("lab_vtep_route_nexthops", {"vtep": vtep}, len(r["vias"])))
    if "evpn" in reply:
        counts = {}
        for route in reply["evpn"]["evpnRoutes"].values():
            kind = route["routeKeyDetail"]["nlriType"]
            counts[kind] = counts.get(kind, 0) + 1
        out += [("lab_evpn_routes", {"route_type": k}, v) for k, v in counts.items()]
    return out


def poll_loop(node):
    while True:
        started = time.monotonic()
        try:
            state["eapi", node] = (time.time(), poll(node))
        except Exception as exc:  # 1 回の失敗で監視を止めない
            log(f"{node}: {exc!r}")
        time.sleep(max(0.5, POLL_INTERVAL - (time.monotonic() - started)))


# ---- ログ -> Loki ---------------------------------------------------------

def log_loop(node):
    """journald から、運用で見るプロセスのログだけを読む。

    syslog 転送は、送信元の指定に使う機能がホストの AppArmor に拒否されることがあるので使わない。
    """
    last = time.time() - 300
    only = " ".join(f"-t {p}" for p in LOG_PROCESSES)
    while True:
        try:
            reply = eapi(node, [f"bash timeout 5 sudo -n journalctl -q --no-pager -o short-unix --since @{int(last)} {only}"])
            streams, newest = {}, last
            for line in "".join(reply[0].get("messages", [])).splitlines():
                m = re.match(r"(\d+\.\d+) \S+ (\w+)\[\d+\]: (%([A-Z0-9_]+)-(\d)-.*)", line)
                if not m or float(m[1]) <= last or m[4] == "AGENT":
                    continue
                newest = max(newest, float(m[1]))
                key = (m[4], LEVELS.get(m[5], "info"))
                streams.setdefault(key, []).append([m[1].replace(".", "") + "000", f"{node} {m[3]}"])
            if streams:
                push = {"streams": [{"stream": {"job": "eos", "node": node, "facility": f, "level": level},
                                     "values": values} for (f, level), values in streams.items()]}
                urllib.request.urlopen(urllib.request.Request(
                    INVENTORY["loki"], json.dumps(push).encode(), {"Content-Type": "application/json"}), timeout=5).close()
            last = newest  # 送れたときだけ進める
        except Exception as exc:
            log(f"{node} log: {exc!r}")
        time.sleep(POLL_INTERVAL)


# ---- HTTP ---------------------------------------------------------------

def render():
    now, groups = time.time(), {}

    def add(node, name, labels, value):
        labels = {**labels, "node": node, "role": NODES[node]["role"], "site": NODES[node]["site"]}
        text = ",".join(f'{k}="{v}"' for k, v in labels.items())
        groups.setdefault(name, []).append(f"{name}{{{text}}} {value}")

    for name, labels, value in TOPOLOGY:
        add(labels["node"], name, labels, value)
    for node, n in NODES.items():
        # cEOS は eAPI、それ以外は agent の応答で生死を判断する
        seen, _ = state.get(("eapi" if n["platform"] == "eos" else "agent", node), (0, None))
        add(node, "lab_node_up", {}, int(now - seen < STALE_AFTER))
    for (_, node), (seen, samples) in list(state.items()):
        if now - seen < STALE_AFTER:  # 古い値を正常値として見せない
            for name, labels, value in samples:
                add(node, name, labels, value)
    lines = []
    for name, rows in groups.items():
        lines.append(f"# TYPE {name} {'counter' if name.endswith('_total') else 'gauge'}")
        lines += rows
    return ("\n".join(lines) + "\n").encode()


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body=b""):
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply(200, render())

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if data.get("node") not in NODES:
            return self.reply(400)
        state["agent", data["node"]] = (time.time(), data["samples"])
        self.reply(204)

    def log_message(self, *args):
        pass


TOPOLOGY = topology_samples()

if __name__ == "__main__":
    for name, n in NODES.items():
        if n["platform"] == "eos":
            threading.Thread(target=poll_loop, args=(name,), daemon=True).start()
            threading.Thread(target=log_loop, args=(name,), daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
