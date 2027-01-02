"""トポロジ図 2 枚 (アンダーレイ: Network Weathermap NG、オーバーレイ: Canvas) を作る。"""
import itertools
import json
import math
import os
import random

DS = {"type": "prometheus", "uid": "prometheus"}
INK, MUTED, NODE = "#efefef", "#9c9c9c", "#22252b"
OK, BAD, WARN, STANDBY = "#0aac23", "#dc3c3d", "#fab219", "#6aabf1"
BLUES = ("#4a4f57", "#257de0", "#6aabf1", WARN, "#ec835a", BAD)
WIDTH, HEIGHT = 960, 664


def overlap(a, b, pad):
    """中心と大きさで表した 2 つの箱が重なる面積。"""
    return max(0, (a[2] + b[2]) / 2 + pad - abs(a[0] - b[0])) * max(0, (a[3] + b[3]) / 2 + pad - abs(a[1] - b[1]))


def settle(candidates, cost, tries, rounds, seed, total):
    """候補の中から、互いに重ならないラベルの位置を選ぶ (乱択で始めて、1 つずつ改善する)。"""
    rng, keys, best = random.Random(seed), list(candidates), None
    for _ in range(tries):
        chosen = {k: rng.choice(c) for k, c in candidates.items()}
        for _ in range(rounds):
            changed = False
            for k in rng.sample(keys, len(keys)):
                better = min(candidates[k], key=lambda c: cost(k, c, chosen))
                if cost(k, better, chosen) < cost(k, chosen[k], chosen) - 1e-9:
                    chosen[k], changed = better, True
            if not changed:
                break
        score = total(chosen)
        if best is None or score < best[0]:
            best = score, chosen
        if score == 0:
            break
    return best[1]


def mbps(value):
    return f"{value / 1e6:g} Mbps"


# ---- アンダーレイ -----------------------------------------------------------

