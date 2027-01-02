#!/usr/bin/env python3
"""機器とサーバーの中で動く小さな agent (標準ライブラリのみ、Python 3.9 以上)。

- 疎通: 機器どうし、サーバーどうしで ICMP を 1 秒ごとに送り、損失と RTT を測る
- 通信量: VTEP は上り回線の VXLAN パケットを数え、VTEP の組と VNI ごとに集計する
  (cEOS には VTEP ごとのカウンタがない)
- 状態: FRR は gNMI に対応していないので、ポート、BGP、BFD、VNI、経路を読み、
  cEOS の gNMI と同じ名前の値にする
結果は 5 秒ごとに collector へ送る。cEOS は外からの接続を遮断するので、待ち受けはしない。
"""
import ctypes
import json
import os
import select
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request

VXLAN_PORT = 4789
SINK_PORT = 9999  # traffic.sh が送る試験用トラフィックの宛先
PUSH_INTERVAL = 5
PROBE_INTERVAL = 1.0
PROBE_TIMEOUT = 1.0
NODE = socket.gethostname()

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "inventory.json"), encoding="utf-8") as f:
    INVENTORY = json.load(f)
NODES, VTEPS = INVENTORY["nodes"], INVENTORY["vteps"]
ME = NODES[NODE]
IS_HOST = ME["platform"] == "host"


def log(message):
    print(message, file=sys.stderr, flush=True)


class Prober:
    """1 つの raw ソケットで全宛先に ICMP を送り、応答を集計する。"""

    def __init__(self):
        self.ident = os.getpid() & 0xFFFF
        self.lock = threading.Lock()
        self.targets = []
        for name, t in NODES.items():
            if name == NODE or not t.get("probe") or (t["platform"] == "host") != IS_HOST:
                continue
            if "vtep" in t and t["vtep"] == ME.get("vtep"):
                continue  # 1 つの VTEP を共有する機器どうしは、同じ AS なので互いの経路を持たない
            self.targets.append({
                "ip": t["ip"], "sent": 0, "received": 0, "rtt": None,
                "labels": {
                    "layer": "service" if IS_HOST else "underlay", "dst": name,
                    "scope": "intra-site" if t["site"] == ME["site"] else "inter-site",
                    "path": ("L2" if t["subnet"] == ME["subnet"] else "L3") if IS_HOST else "underlay",
                }})

    @staticmethod
    def checksum(data):
        total = sum(struct.unpack(f"!{len(data) // 2}H", data))
        total = (total >> 16) + (total & 0xFFFF)
        return ~(total + (total >> 16)) & 0xFFFF

    def packet(self, seq):
        payload = b"c9lab-probe-data"
        head = struct.pack("!BBHHH", 8, 0, 0, self.ident, seq)
        return struct.pack("!BBHHH", 8, 0, self.checksum(head + payload), self.ident, seq) + payload

    def loop(self):
        while True:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP) as sock:
                    sock.bind((ME["ip"], 0))
                    self.probe_forever(sock)
            except OSError as exc:  # 起動直後はアドレスがまだない
                log(f"probe socket: {exc!r}")
                time.sleep(2)

    def probe_forever(self, sock):
        seq = 0
        while True:
            started, waiting = time.monotonic(), {}
            for t in self.targets:
                seq = (seq + 1) & 0xFFFF
                waiting[seq] = (t, time.monotonic())
                try:
                    sock.sendto(self.packet(seq), (t["ip"], 0))
                except OSError:
                    pass  # 経路なしも損失として数える
            deadline = started + PROBE_TIMEOUT
            while waiting:
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([sock], [], [], left)[0]:
                    break
                data, addr = sock.recvfrom(2048)
                now = time.monotonic()
                icmp = data[(data[0] & 15) * 4:]
                if len(icmp) < 8:
                    continue
                kind, _, _, ident, rseq = struct.unpack("!BBHHH", icmp[:8])
                if kind == 0 and ident == self.ident and rseq in waiting and waiting[rseq][0]["ip"] == addr[0]:
                    t, sent_at = waiting.pop(rseq)
                    t["rtt"] = now - sent_at
            lost = {t["ip"] for t, _ in waiting.values()}
            with self.lock:  # 結果が出てから送受信を同時に数えるので、途中の値で損失に見えない
                for t in self.targets:
                    t["sent"] += 1
                    if t["ip"] in lost:
                        t["rtt"] = None
                    else:
                        t["received"] += 1
            time.sleep(max(0, PROBE_INTERVAL - (time.monotonic() - started)))

    def samples(self):
        with self.lock:
            snapshot = [dict(t) for t in self.targets]
        for t in snapshot:
            yield "lab_probe_sent_total", t["labels"], t["sent"]
            yield "lab_probe_received_total", t["labels"], t["received"]
            if t["rtt"] is not None:
                yield "lab_probe_rtt_seconds", t["labels"], round(t["rtt"], 7)


