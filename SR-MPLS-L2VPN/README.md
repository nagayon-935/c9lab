# SR-MPLS L2VPN (EVPN) ラボ

**SR-MPLS** のコアの上で、**EVPN-VPWS (E-Line)** と **EVPN E-LAN** を動かすラボです。
PE は Cisco IOL、P は Cisco XRd で、IOS XE と IOS XR の SR-MPLS の相互接続も確認できます。
コアの物理構成とメトリックは `SR-MPLS-L3VPN` ラボと同じです。

## トポロジー

数字は IS-IS のメトリックです。

```
                 P-01 ───10─── P-03
              10/ │              │ \10
  CE-01 ── PE-01 15            15  PE-02 ── CE-02
              20\ │              │ /20   \
                 P-02 ───20─── P-04       └─ CE-03
```

| ノード | OS | 役割 | Loopback | Prefix-SID |
|---|---|---|---|---|
| PE-01 | Cisco IOL 17.16.01a | PE | 10.0.0.1 | 16001 |
| PE-02 | Cisco IOL 17.16.01a | PE | 10.0.0.2 | 16002 |
| P-01 〜 P-04 | Cisco XRd 25.4.1 | P | 10.0.0.11 〜 14 | 16011 〜 16014 |
| CE-01 〜 CE-03 | Linux (netshoot) | CE | — | — |

### L2 サービス

| VLAN | サービス | RT | 参加する CE | サブネット |
|---|---|---|---|---|
| 100 | EVPN-VPWS（1 対 1） | 65000:100 | CE-01, CE-02 | 10.100.0.0/24 |
| 200 | EVPN E-LAN（多対多） | 65000:200 | CE-01, CE-02, CE-03 | 10.200.0.0/24 |

CE-0x のアドレスは、どちらの VLAN でも末尾が x です。

## プロトコル構成

- **IGP**: IS-IS Level-2（IPv4）+ SR-MPLS。SRGB は 16000–23999
- **保護**: 全リンクに TI-LFA
- **L2VPN**: PE 間の iBGP (AS65000) で EVPN アドレスファミリーを交換

### PE の設定のポイント

```
! IOS XE では Prefix-SID を IS-IS の外で定義する
segment-routing mpls
 connected-prefix-sid-map
  address-family ipv4
   10.0.0.1/32 index 1 range 1

! VPWS: source / target を対向と逆にする
l2vpn evpn instance 100 point-to-point
 vpws context ELINE-100
  service target 2 source 1
  member Ethernet0/3 service-instance 100

! E-LAN: ブリッジドメインに CE 側のポートと EVPN を入れる
bridge-domain 200
 member Ethernet0/3 service-instance 200
 member evpn-instance 200
```

`member` は、参照するサービスインスタンスより後に書く必要があります。先に書くと、起動時に無視されます。

## 使い方

```bash
sudo containerlab deploy -t sr-mpls-l2vpn.clab.yml
ssh admin@PE-01                 # IOL: admin / admin
ssh clab@P-01                   # XRd: clab / clab@123
sudo containerlab destroy -t sr-mpls-l2vpn.clab.yml --cleanup
```

起動から疎通まで 3〜4 分かかります。IOS の BGP は、確立後しばらく（最大 2 分）best path を決めません。

## 検証結果

### 1. 疎通

VLAN 100 の CE-01 ↔ CE-02 と、VLAN 200 の全 CE 間（6 方向）で ping が通ります。
CE の MTU は 1400 で、その最大サイズの ping (`-s 1372 -M do`) も通ります。コアの MTU は 1500 なので、ラベルと Ethernet ヘッダーの分を空けてあります。

### 2. ラベルスタック

CE-01 から CE-03（VLAN 200）への ping をキャプチャした結果です。

```
P-01 入口: MPLS (label 16002, ttl 255) (label 17, [S], ttl 255) + 元の Ethernet フレーム
P-03 出口: MPLS (label 17, [S], ttl 253)                        + 元の Ethernet フレーム
```

- 外側の 16002 は PE-02 の Prefix-SID、内側の 17 は PE-02 が割り当てた EVPN ラベル
- ラベルの直後に CE の MAC アドレスが続き、フレームが丸ごと運ばれている

### 3. MAC アドレスは BGP で学習する

```
PE-01# show l2vpn evpn mac
MAC Address    EVI   BD    Next Hop(s)
aac1.ab03.8065 200   200   Et0/3:200      ← CE-01（直結）
aac1.ab8d.7aa2 200   200   10.0.0.2       ← CE-02（BGP で学習）
aac1.abe1.838c 200   200   10.0.0.2       ← CE-03（BGP で学習）
```

MAC アドレスはデプロイのたびに変わります。

| EVPN ルート | 用途 |
|---|---|
| Type-1 (EAD) | VPWS の対向を見つける |
| Type-2 (MAC/IP) | E-LAN の MAC アドレスと IP アドレス |
| Type-3 (IMET) | E-LAN のブロードキャスト配送先 |

### 4. 障害時の切り替え

0.2 秒間隔で ping しながら、P-01 の Gi0/0/0/3（P-03 向き）を shutdown しました。

```
VLAN 100 (CE-01 → CE-02): 80 packets transmitted, 79 received
VLAN 200 (CE-01 → CE-03): 80 packets transmitted, 79 received
```

## 確認コマンド

```bash
# PE (IOS XE)
show isis neighbors
show mpls forwarding-table
show bgp l2vpn evpn
show l2vpn evpn evi
show l2vpn evpn evi 100 detail
show l2vpn evpn mac
show bridge-domain 200
show isis fast-reroute summary

# P (IOS XR)
show isis segment-routing label table
show mpls forwarding
```

```bash
# CE 間の疎通
docker exec CE-01 ping 10.100.0.2
docker exec CE-01 ping 10.200.0.3
```

## OS の選定について

- **XRd** は PE に使っていません。containerlab で使うコントロールプレーン版は転送機能が最小限で、L2VPN の転送に対応しているか、選定時には確認できなかったためです (その後、`SRv6-L2VPN/Cisco` で SRv6 の EVPN-VPWS が通ることは確認しました)。
- **vJunos-router** も候補でしたが、このホストは仮想マシンなので多重の仮想化になり、起動に時間がかかりすぎるため外しました (20 分待っても起動せず。同じ機種を使う `SRandEVPN` では、約 40 分で使えるようになりました)。
- **IOL** は仮想マシンを使わず軽量で、EVPN over MPLS の転送も動作しました。

## 参考資料

- [containerlab: Cisco IOL](https://containerlab.dev/manual/kinds/cisco_iol/)
- [Cisco: SR-TE Explicit-Path Policy with EVPN VPWS](https://cisco.com/c/en/us/support/docs/multiprotocol-label-switching-mpls/multiprotocol-label-switching-mpls/217945-sample-design-and-configuration-examples.html)
- [Juniper: EVPN-VPWS の概要](https://juniper.net/documentation/us/en/software/junos/evpn/topics/concept/evpn-vpws-signaling-mechanisms-overview.html)