def underlay_positions(lab):
    """monitoring.yml の指定、clab の図の配置 (annotations.json)、役割ごとの段組みの順に使う。"""
    given = lab.settings["map"].get("underlay")
    if given:
        missing = set(lab.nodes) - set(given)
        if missing:
            raise SystemExit(f"map.underlay に位置がありません: {', '.join(sorted(missing))}")
        return {n: tuple(given[n]) for n in lab.nodes}
    path, raw = lab.topology_path + ".annotations.json", {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            raw = {a["id"]: (a["position"]["x"], a["position"]["y"]) for a in json.load(f).get("nodeAnnotations", [])}
    if not set(lab.nodes) <= set(raw):
        raw = {}
        for y, role in enumerate(r for r in lab.settings["roles"] if lab.names(r)):
            row = lab.names(role)
            for i, n in enumerate(row):
                raw[n] = ((i + 0.5) / len(row), y)
    return spread(lab, {n: raw[n] for n in lab.nodes})


def spread(lab, raw):
    """段と左右の順は元の配置に従い、名前と数字が重ならないように間隔を決める。"""
    xs, ys = [x for x, _ in raw.values()], [y for _, y in raw.values()]
    left, right, top, bottom = 60, WIDTH - 60, 40, HEIGHT - 76
    near = (max(ys) - min(ys)) * 0.05
    rows = []
    for n in sorted(raw, key=lambda n: raw[n][1]):
        if rows and raw[n][1] - raw[rows[-1][0]][1] <= near:
            rows[-1].append(n)
        else:
            rows.append([n])
    level = {n: i for i, row in enumerate(rows) for n in row}
    linked = {frozenset((a[0], b[0])) for a, b in lab.links}

    # 縦: リンクの多い段の間ほど広くする
    weights = [1 + sum(min(level[a[0]], level[b[0]]) <= i < max(level[a[0]], level[b[0]]) for a, b in lab.links) / 8
               for i in range(len(rows) - 1)]
    for n, v in lab.nodes.items():  # Port-Channel のメンバーの枠が入る分も広げる
        for c in v.get("channels", {}).values():
            if len(c["members"]) > 1:
                i = min(level[n], level[next(iter(c["members"].values()))])
                if i < len(weights):
                    weights[i] = max(weights[i], 2)
    out = {}
    for i, row in enumerate(rows):
        y = top + (bottom - top) * sum(weights[:i]) / sum(weights) if weights else (top + bottom) / 2
        row.sort(key=lambda n: raw[n][0])
        span = max(xs) - min(xs)
        x = [left + (raw[n][0] - min(xs)) / span * (right - left) if span else (left + right) / 2 for n in row]
        # 横: 隣とつながっている機器の間には、数字が 2 つ入る幅を空ける
        gaps = [215 if frozenset(p) in linked else 105 for p in zip(row, row[1:])]
        shrink = min(1, (right - left) / sum(gaps)) if gaps else 1
        for j in range(1, len(x)):
            x[j] = max(x[j], x[j - 1] + gaps[j - 1] * shrink)
        x[-1] = min(x[-1], right)
        for j in range(len(x) - 2, -1, -1):
            x[j] = min(x[j], x[j + 1] - gaps[j] * shrink)
        out.update({n: (round(v), round(y)) for n, v in zip(row, x)})
    return {n: out[n] for n in raw}


def short(port):
    return port.replace("Port-Channel", "Po").replace("Ethernet", "Et")


def channel_of(lab, node, port):
    return next((c for c in lab.nodes[node].get("channels", {}).values() if port in c["members"]), None)


def port_label(lab, node, port):
    """Et1 / Po1 のように、束ねているポートには Port-Channel の名前を添える。"""
    c = channel_of(lab, node, port)
    return f"{short(port)} / {short(c['name'])}" if c else short(port)


def badge_width(name):
    return len(name) * 6.8 + 12


def member_badges(lab, pos):
    """2 本以上を束ねた Port-Channel のメンバーの状態を、リンクの付け根に小さく示す。"""
    out = []
    for n in lab.nodes:
        for c in lab.nodes[n].get("channels", {}).values():
            for port, peer in c["members"].items():
                if len(c["members"]) > 1:
                    dx, dy = pos[peer][0] - pos[n][0], pos[peer][1] - pos[n][1]
                    t = min(0.4, 36 / max(1, abs(dy), abs(dx) / 2.5))
                    out.append((n, port, f"{short(c['name'])}・{short(port)}", pos[n][0] + dx * t, pos[n][1] + dy * t))
    # 同じ機器のメンバーどうしが重なるときは、左右に離す
    gap = {i: badge_width(b[2]) + 6 for i, b in enumerate(out)}
    for a, b in itertools.combinations(range(len(out)), 2):
        if out[a][0] == out[b][0] and abs(out[a][4] - out[b][4]) < 20 and abs(out[a][3] - out[b][3]) < gap[a]:
            push = (gap[a] - abs(out[a][3] - out[b][3])) / 2
            left, right = (a, b) if out[a][3] <= out[b][3] else (b, a)
            for i, move in ((left, -push), (right, push)):
                out[i] = (*out[i][:3], out[i][3] + move, out[i][4])
    return out


def oriented_links(lab):
    """役割の並び順で、上の段の機器を A 端にそろえる。"""
    rank = {role: i for i, role in enumerate(lab.settings["roles"])}
    for a, b in lab.links:
        if rank[lab.nodes[a[0]]["role"]] > rank[lab.nodes[b[0]]["role"]]:
            a, b = b, a
        if lab.nodes[a[0]]["platform"] == "host":
            a, b = b, a
        if lab.nodes[a[0]]["platform"] != "host":  # サーバーどうしの線は測れない
            yield a, b


def underlay_map(lab):
    pos, links = underlay_positions(lab), list(oriented_links(lab))
    badges = member_badges(lab, pos)
    boxes = [(x, y, 82, 26) for x, y in pos.values()] + [(x, y, badge_width(name), 20) for _, _, name, x, y in badges]

    def spots(a, b, shares):
        (x1, y1), (x2, y2) = pos[a[0]], pos[b[0]]
        return [(x1 + (x2 - x1) * t / 100, y1 + (y2 - y1) * t / 100, 60, 18, t / 100) for t in shares]
    spot = {}
    for i, (a, b) in enumerate(links):
        spot[i, 0], spot[i, 1] = spots(a, b, range(10, 43)), spots(a, b, range(58, 91))

    def cost(key, c, chosen):
        return (sum(overlap(c, v, 3) for k, v in chosen.items() if k != key) + 4 * sum(overlap(c, n, 3) for n in boxes)
                + 3 * abs(c[4] - (0.75 if key[1] else 0.25)))

    def total(chosen):
        return (sum(overlap(a, b, 0) for a, b in itertools.combinations(chosen.values(), 2))
                + sum(overlap(c, n, 0) for c in chosen.values() for n in boxes))
    label = settle(spot, cost, 25, 15, 2, total)

    degree = {n: sum(n in (a[0], b[0]) for a, b in links) for n in pos}
    guide = lab.settings["link_mbps"] * 1e6
    steps = [0, 1e5, guide / 4, guide * 3 / 4, guide * 5 / 4, guide * 2]

    def node(n):
        return {
            "id": n, "label": n, "position": list(pos[n]), "showLabel": True, "isConnection": False,
            "useConstantSpacing": False, "compactVerticalLinks": False,
            "dashboardLink": f"/d/node?var-node={n}", "openInSameTab": True,
            "anchors": {str(i): {"numLinks": 0 if i else degree[n], "numFilledLinks": 0} for i in range(5)},
            "padding": {"horizontal": 10, "vertical": 6},
            "colors": {"font": INK, "background": NODE, "border": MUTED, "statusDown": BAD},
            "nodeIcon": {"src": "", "name": "", "size": {"width": 0, "height": 0},
                         "padding": {"vertical": 0, "horizontal": 0}, "drawInside": False},
            "statusQuery": f"state {n}", "nodeStatusColorTarget": "border",
            "statusValueMappings": [{"value": 0, "color": OK}, {"value": 1, "color": WARN}, {"value": 2, "color": BAD}]}

    def badge(n, port, name, x, y):
        out = node(n)
        out.update(id=f"{n} {port}", label=name, position=[round(x), round(y)], dashboardLink="/d/underlay",
                   statusQuery=f"lag {n} {port}", padding={"horizontal": 5, "vertical": 3},
                   statusValueMappings=[{"value": 0, "color": BAD}, {"value": 1, "color": OK}, {"value": 2, "color": STANDBY}],
                   anchors={str(i): {"numLinks": 0, "numFilledLinks": 0} for i in range(5)})
        return out

    def link(i, a, b):
        host = lab.nodes[b[0]]["platform"] == "host"

        def side(end, query, name):
            share = label[i, end][4]
            return {"bandwidth": int(guide), "query": query, "labelOffset": round((1 - share if end else share) * 200),
                    "anchor": 0, "dashboardLink": "/d/underlay", "directionLabel": name}
        drops = {"label": "破棄", "queryA": f"drop {a[0]} {a[1]}", "units": "pps"}
        if not host:
            drops["queryZ"] = f"drop {b[0]} {b[1]}"
        return {
            "id": f"{a[0]}|{b[0]}" if sum({a[0], b[0]} == {x[0], y[0]} for x, y in links) == 1 else f"{a[0]} {a[1]}|{b[0]} {b[1]}",
            "nodes": [{"id": a[0]}, {"id": b[0]}],
            "sides": {"A": side(0, f"tx {a[0]} {a[1]}", f"{a[0]} ({port_label(lab, *a)}) から"),
                      # サーバーは自分のポートを報告しないので、機器側の受信量を使う
                      "Z": side(1, f"rx {a[0]} {a[1]}" if host else f"tx {b[0]} {b[1]}",
                                f"{b[0]} から" if host else f"{b[0]} ({port_label(lab, *b)}) から")},
            "units": "bps", "arrows": {"width": 9, "height": 9, "offset": 1}, "stroke": 5, "showThroughputPercentage": False,
            "statusQuery": f"up {a[0]} {a[1]}", "statusDownColor": BAD, "tooltipMetrics": [drops]}

    return {
        "version": 14, "id": "underlay-map", "nodes": [node(n) for n in pos] + [badge(*b) for b in badges], "links": [link(i, *l) for i, l in enumerate(links)],
        "scale": [{"percent": v, "color": c} for v, c in zip(steps, BLUES)],
        "settings": {
            "link": {"spacing": {"horizontal": 10, "vertical": 5}, "stroke": {"color": "#4a4f57"},
                     "label": {"background": "#111217", "border": "#3a3f47", "font": INK}, "showAllWithPercentage": False,
                     "defaultUnits": "bps", "linkDecimals": 1, "valueMappingMode": "last", "timeline": {"enabled": True},
                     "hoverHighlight": True, "labelCollision": False},
            "animation": {"enabled": True, "respectReducedMotion": True, "maxAnimatedLinks": 0, "showLegend": False},
            "fontSizing": {"node": 11, "link": 9}, "colorScaleMode": "value",
            "panel": {"backgroundColor": "#181b1f", "showTimestamp": False, "panelSize": {"width": WIDTH, "height": HEIGHT},
                      "zoomScale": 0, "offset": {"x": 0, "y": 0}, "viewZoomPan": False,
                      "grid": {"enabled": False, "size": 10, "guidesEnabled": False}},
            "tooltip": {"fontSize": 12, "textColor": INK, "backgroundColor": "#111217", "inboundColor": "#6aabf1",
                        "outboundColor": WARN, "scaleToBandwidth": False},
            "scale": {"position": {"x": 1, "y": 2}, "size": {"width": 14, "height": 110}, "title": "1 方向の通信量",
                      "fontSizing": {"title": 11, "threshold": 10}, "scaleUnit": "bps", "fontColor": MUTED},
            "statusLegend": {"enabled": True, "position": {"x": 84, "y": 2}, "items": [
                {"id": "ok", "color": OK, "label": "枠: 正常"}, {"id": "w", "color": WARN, "label": "枠: 破棄あり"},
                {"id": "b", "color": BAD, "label": "枠: アラート"}]
                + ([{"id": "s", "color": STANDBY, "label": "Po: 待機"}] if badges else [])}}}


# ---- オーバーレイ -----------------------------------------------------------

ASPECT = 0.93  # 表示域の横 / 縦
BOX_W, BOX_H, TAG_W, TAG_H = 18, 8, 10.5, 3.6  # 表示域に対する %


def overlay_positions(lab):
    """2 拠点なら左右の弧に、それ以外は輪に並べる。"""
    sites = list(dict.fromkeys(v["site"] for v in lab.vteps.values()))
    pos = {}
    if len(sites) == 2:
        for side, site in zip((-1, 1), sites):
            members = [n for n, v in lab.vteps.items() if v["site"] == site]
            for i, n in enumerate(members):
                angle = math.radians(-61 + 122 * (i / (len(members) - 1) if len(members) > 1 else 0.5))
                pos[n] = 50 + side * 41 * math.cos(angle), 52.5 + 41 * math.sin(angle)
    else:
        for i, n in enumerate(lab.vteps):
            angle = 2 * math.pi * i / len(lab.vteps) - math.pi / 2
            pos[n] = 50 + 38 * math.cos(angle), 54 + 38 * math.sin(angle)
    return {n: (round(x, 1), round(y, 1)) for n, (x, y) in pos.items()}, sites


def crosses(box, p1, p2):
    """線分が箱を通るか (Liang-Barsky)。"""
    x, y, w, h = box[:4]
    dx, dy, low, high = p2[0] - p1[0], p2[1] - p1[1], 0, 1
    for p, q in ((-dx, p1[0] - (x - w / 2)), (dx, x + w / 2 - p1[0]), (-dy, p1[1] - (y - h / 2)), (dy, y + h / 2 - p1[1])):
        if p == 0:
            if q < 0:
                return False
        elif p < 0:
            low = max(low, q / p)
        else:
            high = min(high, q / p)
    return low < high


def element(kind, name, box, config, background="transparent", border="transparent"):
    cx, cy, w, h = box
    return {"type": kind, "name": name, "constraint": {"horizontal": "scale", "vertical": "scale"},
            "placement": {"left": round(cx - w / 2, 2), "right": round(100 - cx - w / 2, 2),
                          "top": round(cy - h / 2, 2), "bottom": round(100 - cy - h / 2, 2)},
            "background": {"color": background if isinstance(background, dict) else {"fixed": background}},
            "border": {"color": {"fixed": border}, "width": 0}, "config": config, "connections": []}


def text(name, box, value, size=10, color=MUTED, align="center", background="transparent", field=None):
    shown = {"mode": "field", "field": field, "fixed": ""} if field else {"mode": "fixed", "fixed": value}
    return element("text", name, box, {"align": align, "valign": "middle", "size": size,
                                       "color": {"fixed": color}, "text": shown}, background)


def overlay_steps(lab):
    guide = lab.settings["link_mbps"] * 1e6
    return list(zip([0, 1e5, guide / 2, guide * 3 / 2, guide * 5 / 2, guide * 4], ("#353a42",) + BLUES[1:]))


def overlay_map(lab):
    pos, sites = overlay_positions(lab)
    pairs, boxes = lab.vtep_pairs(), [(x, y, BOX_W, BOX_H) for x, y in pos.values()]
    out = []
    for n, (x, y) in pos.items():
        e = element("rectangle", n, (x, y, BOX_W, BOX_H), {"align": "center", "valign": "top", "size": 12, "color": {"fixed": INK},
                                                          "text": {"mode": "fixed", "fixed": " "}}, NODE)
        e["border"] = {"color": {"field": n, "fixed": MUTED}, "width": 2, "radius": 4}
        for a, b in pairs:
            if a != n:
                continue
            dx, dy = (pos[b][0] - x) * ASPECT, y - pos[b][1]
            k = 1 / max(abs(dx) / (BOX_W / 2 * ASPECT), abs(dy) / (BOX_H / 2))
            sx, sy = round(dx * k / (BOX_W / 2 * ASPECT), 3), round(dy * k / (BOX_H / 2), 3)
            value = {"field": f"{a}|{b}"}
            e["connections"].append({
                "source": {"x": sx, "y": sy}, "target": {"x": -sx, "y": -sy}, "targetName": b, "path": "straight",
                "direction": {"mode": "fixed", "fixed": "none"}, "color": {**value, "fixed": MUTED},
                "size": {**value, "fixed": 1, "min": 1, "max": 8}})
        out.append(e)
    for n, (x, y) in pos.items():
        vnis = [str(v["vni"]) for v in lab.vteps[n]["vnis"]]
        caption = "VNI " + " / ".join(vnis) if len(vnis) < 4 else f"VNI {vnis[0]} など {len(vnis)} 個"
        out += [text("n:" + n, (x, y - 1.6, BOX_W, 3.6), n, 12, INK), text("vni:" + n, (x, y + 2, BOX_W, 3.2), caption, 9)]

    spot = {}
    for a, b in pairs:  # 値は線のすぐ横に置く
        (x1, y1), (x2, y2) = pos[a], pos[b]
        nx, ny = -(y2 - y1), (x2 - x1) * ASPECT * ASPECT
        length = math.hypot(nx * ASPECT, ny)
        nx, ny = nx / length, ny / length
        off = TAG_H / 2 * abs(ny) + TAG_W / 2 * ASPECT * abs(nx) * 0.95 + 0.5
        spot[a, b] = []
        for t in range(8, 33):
            for s in (1, -1):
                box = (x1 + (x2 - x1) * t / 40 + s * nx * off, y1 + (y2 - y1) * t / 40 + s * ny * off, TAG_W, TAG_H)
                spot[a, b].append((*box, abs(t - 20) * 0.05 + 1.5 * sum(crosses(box, pos[p], pos[q]) for p, q in pairs)))

    def cost(key, c, chosen):
        return sum(overlap(c, v, 0.4) for k, v in chosen.items() if k != key) + 5 * sum(overlap(c, n, 0.4) for n in boxes) + c[4]

    def total(chosen):
        return (sum(overlap(a, b, 0.4) for a, b in itertools.combinations(chosen.values(), 2))
                + 5 * sum(overlap(c, n, 0.4) for c in chosen.values() for n in boxes))
    for (a, b), c in settle(spot, cost, 60, 12, 1, total).items():
        field = f"v {a}|{b}"
        out.append(text(f"v:{a}|{b}", c[:4], "", 10, INK, background={"field": field, "fixed": "transparent"}, field=field))

    if len(sites) == 2:
        for x, site in zip((11, 89), sites):
            even = sum(v["site"] == site for v in lab.vteps.values()) % 2 == 0
            out.append(text("site:" + site, (x, 52.5 if even else 97, 16, 4), f"Site {site}", 13))
    x = 1.5
    for i, (value, color) in enumerate(overlay_steps(lab)):
        name = "疎通確認のみ" if i == 0 else f"{value / 1e3:g}k〜" if value < 1e6 else f"{value / 1e6:g}M〜"
        w = 17 if i == 0 else 11.5
        out.append(text(f"lg{i}", (x + 1.2, 5, 2.4, 2.2), " ", background=color))
        out.append(text(f"lt{i}", (x + 3.2 + w / 2, 5, w, 4), name, align="left"))
        x += w + (4.6 if i == 0 else 3.6)
    return out
