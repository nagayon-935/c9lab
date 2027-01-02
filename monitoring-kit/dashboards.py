"""templates/dashboards の 4 つの画面に、ラボごとの図、機器名、VNI、正常時の数を入れる。"""
import json
import os
import re

import maps

HERE = os.path.dirname(os.path.abspath(__file__))
SERIES = ("#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#9a6ddb", "#7a9e1f", "#58a6c9")
ROLE_NAMES = {"dci": "DCI", "bgw": "BGW", "gw": "GW", "spine": "Spine", "leaf": "Leaf", "pe": "PE", "p": "P"}
GREEN, YELLOW, RED = "#0aac23", "#fbb315", "#dc3c3d"


def role_name(role):
    return ROLE_NAMES.get(role, role)


def target(ref, expr, legend, instant=False):
    return {"refId": ref, "datasource": maps.DS, "expr": expr, "legendFormat": legend, "instant": instant, "range": not instant}


def series(panel, rows):
    """(式, 凡例) の一覧から、色を固定した折れ線を作る。"""
    panel["targets"] = [target(chr(65 + i), expr, name) for i, (expr, name) in enumerate(rows)]
    panel["fieldConfig"]["overrides"] = colors([name for _, name in rows])


def colors(names, matcher="byName"):
    return [{"matcher": {"id": matcher, "options": n},
             "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": SERIES[i % len(SERIES)]}}]}
            for i, n in enumerate(names)]


def counts(panel, metric, expected_metric, expected, unit, by):
    """正常時の数と比べる帯。全機器で同じ数ならその数を、違うなら足りない数を表示する。"""
    values = set(expected)
    if len(values) == 1:
        n = values.pop()
        mapping = {str(i): {"text": f"{i} {unit}", "color": GREEN if i == n else YELLOW if i else RED, "index": n - i}
                   for i in range(n, -1, -1)}
        set_mapping(panel, mapping)
        return f"正常時は {n} {unit}"
    mapping = {str(i): {"text": f"{i} {unit}不足" if i else "正常", "color": YELLOW if i else GREEN, "index": i}
               for i in range(max(values, default=1) + 1)}
    set_mapping(panel, mapping)
    missing = f"clamp_min({expected_metric} - on ({by}) {metric}, 0)"
    panel["targets"][0]["expr"] = f"max by (node) ({missing})" if "vtep" in by else missing
    return "正常時より足りない数を表示する"


def set_mapping(panel, options):
    panel["fieldConfig"]["defaults"]["mappings"] = [{"type": "value", "options": options}]


def load(name):
    with open(os.path.join(HERE, "templates/dashboards", f"{name}.json"), encoding="utf-8") as f:
        board = json.load(f)
    return board, {p["id"]: p for p in board["panels"]}


def build(lab):
    boards = {"overview": overview(lab), "underlay": underlay(lab), "node": node(lab)}
    if lab.has("overlay"):
        boards["overlay"] = overlay(lab)
    for board in boards.values():
        board["tags"] = [lab.name]
        board["links"][0]["tags"] = [lab.name]
    return boards


def drop(board, ids):
    board["panels"] = [p for p in board["panels"] if p["id"] not in ids]


def probed(lab, hosts):
    return [n for n, v in lab.nodes.items() if v.get("probe") and (v["platform"] == "host") == hosts]


