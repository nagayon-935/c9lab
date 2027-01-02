#!/usr/bin/env python3
"""containerlab のラボに、監視一式 (収集、アラート、Grafana の画面) を付ける。

  ./generate.py ラボのフォルダ            生成する
  ./generate.py ラボのフォルダ --reload   生成して、起動中のラボの監視に反映する
  ./generate.py ラボのフォルダ --check    生成済みのファイルが最新か確かめる (書き換えない)

ラボのフォルダに monitoring.yml が必要。元のトポロジファイルと機器の設定は変更しない。
"""
import argparse
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys

import yaml

import dashboards
from lab import Lab, LabError

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = "monitoring"
MARK = "monitoring-kit/generate.py が作るファイル"
IMAGES = {
    "gnmic": "ghcr.io/openconfig/gnmic:0.50.0",
    "collector": "ghcr.io/nagayon-935/network-images/frr:10.5.1",  # Python が入っているので流用する
    "loki": "grafana/loki:3.6.24",
    "prometheus": "prom/prometheus:v3.17.0",
    "grafana": "grafana/grafana:13.4.1",
}
WEATHERMAP = "tamirsuliman-weathermap-panel@1.7.0"


def source(path):
    with open(os.path.join(HERE, path), encoding="utf-8") as f:
        return f.read()


