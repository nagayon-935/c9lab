"""containerlab のトポロジと機器の設定から、監視に使う情報 (機器、リンク、BGP、VTEP) を読み取る。"""
import fnmatch
import ipaddress
import os
import re

import yaml

PLATFORMS = {"arista_ceos": "eos", "ceos": "eos", "linux": "linux"}
DEFAULTS = {
    "parts": ["underlay", "overlay", "service"],
    "sites": {},
    "nodes": {},
    "ports": {"grafana": 3000, "prometheus": 9090},
    "link_mbps": 4,
    "map": {},
}


class LabError(Exception):
    pass


def load_settings(path):
    with open(path, encoding="utf-8") as f:
        given = yaml.safe_load(f) or {}
    unknown = set(given) - set(DEFAULTS) - {"topology", "roles"}
    if unknown:
        raise LabError(f"{path}: 知らない項目です: {', '.join(sorted(unknown))}")
    if not given.get("roles"):
        raise LabError(f"{path}: roles (役割: 機器名のパターン) を書いてください")
    settings = {**DEFAULTS, **given}
    settings["ports"] = {**DEFAULTS["ports"], **(given.get("ports") or {})}
    bad = set(settings["parts"]) - set(DEFAULTS["parts"])
    if bad:
        raise LabError(f"{path}: parts に使えるのは underlay、overlay、service です: {', '.join(sorted(bad))}")
    return settings


def match(groups, name, default=None):
    """{"leaf": "RT-L-*", ...} から、名前に合う最初のキーを返す。"""
    for key, patterns in groups.items():
        for p in [patterns] if isinstance(patterns, str) else patterns:
            if fnmatch.fnmatchcase(name, p):
                return str(key)
    return default


def eos_port(name):
    """Et1-2,Po3 のような指定を、gNMI の隣接の表示に合わせた名前 (Et1、Et2、Po3) の一覧にする。"""
    out, kind = [], None
    for part in name.replace("Port-Channel", "Po").replace("Ethernet", "Et").split(","):
        m = re.fullmatch(r"(Et|Po)?(\d+)(?:-(\d+))?", part.strip())
        if not m or not (m[1] or kind):
            raise LabError(f"ポート名を読めません: {name}")
        kind = m[1] or kind
        out += [f"{kind}{i}" for i in range(int(m[2]), int(m[3] or m[2]) + 1)]
    return out


def short_port(name):
    return name.replace("Port-Channel", "Po").replace("Ethernet", "Et")


def blocks(text):
    """字下げのない行を見出しとして、設定を (見出し, 中身の行) に分ける。"""
    head, body = None, []
    for line in text.splitlines():
        if not line.strip() or line.strip() == "!":
            continue
        if not line[0].isspace():
            if head is not None:
                yield head, body
            head, body = line.strip(), []
        else:
            body.append(line)
    if head is not None:
        yield head, body


class Config:
    """機器 1 台の設定から読み取ったもの。"""

    def __init__(self):
        self.loopbacks = {}    # Loopback0 -> 10.1.254.1
        self.addresses = {}    # ポート -> アドレス
        self.channels = {}     # Et1 -> Po1、eth1 -> bond0
        self.lacp_ids = {}     # Po1 -> 複数台で 1 つの相手に見せるための LACP system-id か MLAG の番号
        self.vtep = None       # VXLAN の送信元 (ポート名かアドレス)
        self.vnis = []         # {"vni", "vlan"} または {"vni", "vrf"}
        self.neighbors = []    # {"vrf", "neighbor", "afis"}
        self.listens = []      # {"vrf", "network"}
        self.mgmt_vrf = None
        self.api = True        # 管理 API と admin アカウントが設定済みか


def parse_eos(text):
    c, api = Config(), set()
    source = None
    for head, body in blocks(text):
        lines = [l.strip() for l in body]
        if m := re.fullmatch(r"interface (\S+)", head):
            port = m[1]
            short = short_port(port)
            for l in lines:
                if a := re.match(r"ip address ([\d.]+)/", l):
                    (c.loopbacks if port.startswith("Loopback") else c.addresses)[short] = a[1]
                if a := re.match(r"channel-group (\d+)", l):
                    c.channels[short] = f"Po{a[1]}"
                if a := re.match(r"(lacp system-id \S+|mlag \d+)$", l):
                    c.lacp_ids[short] = a[1]
                if port.startswith("Management") and l.startswith("vrf "):
                    c.mgmt_vrf = l.split()[1]
                if a := re.match(r"vxlan source-interface (\S+)", l):
                    source = a[1]
                if a := re.match(r"vxlan (vlan|vrf) (\S+) vni (\d+)", l):
                    c.vnis.append({"vni": int(a[3]), a[1]: int(a[2]) if a[1] == "vlan" else a[2]})
        elif head == "management api http-commands" and "no shutdown" in lines:
            api.add("http")
        elif head == "management api gnmi" and any(l.startswith("transport grpc") for l in lines):
            api.add("gnmi")
        elif head.startswith("username admin "):
            api.add("user")
        elif head.startswith("router bgp "):
            parse_eos_bgp(c, lines)
    c.vtep = c.loopbacks.get(source)
    c.api = api == {"http", "gnmi", "user"}
    return c