class VxlanMeter:
    """上り回線を流れる VXLAN を、対向 VTEP・VNI・向きごとに数える。"""

    def __init__(self):
        self.names = {v["ip"]: name for name, v in VTEPS.items()}
        self.flows = {}

    def loop(self, ifname):
        while True:
            try:
                with socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.ntohs(0x0003)) as sock:
                    self.attach_filter(sock)
                    sock.bind((ifname, 0))
                    self.count_forever(sock)
            except OSError as exc:
                log(f"{ifname}: {exc!r}")
                time.sleep(2)

    @staticmethod
    def attach_filter(sock):
        """カーネル側で IPv4/UDP/4789 だけに絞る (tcpdump -dd 'udp dst port 4789' 相当)。"""
        code = [(0x28, 0, 0, 12), (0x15, 0, 8, 0x0800), (0x30, 0, 0, 23), (0x15, 0, 6, 17),
                (0x28, 0, 0, 20), (0x45, 4, 0, 0x1FFF), (0xB1, 0, 0, 14), (0x48, 0, 0, 16),
                (0x15, 0, 1, VXLAN_PORT), (0x6, 0, 0, 64), (0x6, 0, 0, 0)]
        program = ctypes.create_string_buffer(b"".join(struct.pack("HBBI", *c) for c in code))
        sock.setsockopt(socket.SOL_SOCKET, 26, struct.pack("HL", len(code), ctypes.addressof(program)))

    def count_forever(self, sock):
        while True:
            buf = bytearray(64)  # ヘッダーだけ読めばよい
            _, addr = sock.recvfrom_into(buf)
            udp = 14 + (buf[14] & 15) * 4
            outgoing = addr[2] == socket.PACKET_OUTGOING
            remote = self.names.get(socket.inet_ntoa(bytes(buf[30:34] if outgoing else buf[26:30])))
            if not remote:
                continue
            vni = int.from_bytes(buf[udp + 12:udp + 15], "big")
            flow = self.flows.setdefault(("tx" if outgoing else "rx", remote, vni), [0, 0])
            flow[0] += 1
            flow[1] += self.wire_length(buf)

    @staticmethod
    def wire_length(buf):
        return 14 + int.from_bytes(buf[16:18], "big")  # 外側の IP 全長 + Ethernet ヘッダー

    def samples(self):
        for (direction, remote, vni), (packets, size) in list(self.flows.items()):
            labels = {"direction": direction, "remote": remote, "vni": str(vni),
                      "pair": "|".join(sorted((ME["vtep"], remote)))}
            yield "lab_vxlan_packets_total", labels, packets
            yield "lab_vxlan_bytes_total", labels, size


class RouterState:
    """FRR の状態を読む。"""

    def __init__(self):
        self.ports, self.errors = {}, {}
        for a, ai, b, bi in INVENTORY["links"]:
            if a == NODE:
                self.ports[ai] = b
            if b == NODE:
                self.ports[bi] = a
        self.current = []

    def loop(self):
        while True:
            started, out = time.monotonic(), []
            for read in (self.interfaces, self.bgp, self.bfd, self.vnis, self.routes):
                try:
                    out += read()
                    error = None
                except Exception as exc:  # 使っていない機能があっても、他の値は送る
                    error = repr(exc)
                if error != self.errors.get(read.__name__):
                    log(f"{read.__name__}: {error or 'ok'}")
                    self.errors[read.__name__] = error
            self.current = out
            time.sleep(max(0.5, PUSH_INTERVAL - (time.monotonic() - started)))

    @staticmethod
    def run(*cmd):
        return json.loads(subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=True).stdout or "null")

    def vtysh(self, command):
        return self.run("vtysh", "-c", command)

    def interfaces(self):
        for port in self.ports:
            def read(name):
                with open(f"/sys/class/net/{port}/{name}", encoding="ascii") as f:
                    return f.read().strip()
            labels = {"interface": port}
            yield "gnmi_oper_status", labels, int(read("operstate") == "up")
            yield "gnmi_carrier_transitions", labels, int(read("carrier_changes"))
            for ours, theirs in (("in", "rx"), ("out", "tx")):
                yield f"gnmi_{ours}_octets", labels, int(read(f"statistics/{theirs}_bytes"))
                yield f"gnmi_{ours}_errors", labels, int(read(f"statistics/{theirs}_errors"))
                yield f"gnmi_{ours}_discards", labels, int(read(f"statistics/{theirs}_dropped"))

    def bgp(self):
        up, resets = {}, {}
        for vrf, families in self.vtysh("show bgp vrf all summary json").items():
            for family, body in families.items():
                for neighbor, p in (body.get("peers", {}) if isinstance(body, dict) else {}).items():
                    key = (vrf, neighbor)
                    up[key] = int(p.get("state") == "Established")
                    resets[key] = p.get("connectionsEstablished", 0)
                    labels = {"vrf": vrf, "neighbor": neighbor, "afi": "L2VPN_EVPN" if family == "l2VpnEvpn" else "IPV4_UNICAST"}
                    yield "gnmi_received", labels, p.get("pfxRcd", 0)
                    yield "gnmi_sent", labels, p.get("pfxSnt", 0)
        for (vrf, neighbor), value in up.items():
            labels = {"vrf": vrf, "neighbor": neighbor}
            yield "gnmi_session_state", labels, value
            yield "gnmi_established_transitions", labels, resets[vrf, neighbor]

    def bfd(self):
        for s in self.vtysh("show bfd peers json") or []:
            yield "lab_bfd_up", {"interface": s.get("interface") or s["peer"]}, int(s["status"] == "up")

    def vnis(self):
        for vni in (v["vni"] for v in ME.get("vnis", []) if "vlan" in v):
            v = self.vtysh(f"show evpn vni {vni} json")
            remote = v.get("remoteVteps")
            yield "lab_vni_remote_vteps", {"vni": str(vni)}, len(remote) if isinstance(remote, list) else 0
            macs = self.vtysh(f"show evpn mac vni {vni} json").get("macs", {})
            yield "lab_vxlan_remote_macs", {"vni": str(vni)}, sum(m.get("type") == "remote" for m in macs.values())

    def routes(self):
        names = {v["ip"]: name for name, v in VTEPS.items()}
        for r in self.run("ip", "-j", "route", "show", "proto", "bgp"):
            if r["dst"] in names:
                yield "lab_vtep_route_nexthops", {"vtep": names[r["dst"]]}, len(r.get("nexthops", [1]))

    def samples(self):
        return list(self.current)


