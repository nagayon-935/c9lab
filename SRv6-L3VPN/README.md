# SRv6-TE uSID L3VPN ラボ

このリポジトリは、Cisco XRd ノードを使用した **SRv6 (Segment Routing IPv6)**、**uSID (Micro-segments)**、**L3VPN**、および **Traffic Engineering (SR-TE)** をデモンストレーションするための containerlab ベースのネットワークラボ環境です。

## トポロジー概要

![Topology](images/SRv6-TE_uSID_L3VPN.svg)

このラボは 9 台の Cisco XRd ルーターと 2 台の Linux ホスト (netshoot) で構成されています。

- **AS 番号**: 65100
- **IGP**: IS-IS Level-1 (IPv6 Unicast)
- **BGP**: VPNv4 アドレスファミリーを使用した iBGP
- **SRv6 Locator**: `cafe:57:<node-id>::/48`
- **uSID フォーマット**: `f3216`
- **ルートリフレクタ (RR)**: RT-05 (5:5:5::5)

### ノード一覧

| ノード名 | 種類 | イメージ | 説明 |
|-----------|------|-------|-------------|
| RT-01 ～ RT-09 | cisco_xrd | `ghcr.io/nagayon-935/network-images/cisco_xrd:25.4.1-v1` | PE は RT-07 と RT-09、RR は RT-05、ほかはコア |
| SV-01 | linux | `nicolaka/netshoot:latest` | カスタマーホスト A (100.100.100.1/24) |
| SV-02 | linux | `nicolaka/netshoot:latest` | カスタマーホスト B (200.200.200.1/24) |

### L3VPN の詳細

- **VRF 名**: `NETCON`
- **RD/RT**:
  - RT-07: RD `65100:107`, RT `65100:100` (Export), `65100:100/200` (Import)
  - RT-09: RD `65100:109`, RT `65100:200` (Export), `65100:100/200` (Import)
- **サービス**: SV-01 と SV-02 間の SRv6 を介したエンドツーエンド IPv4 通信。

### SRv6 Traffic Engineering (SR-TE)

RT-07 には、RT-09 (9:9:9::9) を宛先とする SR-TE ポリシー (`DRAW_J57_POLICY`) が設定されています。
このポリシーは明示的なセグメントリスト (`DRAW_J57_LIST`) を使用し、以下の順序でトポロジーを通過します。
`RT-08 -> RT-05 -> RT-04 -> RT-01 -> RT-02 -> RT-03 -> RT-06 -> RT-09`

このポリシーに載るのは SV-01 から SV-02 への向きだけです。RT-09 が VPNv4 経路に color 100 を付けて広告し、RT-07 が color と next-hop の一致するポリシーへ自動で転送します。
戻りの向き (RT-09 から RT-07) は IGP の最短経路を通ります。

## 使用されている SRv6 機能 (Behavior)

このトポロジーでは、以下の SRv6 Behavior が使用されています。

- **uNode (Micro-segment)**: 全てのノード (RT-01 ～ RT-09) で `uNode` behavior (`psp-usd`) が設定されています。これにより、IPv6 宛先アドレス内の短い (16-bit) SID を使用した効率的なパケット処理が可能になります。
- **End.DT4**: PE ルーター (RT-07 および RT-09) が L3VPN (IPv4) のために使用します。BGP の VRF 設定で `alloc mode per-vrf` として設定されており、カプセル化解除後に特定の VRF テーブルを参照します。
- **uB6-Insert-Reduced**: RT-07 の SR-TE ポリシーで Binding SID (BSID) として使用されています。パケットをポリシーに誘導する際、指定されたセグメントリストを含む SRH (Segment Routing Header) を挿入します。

## 設定と機能の対応

各設定ファイルにおける、SRv6 および SR-TE に関連する主な設定箇所は以下の通りです。