def parse_eos_bgp(c, lines):
    vrf, afi, default_v4 = "default", None, True
    groups, members, active = {}, {}, {}
    for l in lines:
        if l == "no bgp default ipv4-unicast":
            default_v4 = False
        elif m := re.fullmatch(r"vrf (\S+)", l):
            vrf, afi = m[1], None
        elif re.fullmatch(r"vlan \S+|vlan-aware-bundle \S+", l):
            afi = None
        elif m := re.match(r"address-family (\S+)", l):
            afi = m[1]
        elif m := re.match(r"bgp listen range (\S+) peer-group", l):
            c.listens.append({"vrf": vrf, "network": m[1]})
        elif m := re.match(r"neighbor interface (\S+) peer-group (\S+)", l):
            for port in eos_port(m[1]):
                members[vrf, port] = m[2]
        elif m := re.match(r"neighbor ([\d.]+) peer group (\S+)", l):
            members[vrf, m[1]] = m[2]
        elif m := re.match(r"neighbor ([\d.]+) remote-as", l):
            members.setdefault((vrf, m[1]), None)
        elif m := re.match(r"neighbor (\S+) activate", l):
            active.setdefault((vrf, m[1]), set()).add(afi)
    for (v, n), group in members.items():
        afis = active.get((v, n), set()) | active.get((v, group), set())
        if default_v4:
            afis = afis | {"ipv4"}
        c.neighbors.append({"vrf": v, "neighbor": n, "afis": afis})


def parse_frr(text):
    c = Config()
    vrf, afi, default_v4, members, active = None, "ipv4", True, {}, {}
    for head, body in blocks(text):
        lines = [l.strip() for l in body]
        if m := re.match(r"interface (\S+)", head):
            for l in lines:
                if a := re.match(r"ip address ([\d.]+)/", l):
                    (c.loopbacks if m[1] == "lo" else c.addresses)[m[1]] = a[1]
        if not (m := re.match(r"router bgp \d+(?: vrf (\S+))?", head)):
            continue
        vrf = m[1] or "default"
        for l in lines:
            if l == "no bgp default ipv4-unicast":
                default_v4 = False
            elif m := re.match(r"address-family (ipv4 unicast|l2vpn evpn|\S+)", l):
                afi = {"ipv4 unicast": "ipv4", "l2vpn evpn": "evpn"}.get(m[1], m[1])
            elif m := re.match(r"neighbor (\S+) (?:interface )?(?:remote-as|peer-group)(?: (\S+))?$", l):
                if m[2]:  # 後ろに何もない peer-group は、グループそのものの宣言
                    members[vrf, m[1]] = m[2]
            elif m := re.match(r"neighbor (\S+) activate", l):
                active.setdefault((vrf, m[1]), set()).add(afi)
    groups = {g for g in members.values()}
    for (v, n), group in members.items():
        if n in groups:
            continue
        afis = active.get((v, n), set()) | active.get((v, group), set())
        if default_v4:
            afis = afis | {"ipv4"}
        c.neighbors.append({"vrf": v, "neighbor": n, "afis": afis})
    return c


def parse_linux_exec(c, commands):
    """exec の ip コマンドから、アドレスと VXLAN の設定を読む。"""
    for cmd in commands:
        if m := re.search(r"ip addr(?:ess)? add (.*)", cmd):
            address = re.search(r"([\d.]+/\d+)", m[1])
            dev = re.search(r"dev (\S+)", m[1])
            if address and dev and dev[1] != "lo" and not address[1].startswith("127."):
                c.addresses[dev[1]] = address[1]
        if m := re.search(r"ip link set (?:dev )?(\S+) master (bond\S*)", cmd):
            c.channels[m[1]] = m[2]
        if m := re.search(r"ip link add .*type vxlan (.*)", cmd):
            vni, local = re.search(r"\b(?:id|vni) (\d+)", m[1]), re.search(r"local ([\d.]+)", m[1])
            if vni and local:
                c.vtep = local[1]
                c.vnis.append({"vni": int(vni[1]), "vlan": None})