class BondState:
    """Linux の bond のうち、実際に使われているメンバーを読む。"""

    def samples(self):
        for name, c in ME["channels"].items():
            try:
                with open(f"/proc/net/bonding/{name}", encoding="ascii") as f:
                    head, *slaves = f.read().split("\nSlave Interface: ")
            except OSError:
                head, slaves = "", []
            active = {port for port, text in (s.split("\n", 1) for s in slaves) if self.in_use(head, port, text)}
            for port, peer in c["members"].items():
                labels = {"channel": name, "interface": port, "peer": peer, "group": c.get("group", "")}
                yield "lab_lag_member_active", labels, int(port in active)

    @staticmethod
    def in_use(head, port, text):
        def value(key, where):
            return where.split(key + ": ", 1)[1].split("\n", 1)[0].strip() if key + ": " in where else None
        if value("MII Status", text) != "up":
            return False
        if "802.3ad" in head:  # LACP で、選ばれた束に入り、送受信できる状態 (collecting と distributing)
            state = int(value("port state", text) or 0)
            return value("Aggregator ID", text) == value("Aggregator ID", head) and state & 0x30 == 0x30
        return value("Currently Active Slave", head) in (None, port)


def sink():
    """試験用トラフィックを受け取って捨てる。"""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("0.0.0.0", SINK_PORT))
        while True:
            sock.recv(2048)


def enter_mgmt_vrf():
    """push するスレッドだけを管理 VRF に移す (他のスレッドは default VRF のまま)。"""
    with open(f"/var/run/netns/ns-{ME['mgmt_vrf']}", "rb") as ns:
        if ctypes.CDLL(None, use_errno=True).setns(ns.fileno(), 0) != 0:
            raise OSError(ctypes.get_errno(), "setns")


def push_loop(sources):
    while "mgmt_vrf" in ME:
        try:
            enter_mgmt_vrf()
            break
        except OSError as exc:  # VRF ができるまで待つ
            log(f"management vrf: {exc!r}")
            time.sleep(2)
    while True:
        started = time.monotonic()
        body = json.dumps({"node": NODE, "samples": [s for src in sources for s in src.samples()]}).encode()
        try:
            urllib.request.urlopen(urllib.request.Request(INVENTORY["collector"], body), timeout=3).close()
        except OSError as exc:
            log(f"push: {exc!r}")
        time.sleep(max(0.5, PUSH_INTERVAL - (time.monotonic() - started)))


def daemonize():
    """動いている agent があれば止めて、入れ替わる。"""
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                args = f.read().split(b"\0")
        except OSError:
            continue
        if int(pid) != os.getpid() and args[1:3] == [os.path.abspath(__file__).encode(), b"--daemon"]:
            os.kill(int(pid), signal.SIGTERM)
    if os.fork():
        os._exit(0)
    os.setsid()
    log_fd = os.open("/var/log/lab-agent.log", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
    os.dup2(log_fd, 1)
    os.dup2(log_fd, 2)


def main():
    sources, jobs = [], []
    if ME.get("probe"):
        prober = Prober()
        sources.append(prober)
        jobs.append((prober.loop, ()))
    if "vtep" in ME:
        meter = VxlanMeter()
        sources.append(meter)
        jobs += [(meter.loop, (i,)) for i in ME["uplinks"]]
    if ME["platform"] == "frr":
        router = RouterState()
        sources.append(router)
        jobs.append((router.loop, ()))
    if "channels" in ME and ME["platform"] != "eos":
        sources.append(BondState())
    if IS_HOST:
        jobs.append((sink, ()))
    for target, args in jobs:
        threading.Thread(target=target, args=args, daemon=True).start()
    push_loop(sources)


if __name__ == "__main__":
    if "--daemon" in sys.argv:
        daemonize()
    main()