def overview(lab):
    board, panel = load("overview")
    guide = maps.mbps(lab.settings["link_mbps"] * 1e6)
    p = panel[7]
    p["description"] = (
        "矢印の向きに流れる通信量。線にカーソルを合わせると、両方向の値と破棄、グラフが出る。機器をクリックすると詳細、"
        "線をクリックするとアンダーレイの画面を開く。下のスライダーで過去の状態を再生できる。黄色は、損失なしで流せる目安 "
        f"(片方向 {guide}) に近い状態。Bandwidth と Throughput はこの {guide} を基準にした値")
    p["targets"] = [
        target("T", "sum by (node, interface) (lab:link_tx:bps)", "tx {{node}} {{interface}}"),
        target("R", 'sum by (node, interface) (lab:link_rx:bps{kind="access"})', "rx {{node}} {{interface}}"),
        target("U", "sum by (node, interface) (lab:link_up or on (node, interface) lab_link_info)", "up {{node}} {{interface}}"),
        target("D", "sum by (node, interface) (lab:link_discards:pps)", "drop {{node}} {{interface}}"),
        target("S", "sum by (node) (lab:node_map_state)", "state {{node}}")]
    if has_channels(lab):
        p["targets"].append(target("L", "max by (node, interface) (lab:lag_member_state)", "lag {{node}} {{interface}}"))
        p["description"] += "。小さな枠は Port-Channel のメンバーで、緑は使用中、青は待機、赤は断"
    p["options"] = {"weathermap": maps.underlay_map(lab)}

    hosts = len(probed(lab, True))
    panel[5]["description"] = re.sub(r"全 \d+ 組", f"全 {hosts * (hosts - 1)} 組", panel[5]["description"])
    if lab.has("overlay"):
        p = panel[8]
        p["options"]["root"]["elements"] = maps.overlay_map(lab)
        p["description"] = ("VTEP の組ごとの VXLAN 通信量。両端が受信した量の合計。細い灰色の線は疎通確認だけのトンネルで、"
                            "100 kbps 以上になると値が出る。VNI ごとと向きごとの値はオーバーレイの画面で確認できる")
        p["targets"][0]["expr"] = "max by (vtep) (lab:node_map_state * on (node) group_left (vtep) lab_vtep_info)"
        p["targets"][0]["legendFormat"] = "{{vtep}}"
        for t in p["targets"][1:]:  # まだ通信のない組も 0 として出す
            t["expr"] = "lab:vxlan_pair:bps or on (pair) 0 * sum by (pair) (lab_vtep_pair)"
        steps = maps.overlay_steps(lab)
        p["fieldConfig"]["defaults"]["max"] = steps[-1][0]
        p["fieldConfig"]["defaults"]["thresholds"]["steps"] = [{"color": c, "value": v or None} for v, c in steps]
    else:
        drop(board, {4, 8})
        panel[7]["gridPos"].update(w=24)
    if not lab.has("service"):
        drop(board, {5})
        panel[10]["targets"].pop()
    stats = [p for p in board["panels"] if p["type"] == "stat"]
    for i, p in enumerate(stats):
        p["gridPos"].update(x=i * 24 // len(stats), w=24 // len(stats))
    return board


def sides(lab, lower, upper):
    """2 つの役割の間の通信量。下の段の機器のポートで数える。"""
    kind = "dci" if "dci" in (lower, upper) else "fabric"
    peers = {lab.nodes[peer]["role"] for n in lab.names(lower) for _, peer, _ in lab.ends(n) if lab.kind(n, peer) == kind}
    chosen = f'role="{lower}", kind="{kind}"'
    if peers != {upper}:  # 同じ種類のリンクに別の役割の相手もいるので、相手の名前で絞る
        chosen = f'role="{lower}", peer=~"{"|".join(lab.names(upper))}"'
    half = " / 2" if lower == upper else ""  # 両端で数えるので半分にする
    return f"sum(lab:link_rx:bps{{{chosen}}} + lab:link_tx:bps{{{chosen}}}){half}"


def underlay(lab):
    board, panel = load("underlay")
    order = {role: i for i, role in enumerate(lab.settings["roles"])}
    between = []
    for a, b in lab.links:
        roles = sorted((lab.nodes[a[0]]["role"], lab.nodes[b[0]]["role"]), key=order.get, reverse=True)
        if "host" not in roles and roles not in between:
            between.append(roles)
    between.sort(key=lambda r: (-order[r[0]], -order[r[1]]))
    series(panel[3], [(sides(lab, *r), f"{role_name(r[0])} – {role_name(r[1])}") for r in between])
    panel[7]["fieldConfig"]["overrides"] = colors([r for r in reversed(lab.settings["roles"]) if r != "host" and lab.names(r)])
    spines = lab.names("spine")
    panel[4]["fieldConfig"]["overrides"] = colors(spines)
    if not spines:
        drop(board, {4})
        panel[3]["gridPos"].update(w=24)
    who = "Loopback どうしの疎通"
    if lab.has("overlay"):
        panel[1]["description"] = f"VTEP の {who}。ここが正常でサーバー間だけ損失があれば、オーバーレイの問題"
        expected = [e for v in lab.nodes.values() for e in v.get("expected_nexthops", {}).values()]
        panel[6]["description"] = "VTEP から他の VTEP への経路数の最小値。" + counts(
            panel[6], "lab_vtep_route_nexthops", "lab_vtep_expected_nexthops", expected, "本", "node, vtep")
    else:
        panel[1].update(title="機器間の損失率", description=who)
        drop(board, {6})
        panel[7]["gridPos"].update(y=18, h=12)
    if not has_channels(lab):
        drop(board, {10, 11})
        for i in (8, 9):
            panel[i]["gridPos"]["y"] -= 9
    roles = dict.fromkeys(role_name(lab.nodes[n]["role"]) for n in bfd_nodes(lab))
    panel[8]["description"] = (f"{'、'.join(roles)} で使う。" if roles else "このラボでは使っていない。") + "セッションごと消えたときは帯が途切れる"
    return board


def has_channels(lab):
    return any("channels" in v for v in lab.nodes.values())


def bfd_nodes(lab):
    for n, v in lab.nodes.items():
        if v["platform"] != "host" and re.search(r"(?m)^\s+neighbor .* bfd\b", lab.texts[n]):
            yield n


def overlay(lab):
    board, panel = load("overlay")
    subnets = {}
    for n in probed(lab, True):
        subnets.setdefault(lab.nodes[n]["subnet"], []).append(n)
    panel[1]["description"] = "同じネットワークのサーバー: " + "、".join(f"{k} は {' と '.join(v) if len(v) < 3 else ' / '.join(v)}" for k, v in subnets.items())

    vnis = {}
    for v in lab.vteps.values():
        for i in v["vnis"]:
            vnis[i["vni"]] = "L3" if "vrf" in i else "L2"
    ordered = sorted(vnis, key=lambda v: (vnis[v], v))
    series(panel[3], [(f'sum(rate(lab_vxlan_bytes_total{{direction="rx", vni="{v}"}}[20s])) * 8', f"VNI {v} ({vnis[v]})") for v in ordered])
    l3 = [str(v) for v in ordered if vnis[v] == "L3"]
    panel[3]["description"] = f"VNI {' / '.join(l3)} は、VLAN をまたぐ通信が通る L3VNI" if l3 else "VLAN をまたぐ通信も、宛先側の VNI を通る"

    roles = sorted({lab.nodes[n]["role"] for v in lab.vteps.values() for n in v["members"]})
    chosen = f'role="{roles[0]}"' if len(roles) == 1 else f'role=~"{"|".join(roles)}"'
    panel[4]["targets"][0]["expr"] = f'sum(lab:link_rx:bps{{{chosen}, kind=~"fabric|dci"}})'
    panel[4]["title"] = "VTEP の上り回線に占める VXLAN"
    prefix = os.path.commonprefix(list(lab.vteps))
    prefix = prefix[:prefix.rfind("-") + 1]
    panel[5]["targets"][0]["expr"] = (f'sort_desc(topk(8, label_replace(lab:vxlan_pair:bps, "short", "$1 ↔ $2", "pair", '
                                      f'"{prefix}(.+)[|]{prefix}(.+)")))')
    ribs = dict.fromkeys(role_name(v["role"]) for v in lab.nodes.values() if v.get("evpn_rib"))
    panel[6]["description"] = "1 つでも断があれば「断」と表示する"
    panel[9]["description"] = f"{'、'.join(ribs)} が持つ経路の数"
    vteps = [e for v in lab.nodes.values() for e in v.get("expected_vteps", {}).values()]
    panel[7]["description"] = "同じ VNI を持つ他の VTEP の数。" + counts(
        panel[7], "lab_vni_remote_vteps", "lab_vni_expected_vteps", vteps, "台", "node, vni")
    macs = [e for v in lab.nodes.values() for e in v.get("expected_macs", {}).values()]
    panel[10]["description"] = "EVPN で学習したサーバーの MAC。" + counts(
        panel[10], "lab_vxlan_remote_macs", "lab_vxlan_expected_macs", macs, "個", "node, vni")

    if not any(s["layer"] == "tenant" for s in lab.sessions):  # サーバーと BGP を張らないラボ
        drop(board, {8})
        panel[6]["gridPos"].update(w=12)
        panel[7]["gridPos"].update(x=12, w=12)
    scopes = [(path, scope) for path in ("L2", "L3") for scope in ("intra-site", "inter-site") if has_pair(lab, path, scope)]
    word = {"intra-site": "サイト内", "inter-site": "サイト間"}
    one_site = len(lab.sites()) == 1
    series(panel[11], [(f'quantile(0.5, lab_probe_rtt_seconds{{path="{p}", scope="{s}"}})', p if one_site else f"{p} {word[s]}")
                       for p, s in scopes])
    if not lab.has("service"):
        drop(board, {1, 11})
    return board


def has_pair(lab, path, scope):
    hosts = [lab.nodes[n] for n in probed(lab, True)]
    return any(a is not b and (a["subnet"] == b["subnet"]) == (path == "L2") and (a["site"] == b["site"]) == (scope == "intra-site")
               for a in hosts for b in hosts)


def node(lab):
    board, panel = load("node")
    routers = [n for n, v in lab.nodes.items() if v["platform"] != "host"]
    first = routers[0]
    for i in (5, 6):
        panel[i]["fieldConfig"]["overrides"] = colors(
            [f"^(Ethernet|eth){p} .*" for p in range(1, max(len(list(lab.ends(n))) for n in routers) + 1)], "byRegexp")
    if any(v["platform"] == "frr" for v in lab.nodes.values()):
        panel[9]["description"] = "cEOS のログだけを集める。FRR のログは出ない"
    for v in board["templating"]["list"]:
        if v["name"] == "node" and "current" in v:
            v["current"] = {"text": first, "value": first}
    return board