def common_name(names):
    """RT-GW-01 と RT-GW-02 -> RT-GW-01/02"""
    prefix = os.path.commonprefix(names)
    prefix = prefix[:prefix.rfind("-") + 1]
    return prefix + "/".join(n[len(prefix):] for n in names)


class Lab:
    def __init__(self, folder):
        self.folder = folder
        settings_path = os.path.join(folder, "monitoring.yml")
        if not os.path.exists(settings_path):
            raise LabError(f"{settings_path} がありません。README の「設定ファイル」を見て作ってください")
        self.settings = load_settings(settings_path)
        self.topology_path = self.find_topology()
        with open(self.topology_path, encoding="utf-8") as f:
            self.topology = yaml.safe_load(f)
        self.name = self.topology["name"]
        self.parts = [p for p in DEFAULTS["parts"] if p in self.settings["parts"]]
        self.read_nodes()
        self.read_links()
        self.find_vteps()
        self.find_sessions()
        self.find_channels()
        self.find_expected()

    def has(self, part):
        return part in self.parts

    def find_topology(self):
        given = self.settings.get("topology")
        if given:
            return os.path.join(self.folder, given)
        found = [f for f in sorted(os.listdir(self.folder))
                 if f.endswith((".clab.yml", ".clab.yaml")) and not f.startswith(".") and ".mon.clab." not in f]
        if len(found) != 1:
            raise LabError(f"{self.folder}: *.clab.yml が {len(found)} 個あります。monitoring.yml の topology で指定してください")
        return os.path.join(self.folder, found[0])

    def container(self, node):
        """containerlab が付けるコンテナ名。"""
        prefix = self.topology.get("prefix", "clab")
        if prefix == "":
            return node
        if prefix == "__lab-name":
            return f"{self.name}-{node}"
        return f"{prefix}-{self.name}-{node}"

    def inherited(self, node, key):
        """defaults、kind、group、node の順に探し、近いものを優先する。"""
        topo = self.topology["topology"]
        n = topo["nodes"][node] or {}
        group = topo.get("groups", {}).get(n.get("group"), {}) or {}
        defaults = topo.get("defaults", {}) or {}
        kind = n.get("kind") or group.get("kind") or defaults.get("kind")
        levels = [defaults, topo.get("kinds", {}).get(kind) or {}, group, n]
        if key in ("binds", "exec"):
            return [x for level in levels for x in level.get(key) or []]
        return kind if key == "kind" else next((l[key] for l in reversed(levels) if key in l), None)

    def read_nodes(self):
        s, self.nodes, self.configs, self.texts = self.settings, {}, {}, {}
        for name in self.topology["topology"]["nodes"]:
            role = match(s["roles"], name)
            if role is None:
                raise LabError(f"{name} の役割が分かりません。monitoring.yml の roles に加えてください (監視しない機器は ignore)")
            if role == "ignore":
                continue
            kind = self.inherited(name, "kind")
            platform = PLATFORMS.get(kind)
            if platform is None:
                raise LabError(f"{name}: {kind} にはまだ対応していません (対応: {', '.join(PLATFORMS)})")
            if platform == "eos":
                path = self.inherited(name, "startup-config")
                if not path:
                    raise LabError(f"{name}: startup-config がないので、設定を読めません")
                self.texts[name] = self.read(path)
                config = parse_eos(self.texts[name])
            else:
                platform = "host" if role == "host" else "frr"
                frr = [b.split(":")[0] for b in self.inherited(name, "binds") if b.split(":")[1].endswith("/frr.conf")]
                self.texts[name] = self.read(frr[-1]) if frr else ""
                config = parse_frr(self.texts[name])
                parse_linux_exec(config, self.inherited(name, "exec"))
            self.configs[name] = config
            override = s["nodes"].get(name) or {}
            self.nodes[name] = node = {
                "role": role, "site": match(s["sites"], name, "main"),
                "platform": platform, "address": self.container(name)}
            loopbacks = config.loopbacks
            node["ip"] = override.get("ip") or loopbacks.get("Loopback0") or next(iter(loopbacks.values()), None)
            if role == "host":
                address = override.get("ip") or next((a for a in config.addresses.values() if "/" in a), "")
                node["ip"] = address.split("/")[0]
                node["subnet"] = str(ipaddress.ip_interface(address).network) if "/" in address else ""
            if not node["ip"]:
                raise LabError(f"{name} のアドレスが分かりません。monitoring.yml の nodes: {{{name}: {{ip: ...}}}} で指定してください")
            if config.mgmt_vrf:
                node["mgmt_vrf"] = config.mgmt_vrf

    def read(self, path):
        with open(os.path.join(self.folder, path), encoding="utf-8") as f:
            return f.read()

    def read_links(self):
        self.links = []
        for link in self.topology["topology"].get("links", []):
            ends = [e.split(":") for e in link["endpoints"]]
            if len(ends) == 2 and all(n in self.nodes for n, _ in ends):
                self.links.append([(n, self.port(n, i)) for n, i in ends])

    def port(self, node, name):
        """トポロジのポート名を、監視で使う名前に直す。"""
        if self.nodes[node]["platform"] == "eos":
            return "Ethernet" + re.sub(r"^\D+", "", name).replace("_", "/")
        return name

    def kind(self, a, b):
        roles = {self.nodes[a]["role"], self.nodes[b]["role"]}
        return "access" if "host" in roles else "dci" if "dci" in roles else "fabric"

    def ends(self, node):
        """(自分のポート, 相手, 相手のポート) の一覧。"""
        for a, b in self.links:
            if a[0] == node:
                yield a[1], *b
            if b[0] == node:
                yield b[1], *a

    def find_vteps(self):
        owners = {}
        for name, c in self.configs.items():
            if c.vtep and c.vnis and self.has("overlay"):
                owners.setdefault(c.vtep, []).append(name)
        self.vteps = {}
        for ip, names in owners.items():  # 1 つのアドレスを複数台で共有していれば、まとめて 1 つの VTEP とする
            vtep = names[0] if len(names) == 1 else common_name(names)
            vnis = {v["vni"]: v for n in names for v in self.configs[n].vnis}
            self.vteps[vtep] = {"ip": ip, "members": names, "vnis": [vnis[k] for k in vnis],
                                "site": self.nodes[names[0]]["site"]}
            for n in names:
                self.nodes[n]["vtep"] = vtep
                self.nodes[n]["vnis"] = self.configs[n].vnis
        for n, node in self.nodes.items():
            if node["platform"] != "host":
                node["uplinks"] = ["eth" + re.sub(r"^\D+", "", p).replace("/", "_") for p, peer, _ in self.ends(n)
                                   if self.kind(n, peer) != "access"]
        if self.has("overlay") and not self.vteps:
            raise LabError("VXLAN の設定が見つかりません。overlay が不要なら、monitoring.yml の parts から外してください")

    def owner(self, ip):
        for n, c in self.configs.items():
            if ip in [a.split("/")[0] for a in (*c.loopbacks.values(), *c.addresses.values())]:
                return n
        return None

    def port_peers(self, node, neighbor):
        """インターフェース指定の隣接の相手。Port-Channel はメンバーの先をまとめる。"""
        channels = self.configs[node].channels
        peers = []
        for port, peer, _ in self.ends(node):
            short = short_port(port)
            if neighbor in (short, channels.get(short)) and peer not in peers:
                peers.append(peer)
        return peers

    def find_sessions(self):
        self.sessions = []
        for node, c in self.configs.items():
            if self.nodes[node]["role"] == "host":
                continue
            for s in c.neighbors:
                peers = [self.owner(s["neighbor"])] if re.match(r"[\d.]+$", s["neighbor"]) else self.port_peers(node, s["neighbor"])
                peers = [p for p in peers if p]
                if peers:  # 相手がこのラボにない隣接は、監視しない
                    self.add_session(node, s["vrf"], s["neighbor"], "/".join(peers), s["afis"])
            for s in c.listens:  # 待ち受けは、BGP を張りに来るサーバーが直結しているときだけ
                network = ipaddress.ip_network(s["network"])
                for _, peer, _ in self.ends(node):
                    p = self.nodes[peer]
                    if p["role"] == "host" and self.configs[peer].neighbors and ipaddress.ip_address(p["ip"]) in network:
                        self.add_session(node, s["vrf"], p["ip"], peer, {"ipv4"})
        talkers = {s["node"] for s in self.sessions if s["layer"] == "overlay"}
        transit = [n for n in talkers if "vtep" not in self.nodes[n]]
        for n in transit or talkers:  # EVPN 経路は、全経路を持つ中継役で数える
            self.nodes[n]["evpn_rib"] = True

    def add_session(self, node, vrf, neighbor, peer, afis):
        layers = ["tenant"] if vrf != "default" else \
            (["underlay"] if "ipv4" in afis else []) + (["overlay"] if "evpn" in afis else [])
        for layer in layers:
            if layer == "underlay" or self.has("overlay"):
                self.sessions.append({"node": node, "layer": layer, "vrf": vrf, "neighbor": neighbor, "peer": peer})

    def find_channels(self):
        """Port-Channel と bond のメンバーと、正常時の使用中と待機の数を決める。

        相手が同じ LACP system-id (EVPN マルチホーミング) か MLAG なら、複数台でも 1 つの相手とみなし、全メンバーを使う。
        別々の相手にまたがっていれば、LACP は 1 台の相手だけを選ぶので、残りは待機になる。
        """
        self.split = set()  # 上り回線が、別々の機器にまたがる Port-Channel だけの機器
        for node, c in self.configs.items():
            for channel in dict.fromkeys(c.channels.values()):
                members, partners = {}, {}
                for port, peer, peer_port in self.ends(node):
                    if c.channels.get(short_port(port)) == channel:
                        members[port] = peer
                        other = self.configs[peer]
                        partner = other.lacp_ids.get(other.channels.get(short_port(peer_port)), peer)
                        partners.setdefault(partner, []).append((peer, peer_port))
                if not members:
                    continue
                active = max(len(v) for v in partners.values())
                info = self.channel(node, channel)
                info.update(members=members, active=active, standby=len(members) - active)
                if len(partners) < 2:
                    continue
                group = f"{node} {info['name']}"
                info["group"] = group
                for peer, peer_port in (x for v in partners.values() for x in v):
                    other = self.configs[peer].channels.get(short_port(peer_port))
                    if other:  # 相手側から見ると、選ばれなかったほうは束ごと待機になる
                        self.channel(peer, other)["group"] = group
                self.mark_standby(node, channel, set(members.values()))

    def channel(self, node, channel):
        found = self.nodes[node].setdefault("channels", {})
        return found.setdefault(channel, {"name": channel.replace("Po", "Port-Channel") if channel.startswith("Po") else channel})

    def mark_standby(self, node, channel, peers):
        """選ばれなかった相手とは BGP を張れないので、その組に印を付ける。"""
        uplinks = {peer for _, peer, _ in self.ends(node) if self.kind(node, peer) != "access"}
        only = uplinks == peers  # 他に上り回線がなければ、EVPN も張れない
        if only:
            self.split.add(node)
        for s in self.sessions:
            if s["node"] in peers and s["peer"] == node and (s["layer"] == "underlay" or only):
                s["standby"] = f"{node} {channel} {s['layer']} in"
            if s["node"] == node and s["peer"] in peers and s["layer"] == "overlay" and only:
                s["standby"] = f"{node} {channel} overlay out"

    def find_expected(self):
        """疎通を測る機器と、正常時の数 (VTEP、MAC、経路) を決める。"""
        for n, v in self.nodes.items():
            host = v["platform"] == "host"
            v["probe"] = self.has("service") if host else "vtep" in v or not self.has("overlay")
            if "vtep" not in v:
                continue
            l2 = [x for x in v["vnis"] if "vlan" in x]
            v["expected_vteps"] = {str(x["vni"]): self.expected_vteps(n, x["vni"]) for x in l2}
            v["expected_macs"] = {str(x["vni"]): self.expected_macs(n, x["vni"]) for x in l2}
            paths = sum(s["node"] == n and s["layer"] == "underlay" for s in self.sessions)
            v["expected_nexthops"] = {  # Port-Channel の先の VTEP は、どの機器につながるか決まらないので 1 本あればよい
                name: 1 if self.split.issuperset(t["members"]) else paths for name, t in self.vteps.items() if name != v["vtep"]}

    def expected_macs(self, node, vni):
        """同じ VNI の離れた VTEP だけにつながるサーバーの数。"""
        remote = 0
        for h in self.names("host"):
            leaves = [peer for _, peer, _ in self.ends(h) if "vtep" in self.nodes[peer]]
            remote += bool(leaves) and node not in leaves and any(vni in self.l2_vnis(p) for p in leaves)
        return remote

    def names(self, role):
        return [n for n, v in self.nodes.items() if v["role"] == role]

    def sites(self):
        return list(dict.fromkeys(v["site"] for v in self.nodes.values()))

    def l2_vnis(self, node):
        return [v["vni"] for v in self.nodes[node].get("vnis", []) if "vlan" in v]

    def vtep_pairs(self):
        """同じ VNI を持つ VTEP の組。それ以外の組の間に VXLAN は流れない。"""
        vnis = {n: {v["vni"] for v in t["vnis"]} for n, t in self.vteps.items()}
        names = sorted(self.vteps)
        return [(a, b) for i, a in enumerate(names) for b in names[i + 1:] if vnis[a] & vnis[b]]

    def expected_vteps(self, node, vni):
        me = self.nodes[node]["vtep"]
        return sum(name != me and vni in [v["vni"] for v in t["vnis"]] for name, t in self.vteps.items())
