# Juniper SRv6 L2VPN (E-LAN/EVPN)

Juniper vJunos-router 25.2R1.9 を使用した SRv6 L2VPN (EVPN-ELAN) の検証用環境です。

## 構成

| ノード | 役割 | 機種 | Loopback | SRv6 Locator (LocElan200 / LocElan201) |
|---|---|---|---|---|
| pe1 | PE | Juniper vJunos-router | 1:1:1::1 | 200:200:1111::/48 / 201:201:1111::/48 |
| pe2 | PE | Juniper vJunos-router | 2:2:2::2 | 200:200:2222::/48 / 201:201:2222::/48 |
| pe3 | PE | Juniper vJunos-router | 3:3:3::3 | 200:200:3333::/48 / 201:201:3333::/48 |
| p1 | P | Arista cEOS 4.34.1F | 4:4:4::4 | — (IPv6 転送のみ) |

CE は Arista cEOS 4.34.1F です。どの CE も、VLAN 200 と 201 をトランクで PE に渡します。

| ノード | 接続先 | VLAN 200 (elan200) | VLAN 201 (elan201) |
|---|---|---|---|
| ce1 | pe1 と pe2 (LACP、ESI マルチホーミング) | 192.168.200.1/24 | 192.168.201.1/24 |
| ce2 | pe2 | 192.168.200.2/24 | 192.168.201.2/24 |
| ce3 | pe3 | 192.168.200.3/24 | 192.168.201.3/24 |

## トポロジー図

PE 間の接続は SRv6 をベースに行われ、CE 間で L2 マルチポイント接続 (E-LAN) を実現します。

![Topology](./images/srv6.svg)

## 使用されているネットワーク機能

- **Core IGP**: ISIS (Level 2)
    - P1 (Arista) と PE1-3 (Juniper) 間で隣接関係を確立。
    - IPv6 Unicast Address Family を使用。
- **SRv6 uSID (NEXT-C-SID)**: `micro-sid` を有効化。
- **Locator Behavior**: 
    - `micro-node-sid`: End 機能に相当。
- **Service Behavior**: 
    - `micro-dt2-sid`: EVPN (MAC-VRF) の終端に使用 (`End.DT2U` / `End.DT2M` に相当)。
- **Service**: EVPN-ELAN over SRv6.
- **BGP**: PE 同士のフルメッシュ iBGP (AS65100)。
- **ESI マルチホーミング**: ce1 を pe1 と pe2 の `ae0` に All-Active で収容 (ESI `00:01:02:03:04:05:06:07:08:09`)。

## SRv6 設定の解説

Juniper vJunos における SRv6 (Source Packet Routing) の主要な設定ポイントです。

1.  **Source Packet Routing (SRv6)**: `routing-options source-packet-routing srv6` にて Locator を定義します。`micro-sid` を指定することで uSID 機能を有効化しています。
2.  **ISIS との統合**: `protocols isis` 配下で `source-packet-routing srv6` を有効にし、Locator と `micro-node-sid` (End) を割り当てます。
3.  **EVPN (MAC-VRF) の SRv6 対応**: 各 `routing-instance` (elan200, elan201) において `protocols evpn encapsulation srv6` を指定し、サービス SID として `micro-dt2-sid` (End.DT2U/M) を Locator に紐付けます。
4.  **BGP EVPN シグナリング**: `protocols bgp` の `family evpn` 内で `advertise-srv6-service` および `accept-srv6-service` を設定し、BGP 経由で SRv6 サービス情報を交換できるようにします。

## 確認用コマンド集

デプロイ後に以下のコマンドで状態を確認できます。vJunos-router 25.2R1.9 で動作を確認しました。

```bash
# SRv6 Locator の状態確認
show srv6 locator

# ISIS で学習した Locator の確認
show route table inet6.0 protocol isis

# EVPN で学習した MAC の確認
show evpn database
show mac-vrf forwarding mac-table

# BGP EVPN ピアの状態確認
show bgp summary

# SRv6 サービス情報の確認 (宛先の Locator)
show route table elan200.evpn.0
```

## デプロイ

```bash
sudo containerlab deploy -t spec.clab.yml
ssh admin@clab-srv6-pe1          # vJunos: admin / admin@123
ssh admin@clab-srv6-ce1          # cEOS: admin / admin
sudo containerlab destroy -t spec.clab.yml --cleanup
```

CE 間の疎通は、ce1 で `ping 192.168.200.3` などを実行して確認します。仮想マシンの上で動かした検証環境では、SSH できるまで約 20 分、CE 間の疎通まで約 35 分かかりました。
いつまでも SSH できないときは、設定のエラーで空の設定のまま起動している可能性があります (`docker logs clab-srv6-pe1` に `Amnesiac` と出る)。

ほかのラボと違って `prefix` を指定していないので、コンテナ名は `clab-srv6-pe1` のようになります。
vJunos-router の仮想マシンは 1 台あたり 4 vCPU と 5 GiB のメモリを使います (`spec.clab.yml` の `cpu: 6` と `memory: 8GiB` はコンテナの上限)。