def dump_json(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def collector_ip(lab):
    """cEOS の管理 VRF では名前を引けないので、agent の送り先は固定アドレスにする。"""
    subnet = (lab.topology.get("mgmt") or {}).get("ipv4-subnet", "172.20.20.0/24")
    return str(ipaddress.ip_network(subnet).network_address + 250)


def inventory(lab):
    return {
        "collector": f"http://{collector_ip(lab)}:9343/push",
        "loki": f"http://{lab.container('loki')}:3100/loki/api/v1/push",
        "nodes": lab.nodes, "vteps": lab.vteps,
        "links": [[a[0], a[1], b[0], b[1]] for a, b in lab.links],
        "sessions": lab.sessions,
        "pairs": ["|".join(p) for p in lab.vtep_pairs()],
    }


def dump_inventory(data):
    """1 項目を 1 行にして、差分を読みやすくする。"""
    def one(v):
        return json.dumps(v, ensure_ascii=False)
    parts = []
    for key, value in data.items():
        if isinstance(value, dict):
            text = "{\n" + ",\n".join(f"    {one(k)}: {one(v)}" for k, v in value.items()) + "\n  }"
        elif isinstance(value, list):
            text = "[\n" + ",\n".join(f"    {one(v)}" for v in value) + "\n  ]"
        else:
            text = one(value)
        parts.append(f"  {one(key)}: {text}")
    return "{\n" + ",\n".join(parts) + "\n}\n"


def rules(lab):
    """使わない部品のアラートを除く。"""
    recording, *groups = source("templates/rules.yml").rstrip().split("\n\n  - name: ")
    return "\n\n  - name: ".join([recording] + [g for g in groups if g.split()[0] in lab.parts]) + "\n"


def neighbor_rules(lab):
    """ifindex は 16 進数で、EthernetN は N、Port-ChannelN は 1000000 + N。"""
    ports = {s["neighbor"] for s in lab.sessions if re.fullmatch(r"(Et|Po)\d+", s["neighbor"])
             and lab.nodes[s["node"]]["platform"] == "eos"}
    out = []
    for port in sorted(ports, key=lambda p: (p[:2], int(p[2:]))):
        index = int(port[2:]) + (1000000 if port.startswith("Po") else 0)
        out.append("      - source_labels: [neighbor_neighbor_address]\n"
                   f"        regex: 'fe80:{index >> 16:x}:{index & 0xffff:x}:0:.+'\n"
                   f"        target_label: neighbor\n        replacement: {port}")
    return "\n".join(out)


def files(lab):
    """生成するファイル (ラボのフォルダからの相対パス -> 中身)。"""
    names = {k: lab.container(k) for k in IMAGES}
    targets = "\n".join(
        f'  {n}: {{address: "{v["address"]}:6030", event-tags: {{node: {n}, role: {v["role"]}, site: {v["site"]}}}}}'
        for n, v in lab.nodes.items() if v["platform"] == "eos")
    out = {
        "inventory.json": dump_inventory(inventory(lab)),
        "gnmic/gnmic.yml": source("templates/gnmic.yml").replace("@TARGETS@", targets),
        "prometheus/prometheus.yml": source("templates/prometheus.yml")
        .replace("@GNMIC@", names["gnmic"]).replace("@COLLECTOR@", names["collector"])
        .replace("@NEIGHBORS@\n", neighbor_rules(lab) + "\n" if neighbor_rules(lab) else ""),
        "prometheus/rules.yml": rules(lab),
        "grafana/provisioning/dashboards/default.yml": source("templates/provisioning/dashboards/default.yml"),
        "grafana/provisioning/datasources/datasources.yml": source("templates/provisioning/datasources/datasources.yml")
        .replace("@PROMETHEUS@", names["prometheus"]).replace("@LOKI@", names["loki"]),
        "agent/agent.py": source("runtime/agent.py"),
        "collector/collector.py": source("runtime/collector.py"),
    }
    for name, board in dashboards.build(lab).items():
        out[f"grafana/dashboards/{name}.json"] = dump_json(board)
    if lab.names("host") and lab.has("service"):
        out["traffic.sh"] = source("runtime/traffic.sh").replace("@PREFIX@", lab.container("")).replace("SV-01 SV-02", " ".join(lab.names("host")[:2]))
    if any(api_missing(lab, n) for n in lab.nodes):
        out["agent/enable-api.sh"] = source("runtime/enable-api.sh")
    out = {os.path.join(OUT, k): v for k, v in out.items()}
    out[topology_name(lab)] = topology(lab)
    return out


def api_missing(lab, node):
    return lab.nodes[node]["platform"] == "eos" and not lab.configs[node].api


def topology_name(lab):
    return re.sub(r"\.clab\.ya?ml$", ".mon.clab.yml", os.path.basename(lab.topology_path))


def topology(lab):
    """元のトポロジに、agent と監視用のコンテナを加える。"""
    topo = lab.topology["topology"]
    clash = set(IMAGES) & set(topo["nodes"])
    if clash:
        raise LabError(f"監視用のコンテナと同じ名前の機器があります: {', '.join(sorted(clash))}")
    for n, v in lab.nodes.items():
        spec = topo["nodes"][n] = topo["nodes"][n] or {}
        if api_missing(lab, n):
            spec.setdefault("binds", []).append(f"{OUT}/agent/enable-api.sh:/opt/monitor/enable-api.sh:ro")
            spec.setdefault("exec", []).append(f"bash /opt/monitor/enable-api.sh {v.get('mgmt_vrf', '')}".strip())
        if v.get("probe") or v["platform"] == "frr":
            spec.setdefault("binds", []).extend([f"{OUT}/agent/agent.py:/opt/monitor/agent.py:ro",
                                                 f"{OUT}/inventory.json:/opt/monitor/inventory.json:ro"])
            spec.setdefault("exec", []).append("python3 /opt/monitor/agent.py --daemon")
    ports = lab.settings["ports"]
    topo["nodes"].update({
        "gnmic": {"kind": "linux", "image": IMAGES["gnmic"], "binds": [f"{OUT}/gnmic/gnmic.yml:/etc/gnmic/gnmic.yml:ro"],
                  "cmd": "--config /etc/gnmic/gnmic.yml subscribe"},
        "collector": {"kind": "linux", "image": IMAGES["collector"], "mgmt-ipv4": collector_ip(lab),
                      "entrypoint": "python3", "cmd": "/opt/monitor/collector.py",
                      "binds": [f"{OUT}/collector/collector.py:/opt/monitor/collector.py:ro",
                                f"{OUT}/inventory.json:/opt/monitor/inventory.json:ro"]},
        "loki": {"kind": "linux", "image": IMAGES["loki"]},
        "prometheus": {"kind": "linux", "image": IMAGES["prometheus"],
                       "binds": [f"{OUT}/prometheus/{f}:/etc/prometheus/{f}:ro" for f in ("prometheus.yml", "rules.yml")],
                       "ports": [f"127.0.0.1:{ports['prometheus']}:9090"]},
        "grafana": {"kind": "linux", "image": IMAGES["grafana"],
                    "binds": [f"{OUT}/grafana/provisioning:/etc/grafana/provisioning:ro",
                              f"{OUT}/grafana/dashboards:/var/lib/grafana/dashboards:ro"],
                    "env": {"GF_AUTH_ANONYMOUS_ENABLED": "true", "GF_AUTH_ANONYMOUS_ORG_ROLE": "Viewer",
                            "GF_AUTH_DISABLE_LOGIN_FORM": "true",
                            "GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH": "/var/lib/grafana/dashboards/overview.json",
                            "GF_ANALYTICS_REPORTING_ENABLED": "false", "GF_ANALYTICS_CHECK_FOR_UPDATES": "false",
                            "GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES": "false", "GF_NEWS_NEWS_FEED_ENABLED": "false",
                            "GF_PLUGINS_PREINSTALL": WEATHERMAP},
                    "ports": [f"127.0.0.1:{ports['grafana']}:3000"]}})
    # defaults の種類が linux でなくても、監視用のコンテナは linux のまま。kinds.linux の binds は引き継がれる
    body = yaml.safe_dump(lab.topology, sort_keys=False, allow_unicode=True, width=10 ** 6)
    return f"# {MARK}。直接編集せず、{os.path.basename(lab.topology_path)} か monitoring.yml を直して作り直す\n{body}"


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return None


def reload(lab):
    """監視用のコンテナを再起動し、agent を入れ替える。機器とサーバーの通信には影響しない。"""
    jobs = [["docker", "restart", *(lab.container(k) for k in ("gnmic", "collector", "grafana"))],
            # 再起動すると、消えたアラートが 5 分ほど残って見えるので、設定だけを読み直させる
            ["docker", "kill", "-s", "HUP", lab.container("prometheus")]]
    jobs += [["docker", "exec", v["address"], "python3", "/opt/monitor/agent.py", "--daemon"]
             for v in lab.nodes.values() if v["probe"] or v["platform"] == "frr"]
    running = [(j, subprocess.Popen(j, stdout=subprocess.DEVNULL)) for j in jobs]
    failed = [j for j, p in running if p.wait()]
    for j in failed:
        print(f"失敗: {' '.join(j)}")
    return 1 if failed else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("lab", help="ラボのフォルダ")
    parser.add_argument("--check", action="store_true", help="生成済みのファイルが最新か確かめる")
    parser.add_argument("--reload", action="store_true", help="起動中のラボの監視に反映する")
    args = parser.parse_args()
    lab = Lab(args.lab)
    wanted = files(lab)
    changed = [p for p, text in wanted.items() if read(os.path.join(args.lab, p)) != text]
    if args.check:
        for p in changed:
            print(f"古い: {p}")
        return 1 if changed else 0
    for p in changed:
        path = os.path.join(args.lab, p)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:  # 上書きなので、bind mount 中のファイルにも反映される
            f.write(wanted[p])
        if p.endswith(".sh"):
            shutil.copymode(os.path.join(HERE, "runtime/traffic.sh"), path)
    layers = {k: sum(s["layer"] == k for s in lab.sessions) for k in ("underlay", "overlay", "tenant")}
    print(f"{lab.name}: 機器 {len(lab.nodes)}、リンク {len(lab.links)}、BGP {layers}、VTEP {len(lab.vteps)}")
    print(f"{len(changed)} 個のファイルを書きました" if changed else "変更はありません")
    if args.reload:
        return reload(lab)
    print(f"起動: containerlab deploy -t {os.path.join(args.lab, topology_name(lab))}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except LabError as exc:
        sys.exit(f"エラー: {exc}")