### 1. SRv6 基本設定 (全ノード共通)
SRv6 を有効化し、ノードごとの Locator (SID 空間) を定義します。
- **Locator の定義**: `segment-routing srv6 locators`
- **IGP での広告**: `router isis 1 address-family ipv6 unicast segment-routing srv6`
- **カプセル化ソース**: `segment-routing srv6 encapsulation source-address`

### 2. L3VPN over SRv6 (PE ノード: RT-07, RT-09)
BGP VPNv4 を使用して、SRv6 カプセル化による L3VPN を実現します。
- **BGP での SRv6 有効化**: `router bgp 65100 neighbor ... address-family vpnv4 unicast encapsulation-type srv6`
- **VRF への Locator 割り当て**: `router bgp 65100 vrf NETCON address-family ipv4 unicast segment-routing srv6 locator J57`
- **SID 割り当てモード**: `alloc mode per-vrf` (VRF ごとに 1 つの SID を使用)

### 3. SR-TE (ヘッドエンドノード: RT-07)
明示的なパスを指定するためのトラフィックエンジニアリング設定です。
- **パスの定義 (Segment List)**: `segment-routing traffic-eng segment-lists segment-list DRAW_J57_LIST`
- **ポリシーの定義**: `segment-routing traffic-eng policy DRAW_J57_POLICY`
- **Binding SID の動作**: `behavior ub6-insert-reduced` (SRH を挿入してパケットをステアリング)

## 必要要件

- [containerlab](https://containerlab.dev/)
- Docker または Finch
- Cisco XRd イメージ (`spec.clab.yml` に記載されているもの)

## 確認用コマンド一覧

ラボの各コンポーネントの状態を確認するための主要なコマンドです。XRd 25.4.1 で動作を確認しました。

### 1. インフラストラクチャ (IGP/SRv6) の確認
ルーター間の到達性と SRv6 locator の配布状況を確認します。
```bash
# ISIS 隣接関係の確認
show isis neighbors

# ISIS IPv6 ルーティングテーブル (Locator 情報の確認)
show isis route ipv6

# SRv6 Locator と SID の確認
show segment-routing srv6 locator
show segment-routing srv6 sid
```

### 2. BGP および L3VPN の確認
VPN ルートの学習状況と SRv6 encapsulation の適用状況を確認します。
```bash
# BGP VPNv4 隣接関係の確認
show bgp vpnv4 unicast summary

# VRF 内のルーティングテーブル確認
show route vrf NETCON

# 特定の宛先への転送パスと SRv6  encapsulation の確認
show cef vrf NETCON 200.200.200.1
```

### 3. SR-TE ポリシーの確認
ポリシーのステータスと、トラフィックが明示的なパス（Segment List）を通るかを確認します。
```bash
# SR-TE ポリシーの詳細表示
show segment-routing traffic-eng policy color 100

# ポリシーの転送情報 (Binding SID、SID リスト) の確認
show segment-routing traffic-eng forwarding policy
```

`policy name` で指定するときは、設定上の名前 `DRAW_J57_POLICY` ではなく、XR が付ける名前 `srte_c_100_ep_9:9:9::9` を使います。設定上の名前では何も表示されません。

### 4. ホスト間疎通確認
SV-01 から SV-02 への通信を確認します。
```bash
# SV-01 から SV-02 (200.200.200.1) への ping
docker exec -it SV-01 ping 200.200.200.1

# 経路の確認 (traceroute)
docker exec -it SV-01 traceroute 200.200.200.1
```

traceroute に出るのは RT-07、RT-09、SV-02 だけです。コアの経路は SRv6 でカプセル化されるため見えません。

## 使用方法

### 1. ラボのデプロイ
```bash
sudo containerlab deploy -t spec.clab.yml
ssh clab@RT-07                  # XRd: clab / clab@123
```

起動からホスト間の疎通まで 4 分ほどかかります。

### 2. 削除
```bash
sudo containerlab destroy -t spec.clab.yml --cleanup
```
